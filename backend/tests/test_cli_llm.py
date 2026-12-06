import json
import os
import shutil
from pathlib import Path

import pytest
from graphiti_core.llm_client.config import LLMConfig
from graphiti_core.prompts.models import Message
from pydantic import BaseModel

from app.ai.cli_llm import ClaudeCodeClient, CliError, CodexClient, parse_json_object
from app.ai.quota import Limits, QuotaBudget
from app.config import Settings
from app.kg.graph import build_budget, build_generation


class Output(BaseModel):
    ok: bool


def fake_runner(replies):
    calls = []

    async def run(argv, stdin, env, cwd, timeout):
        calls.append({'argv': argv, 'stdin': stdin, 'env': env, 'cwd': cwd})
        reply = replies.pop(0)
        if callable(reply):
            reply = reply(argv)
        return reply

    return run, calls


def claude_reply(result='', structured=None, is_error=False):
    data = {'type': 'result', 'is_error': is_error, 'result': result, 'usage': {'input_tokens': 5, 'output_tokens': 3}}
    if structured is not None:
        data['structured_output'] = structured
    return 0 if not is_error else 1, json.dumps(data), ''


def codex_reply(text, code=0, stderr='tokens used\n1,234\n'):
    def write(argv):
        Path(argv[argv.index('-o') + 1]).write_text(text)
        return code, '', stderr

    return write


def make(cls, replies, tmp_path, model='default'):
    run, calls = fake_runner(replies)
    budget = QuotaBudget(Limits())
    client = cls(LLMConfig(model=model, temperature=0), budget, binary='sh', runner=run, workdir=str(tmp_path))
    return client, calls


async def test_claude_uses_native_json_schema_and_system_prompt(tmp_path):
    client, calls = make(ClaudeCodeClient, [claude_reply(structured={'ok': True})], tmp_path, model='sonnet')
    result = await client.generate_response(
        [Message(role='system', content='sys'), Message(role='user', content='hi')], response_model=Output
    )
    assert result == {'ok': True}
    argv = calls[0]['argv']
    assert argv[argv.index('--system-prompt') + 1].startswith('sys')
    assert argv[argv.index('--model') + 1] == 'sonnet'
    assert json.loads(argv[argv.index('--json-schema') + 1])['properties']['ok']['type'] == 'boolean'
    assert argv[argv.index('--tools') + 1] == ''
    assert calls[0]['stdin'].startswith('hi')


async def test_claude_child_env_drops_api_keys_and_parent_session(tmp_path, monkeypatch):
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'sk-test')
    monkeypatch.setenv('ANTHROPIC_BASE_URL', 'http://proxy')
    monkeypatch.setenv('CLAUDECODE', '1')
    monkeypatch.setenv('CLAUDE_CODE_OAUTH_TOKEN', 'oauth')
    client, _ = make(ClaudeCodeClient, [], tmp_path)
    env = client.child_env()
    assert 'ANTHROPIC_API_KEY' not in env and 'ANTHROPIC_BASE_URL' not in env and 'CLAUDECODE' not in env
    assert env['CLAUDE_CODE_OAUTH_TOKEN'] == 'oauth'
    assert env['PATH'] == os.environ['PATH']


async def test_claude_error_result_is_classified(tmp_path):
    client, _ = make(ClaudeCodeClient, [claude_reply('Failed to authenticate: not logged in', is_error=True)], tmp_path)
    with pytest.raises(CliError) as e:
        await client.complete(
            [{'role': 'user', 'content': 'x'}], model='', max_tokens=10, temperature=0, json_mode=False
        )
    assert e.value.status_code == 401


async def test_codex_reads_last_message_and_repairs_invalid_json(tmp_path):
    client, calls = make(CodexClient, [codex_reply('nope'), codex_reply('```json\n{"ok": false}\n```')], tmp_path)
    retries = []
    with client.use_retry_callback(lambda *a: retries.append(a)), client.use_model('gpt-x'):
        result = await client.generate_response([Message(role='user', content='hi')], response_model=Output)
    assert result == {'ok': False}
    assert len(calls) == 2 and len(retries) == 1
    argv = calls[0]['argv']
    assert argv[argv.index('-m') + 1] == 'gpt-x'
    assert argv[-1] == '-' and '--output-schema' not in argv
    assert 'Perbaiki JSON' in calls[1]['stdin']
    assert client.budget.usage('codex')['tokens_day'] == 2468


async def test_codex_default_model_and_failure(tmp_path):
    client, calls = make(CodexClient, [codex_reply('', code=1, stderr="ERROR: You've hit your usage limit")], tmp_path)
    with pytest.raises(CliError) as e:
        await client.complete(
            [{'role': 'user', 'content': 'x'}], model='', max_tokens=10, temperature=0, json_mode=False
        )
    assert e.value.status_code == 429
    assert '-m' not in calls[0]['argv']


def test_parse_json_object_tolerates_preamble():
    assert parse_json_object('Berikut JSON: {"a": 1}') == {'a': 1}
    with pytest.raises(TypeError):
        parse_json_object('[1]')


@pytest.mark.parametrize('provider', ['claude-code', 'codex'])
def test_settings_and_builder_for_cli_providers(provider, tmp_path):
    s = Settings(llm_provider=provider, data_dir=tmp_path, claude_code_bin='sh', codex_bin='sh')
    assert s.llm_configured and not s.llm_api_key
    client = build_generation(s, build_budget(s))
    assert client.provider == provider and client.quota_key == provider
    assert client.model == s.llm_model


def test_missing_binary_fails_fast(tmp_path):
    s = Settings(llm_provider='codex', data_dir=tmp_path, codex_bin='definitely-not-installed-xyz')
    with pytest.raises(CliError, match='tidak ditemukan'):
        build_generation(s, build_budget(s))


def test_app_starts_without_llm_when_cli_missing(tmp_path, monkeypatch):
    from app.api import _build
    from app.kg import graph

    calls = []

    def fake_build_graphiti(s, *, with_llm):
        calls.append(with_llm)
        if with_llm:
            raise CliError("Perintah 'claude' tidak ditemukan di PATH")
        return object(), None

    monkeypatch.setattr(graph, 'build_graphiti', fake_build_graphiti)
    s = Settings(llm_provider='claude-code', data_dir=tmp_path, claude_code_bin='definitely-not-installed-xyz')
    _, llm, budget = _build(s)
    assert calls == [True, False] and llm is None and budget is None


# ---- live: run the real CLIs (needs `claude auth login` / `codex login`) ----
live = pytest.mark.skipif(not os.environ.get('CHATKG_LIVE_CLI'), reason='set CHATKG_LIVE_CLI=1 to call real CLIs')


class Person(BaseModel):
    name: str
    role: str | None = None


class People(BaseModel):
    people: list[Person]


@live
@pytest.mark.parametrize('provider', ['codex', 'claude-code'])
async def test_live_cli_structured_and_text(provider, tmp_path):
    if not shutil.which('claude' if provider == 'claude-code' else 'codex'):
        pytest.skip('CLI not installed')
    s = Settings(llm_provider=provider, data_dir=tmp_path, claude_code_model='haiku')
    client = build_generation(s, build_budget(s))
    data = await client.generate_response(
        [
            Message(role='system', content='Ekstrak orang dari chat.'),
            Message(role='user', content='Budi: Pak Andi dosen ML minta tugas dikumpulkan besok.'),
        ],
        response_model=People,
    )
    names = ' '.join(p['name'] for p in data['people']).lower()
    assert 'budi' in names and 'andi' in names
    text, _ = await client.complete(
        [{'role': 'user', 'content': 'Jawab satu kata saja: ibu kota Indonesia?'}],
        model=s.llm_model,
        max_tokens=50,
        temperature=0,
        json_mode=False,
    )
    assert 'jakarta' in text.lower() or 'nusantara' in text.lower()
