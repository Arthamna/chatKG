# chatKG

Turn WhatsApp exports into editable, versioned knowledge graphs and ask questions about them. The app uses FastAPI, React, Graphiti, OpenRouter free models, CPU-hosted embedding models, and a local Neo4j container.

## Setup

Install [Docker](https://docs.docker.com/get-docker/), [uv](https://docs.astral.sh/uv/getting-started/installation/), and Node.js 20.19+ (or 22.12+).

Then, from this folder (copy `.env.example` to `.env` first):

```bash
docker compose up -d
cd backend
uv sync --locked --managed-python
uv run uvicorn app.api:app --port 8000
```

In a second terminal:

```bash
cd web && npm ci && npm run dev
```

- Set `OPENROUTER_API_KEY` in `.env` before using AI mapping, extraction, or Ask. 

The default provider is `openrouter` and the default model is `openrouter/free`; only that router or model IDs ending in `:free` are accepted. No paid fallback is used. Restart the backend after changing configuration. To retain Groq, set `LLM_PROVIDER=groq` and `GROQ_API_KEY`.

### Using Claude Code or Codex instead of an API key

If [Claude Code](https://docs.claude.com/en/docs/claude-code) or [Codex CLI](https://github.com/openai/codex) is installed, the backend can use your own login (Claude Pro/Max or ChatGPT plan) instead of an API key:

| `LLM_PROVIDER` | Log in once with | Model setting |
| --- | --- | --- |
| `claude-code` | `claude auth login` | `CLAUDE_CODE_MODEL` (`sonnet`, `haiku`, `opus`) |
| `codex` | `codex login` | `CODEX_MODEL` (`default` = your Codex config) |

Each LLM request runs `claude -p` / `codex exec` as a subprocess in an empty temp folder, with no tools and no saved session. API-key variables (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`) are removed from the subprocess so the login is always what gets used. Usage counts against your plan's limits; `CLI_RPM`/`CLI_RPD` add an optional local cap. Run `uv run chatkg check` to confirm the login works.

Each CLI call starts a new process, so extraction is slower than an API (roughly 5–20 s per request). Codex also sends its own agent instructions with each request, which uses more of your plan's quota.

Extraction is checkpointed per episode in Neo4j. `OPENROUTER_INCOMPLETE_RETRIES`
retries one truncated model response, while `INGEST_INCOMPLETE_RETRIES` retries the
outer extraction job and skips episodes that are already stored. Use
`EPISODE_MAX_MESSAGES` to keep each durable batch small (default: 20).

Neo4j Browser is available at <http://localhost:7474>. 
Local application data is written to `data/`.
Neo4j data is kept in its Docker volume.
