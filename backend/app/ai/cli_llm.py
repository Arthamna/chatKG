"""LLM clients that run a locally logged-in agent CLI (Claude Code or Codex).

No API key is needed: each request runs ``claude -p`` or ``codex exec`` as a
subprocess, which uses whatever account the user logged in with
(``claude auth login`` / ``codex login``). Both clients expose the same
``complete()`` / ``use_model()`` / ``use_retry_callback()`` surface as
:class:`OpenRouterClient`, so Graphiti extraction, schema mapping and Ask work
unchanged.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import re
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path

from graphiti_core.llm_client.client import LLMClient
from graphiti_core.llm_client.config import LLMConfig, ModelSize
from pydantic import BaseModel, ValidationError

from .groq_llm import _declared_fields_only
from .quota import QuotaBudget, estimate_tokens

logger = logging.getLogger(__name__)

# (argv, stdin, env, cwd, timeout) -> (returncode, stdout, stderr)
Runner = Callable[[list[str], str, dict[str, str], str, float], Awaitable[tuple[int, str, str]]]

DEFAULT_MODEL = 'default'  # let the CLI use its own configured model
MAX_SCHEMA_ATTEMPTS = 3
JSON_ONLY = (
    'Balas HANYA dengan satu objek JSON yang valid, tanpa teks lain dan tanpa blok kode markdown. '
    'Jangan memakai tool apa pun.'
)
NO_TOOLS = 'Jawab langsung dari teks di atas. Jangan menjalankan perintah, membaca file, atau memakai tool apa pun.'

# Variables that would make the child CLI use something other than the user's
# own login (an API key, a proxy, or the parent Claude Code session's auth).
_CLAUDE_ENV_DROP = re.compile(
    r'^(ANTHROPIC_(API_KEY|AUTH_TOKEN|BASE_URL)|CLAUDECODE|CLAUDE_AGENT_SDK_.*|CLAUDE_CODE_.*)$'
)
_CLAUDE_ENV_KEEP = {'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_VERTEX'}
_CODEX_ENV_DROP = re.compile(r'^(OPENAI_API_KEY|OPENAI_BASE_URL|CODEX_API_KEY|CODEX_THREAD_ID|CODEX_SANDBOX.*)$')


class CliError(RuntimeError):
    """The agent CLI failed (not logged in, quota, crash, timeout)."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


async def run_subprocess(argv: list[str], stdin: str, env: dict[str, str], cwd: str, timeout: float):
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        cwd=cwd,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin.encode()), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise CliError(f'{Path(argv[0]).name} tidak merespons dalam {timeout:.0f} detik', status_code=504) from None
    return proc.returncode or 0, out.decode(errors='replace'), err.decode(errors='replace')


def parse_json_object(text: str) -> dict:
    """Parse a JSON object, tolerating ```json fences or a short preamble."""
    text = text.strip()
    fenced = re.search(r'```(?:json)?\s*(.*?)```', text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find('{'), text.rfind('}')
        if start < 0 or end <= start:
            raise
        data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise TypeError('Respons harus berupa objek JSON')
    return data


def _render(messages: list[dict[str, str]]) -> tuple[str, str]:
    """Split chat messages into (system prompt, single prompt text)."""
    system = '\n\n'.join(m['content'] for m in messages if m['role'] == 'system')
    turns = [m for m in messages if m['role'] != 'system']
    if len(turns) == 1:
        return system, turns[0]['content']
    labels = {'user': 'USER', 'assistant': 'ASSISTANT'}
    parts = [f'### {labels.get(m["role"], "USER")}\n{m["content"]}' for m in turns]
    return system, 'Lanjutkan percakapan berikut sebagai ASSISTANT.\n\n' + '\n\n'.join(parts)


def _classify(text: str, code: int) -> CliError:
    low = text.lower()
    if any(w in low for w in ('not logged in', 'login', 'authenticate', 'unauthorized', '401')):
        status = 401
    elif any(w in low for w in ('rate limit', 'usage limit', 'quota', '429', 'limit reached')):
        status = 429
    elif any(w in low for w in ('overloaded', '529', '503', 'temporarily unavailable', 'connection')):
        status = 503
    else:
        status = None
    return CliError(text.strip()[-800:] or f'exit code {code}', status_code=status)


class CliAgentClient(LLMClient):
    binary = ''
    provider = ''

    def __init__(
        self,
        config: LLMConfig,
        budget: QuotaBudget,
        *,
        binary: str | None = None,
        timeout: float = 300,
        effort: str = '',
        runner: Runner | None = None,
        workdir: str | None = None,
    ):
        super().__init__(config, cache=False)
        self.budget = budget
        self.quota_key = self.provider
        self.binary_path = binary or self.binary
        self.timeout = timeout
        self.effort = effort
        self.runner = runner or run_subprocess
        self.workdir = workdir or tempfile.mkdtemp(prefix=f'chatkg-{self.provider}-')
        self.on_retry = None
        self._model_override: contextvars.ContextVar[str | None] = contextvars.ContextVar(
            f'{self.provider}_model_override', default=None
        )
        self._retry_callback: contextvars.ContextVar = contextvars.ContextVar(
            f'{self.provider}_retry_callback', default=None
        )

    def _get_provider_type(self) -> str:
        return self.provider

    # ---- same context helpers as OpenRouterClient ----
    def use_model(self, model: str):
        client = self

        class ModelOverride:
            def __enter__(self):
                self.token = client._model_override.set(model)

            def __exit__(self, *_):
                client._model_override.reset(self.token)

        return ModelOverride()

    def use_retry_callback(self, callback):
        client = self

        class RetryCallback:
            def __enter__(self):
                self.token = client._retry_callback.set(callback)

            def __exit__(self, *_):
                client._retry_callback.reset(self.token)

        return RetryCallback()

    # ---- subprocess plumbing ----
    def resolve_binary(self) -> str:
        found = shutil.which(self.binary_path)
        if not found:
            raise CliError(f'Perintah {self.binary_path!r} tidak ditemukan di PATH; pasang dan login terlebih dahulu')
        return found

    def child_env(self) -> dict[str, str]:
        raise NotImplementedError

    def build_command(
        self, binary: str, model: str, system: str, schema: type[BaseModel] | None, out_file: Path
    ) -> list[str]:
        raise NotImplementedError

    def parse_output(
        self, stdout: str, stderr: str, out_file: Path, schema: type[BaseModel] | None
    ) -> tuple[str, int | None]:
        raise NotImplementedError

    async def complete(self, messages, *, model, max_tokens, temperature, json_mode, schema=None):
        """One CLI call under the quota. Returns (content, billed tokens)."""
        model = model or DEFAULT_MODEL
        system, prompt = _render(messages)
        if schema is not None or json_mode:
            prompt += '\n\n' + JSON_ONLY
        else:
            prompt += '\n\n' + NO_TOOLS
        reserve = sum(estimate_tokens(m['content']) for m in messages) + max_tokens
        reservation = await self.budget.acquire(self.quota_key, reserve)
        binary = self.resolve_binary()
        with tempfile.TemporaryDirectory(prefix='out-', dir=self.workdir) as tmp:
            out_file = Path(tmp) / 'last_message.txt'
            argv = self.build_command(binary, model, system, schema, out_file)
            code, stdout, stderr = await self.runner(argv, prompt, self.child_env(), self.workdir, self.timeout)
            try:
                content, billed = self.parse_output(stdout, stderr, out_file, schema)
            except CliError:
                raise
            except Exception:  # noqa: BLE001 - unparseable output means the CLI failed
                content, billed = '', None
            if code != 0 or (not content.strip() and (stderr.strip() or code)):
                raise _classify(content if content and code else (stderr or stdout), code)
        billed = billed or reserve
        self.budget.settle(reservation, billed)
        return content, billed

    async def _generate_response(
        self,
        messages,
        response_model: type[BaseModel] | None = None,
        max_tokens: int = 4096,
        model_size: ModelSize = ModelSize.medium,
        *,
        model: str | None = None,
    ):
        msgs = [
            {'role': m.role if m.role in ('system', 'user', 'assistant') else 'user', 'content': m.content}
            for m in messages
        ]
        chosen = self._model_override.get() or model or self.model or DEFAULT_MODEL
        last_error: Exception | None = None
        for attempt in range(1, MAX_SCHEMA_ATTEMPTS + 1):
            content, _ = await self.complete(
                msgs,
                model=chosen,
                max_tokens=max_tokens,
                temperature=self.temperature,
                json_mode=True,
                schema=response_model,
            )
            try:
                data = parse_json_object(content)
                if response_model is not None:
                    response_model.model_validate(data)
                    data = _declared_fields_only(data, response_model)
                return data
            except (TypeError, ValueError, ValidationError) as e:
                last_error = e
                logger.warning('Output %s tidak sesuai skema (percobaan %d): %s', self.provider, attempt, str(e)[:300])
                callback = self._retry_callback.get() or self.on_retry
                if callback:
                    callback(attempt, MAX_SCHEMA_ATTEMPTS, f'Output tidak sesuai skema: {str(e)[:200]}', 0)
                msgs = [
                    *msgs,
                    {'role': 'assistant', 'content': content[:4000]},
                    {'role': 'user', 'content': f'Perbaiki JSON sesuai skema respons: {str(e)[:500]}'},
                ]
        assert last_error is not None
        raise last_error


class ClaudeCodeClient(CliAgentClient):
    """Runs ``claude -p`` with the user's Claude.ai / Console login."""

    binary = 'claude'
    provider = 'claude-code'

    def child_env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k in _CLAUDE_ENV_KEEP or not _CLAUDE_ENV_DROP.match(k)}
        env.setdefault('DISABLE_AUTOUPDATER', '1')
        return env

    def build_command(self, binary, model, system, schema, out_file):
        argv = [
            binary,
            '-p',
            '--output-format',
            'json',
            '--tools',
            '',
            '--no-session-persistence',
            '--setting-sources',
            '',
            '--strict-mcp-config',
            '--system-prompt',
            system or 'Kamu adalah asisten yang menjawab dengan tepat dan ringkas.',
        ]
        if model and model != DEFAULT_MODEL:
            argv += ['--model', model]
        if self.effort:
            argv += ['--effort', self.effort]
        if schema is not None:
            argv += ['--json-schema', json.dumps(schema.model_json_schema())]
        return argv

    def parse_output(self, stdout, stderr, out_file, schema):
        data = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else {}
        if data.get('is_error'):
            status = data.get('api_error_status')
            raise _classify(str(data.get('result') or data.get('subtype') or 'Claude Code error'), status or 1)
        usage = data.get('usage') or {}
        billed = sum(
            int(usage.get(k) or 0)
            for k in ('input_tokens', 'output_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens')
        )
        structured = data.get('structured_output')
        if structured is not None:
            return json.dumps(structured, ensure_ascii=False), billed or None
        return str(data.get('result') or ''), billed or None


class CodexClient(CliAgentClient):
    """Runs ``codex exec`` with the user's ChatGPT / OpenAI login."""

    binary = 'codex'
    provider = 'codex'

    def child_env(self) -> dict[str, str]:
        return {k: v for k, v in os.environ.items() if not _CODEX_ENV_DROP.match(k)}

    def build_command(self, binary, model, system, schema, out_file):
        # Codex has no system-prompt flag; the system text is sent as developer
        # instructions so it keeps precedence over the chat content.
        argv = [
            binary,
            'exec',
            '--skip-git-repo-check',
            '--ephemeral',
            '--sandbox',
            'read-only',
            '--color',
            'never',
            '-o',
            str(out_file),
        ]
        if system:
            argv += ['-c', f'developer_instructions={json.dumps(system)}']
        if model and model != DEFAULT_MODEL:
            argv += ['-m', model]
        if self.effort:
            argv += ['-c', f'model_reasoning_effort={json.dumps(self.effort)}']
        # Graphiti's schemas are not OpenAI-strict (optional fields, $defs), which
        # --output-schema rejects; the schema is already in the prompt and the
        # reply is validated and repaired in _generate_response.
        return [*argv, '-']

    def parse_output(self, stdout, stderr, out_file, schema):
        content = out_file.read_text() if out_file.exists() else ''
        billed = None
        if match := re.search(r'tokens used\s*\n?\s*([\d,.]+)', f'{stdout}\n{stderr}'):
            billed = int(re.sub(r'\D', '', match.group(1)) or 0) or None
        return content, billed
