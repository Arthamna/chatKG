from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / '.env', REPO_ROOT / 'backend' / '.env'),
        env_file_encoding='utf-8',
        extra='ignore',
    )

    neo4j_uri: str = 'bolt://localhost:7687'
    neo4j_user: str = 'neo4j'
    neo4j_password: str = ''

    # ---- Generation ----
    # openrouter / groq use an API key (token). claude-code / codex run the
    # locally installed CLI with the user's own login; no API key needed.
    llm_provider: Literal['openrouter', 'groq', 'nvidia', 'claude-code', 'codex'] = 'openrouter'
    openrouter_api_key: str = ''
    openrouter_model: str = 'openrouter/free'
    openrouter_models: str = ''
    openrouter_max_tokens: int = 4096
    openrouter_incomplete_retries: int = 3
    openrouter_reasoning_effort: str = 'none'
    openrouter_rpm: int = 100
    openrouter_rpd: int = 100

    groq_api_key: str = ''
    groq_model: str = 'openai/gpt-oss-120b'
    groq_small_model: str = 'openai/gpt-oss-20b'
    groq_models: str = ''
    groq_reasoning_effort: str = 'low'
    groq_max_tokens: int = 4096
    groq_rpm: int = 30
    groq_tpm: int = 8000
    groq_rpd: int = 1000
    groq_tpd: int = 200000
    # Safety margin: only use this fraction of each limit.
    groq_budget_ratio: float = 0.9
    groq_answer_temperature: float = 0.2

    nvidia_api_key: str = ''
    nvidia_model: str = 'nvidia/nemotron-3-ultra-550b-a55b'
    nvidia_models: str = ''
    nvidia_max_tokens: int = 4096
    nvidia_incomplete_retries: int = 3
    nvidia_enable_thinking: bool = False
    nvidia_rpm: int = 40
    nvidia_rpd: int = 1000

    # ---- Agent CLIs (login-based; 'default' = the CLI's own configured model) ----
    claude_code_bin: str = 'claude'
    claude_code_model: str = 'sonnet'
    claude_code_models: str = 'sonnet,haiku,opus'
    claude_code_effort: str = ''
    codex_bin: str = 'codex'
    codex_model: str = 'default'
    codex_models: str = ''
    codex_effort: str = 'low'
    # Shared by both CLIs. 0 disables a limit; the subscription's own limits still apply.
    cli_timeout_seconds: float = 300
    cli_rpm: int = 0
    cli_rpd: int = 0

    # ---- CPU models ----
    entity_extractor: str = 'llm'
    gliner2_model: str = 'fastino/gliner2-base-v1'
    gliner2_threshold: float = 0.5
    embedding_model_name: str = 'intfloat/multilingual-e5-small'
    embedding_dim: int = 384
    embedding_prefix: str = 'query: '
    reranker_model_name: str = 'cross-encoder/mmarco-mMiniLMv2-L12-H384-v1'
    reranker: str = 'cross-encoder'  # cross-encoder | none
    torch_threads: int = 0

    # ---- Pipeline ----
    data_dir: Path = REPO_ROOT / 'data'
    default_tz: str = 'Asia/Jakarta'
    episode_gap_hours: float = 6
    episode_max_messages: int = 20
    ingest_incomplete_retries: int = 5
    ingest_retry_base_seconds: float = 2
    semaphore_limit: int = 2

    @property
    def quota_state_path(self) -> Path:
        return self.data_dir / f'{self.llm_provider}_quota.json'

    @property
    def uses_cli(self) -> bool:
        return self.llm_provider in ('claude-code', 'codex')

    @property
    def llm_api_key(self) -> str:
        return {
            'openrouter': self.openrouter_api_key,
            'groq': self.groq_api_key,
            'nvidia': self.nvidia_api_key,
        }.get(self.llm_provider, '')

    @property
    def llm_configured(self) -> bool:
        """Whether generation is available: an API key, or a login-based CLI."""
        return self.uses_cli or bool(self.llm_api_key)

    @property
    def llm_model(self) -> str:
        return {
            'openrouter': self.openrouter_model,
            'groq': self.groq_model,
            'nvidia': self.nvidia_model,
            'claude-code': self.claude_code_model,
            'codex': self.codex_model,
        }[self.llm_provider]

    @property
    def llm_models(self) -> list[str]:
        raw, fallback = {
            'openrouter': (self.openrouter_models, [self.openrouter_model]),
            'groq': (self.groq_models, [self.groq_model, self.groq_small_model]),
            'nvidia': (self.nvidia_models, [self.nvidia_model]),
            'claude-code': (self.claude_code_models, [self.claude_code_model]),
            'codex': (self.codex_models, [self.codex_model]),
        }[self.llm_provider]
        configured = [model.strip() for model in raw.split(',') if model.strip()] if raw else fallback
        return list(dict.fromkeys([self.llm_model, *configured]))


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    os.environ.setdefault('EMBEDDING_DIM', str(s.embedding_dim))
    os.environ.setdefault('SEMAPHORE_LIMIT', str(s.semaphore_limit))
    os.environ.setdefault('GRAPHITI_TELEMETRY_ENABLED', 'false')
    return s


get_settings()
