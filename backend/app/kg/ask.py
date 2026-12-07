"""Ask: search a KG version and answer with citations (design §7)."""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from datetime import datetime

from graphiti_core import Graphiti
from graphiti_core.search.search_config_recipes import COMBINED_HYBRID_SEARCH_CROSS_ENCODER
from graphiti_core.search.search_filters import ComparisonOperator, DateFilter, SearchFilters

from app.ai.groq_llm import BudgetedGroqClient
from app.ai.openrouter_llm import IncompleteCompletion, OpenRouterClient

SYSTEM_PROMPT = """\
Kamu menjawab pertanyaan berdasarkan knowledge graph yang diekstrak dari chat.
- Jawab HANYA dari konteks yang diberikan (Fakta bernomor dan/atau Struktur Graf), dalam Bahasa Indonesia.
- Sertakan sitasi [n] setelah setiap klaim yang berasal dari Fakta bernomor.
- Jika pengguna menanyakan opini, evaluasi, kondisi, bentuk, atau ringkasan dari draft/graf (mis. "menurutmu draft/graf ini bagaimana"), rangkum dan ulas isi graf secara objektif berdasarkan Fakta dan Struktur Graf (sebutkan proyek, tugas, pembagian peran/PJ, ketergantungan, serta bagian yang masih kosong/usang jika terlihat).
- Jika sebuah fakta sudah usang (ada tanggal berakhir), sebutkan.
- Jawab "Tidak ada di KG versi ini." HANYA jika Fakta dan Struktur Graf sama sekali kosong atau menanyakan fakta spesifik yang memang tidak ada di konteks.
- Jangan menebak tanggal yang ditandai tidak pasti."""

NO_ANSWER = 'Tidak ada di KG versi ini.'
EMPTY_ANSWER_RETRIES = 2


class AskRetryableError(RuntimeError):
    def __init__(self, message: str, *, code: str, retry_after: int = 1) -> None:
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


def _retryable_error(error: Exception) -> AskRetryableError | None:
    if isinstance(error, IncompleteCompletion):
        return AskRetryableError('Response Terpotong, mencoba ulang kembali', code='response_truncated', retry_after=1)
    status = getattr(error, 'status_code', None)
    text = str(error).lower()
    if status in (402, 429) or any(word in text for word in ('rate limit', 'quota', 'kuota', 'insufficient')):
        return AskRetryableError(
            'Kuota model gratis belum mencukupi, mencoba ulang kembali', code='free_model_quota', retry_after=2
        )
    if status in (408, 502, 503, 504) or any(word in text for word in ('connection', 'temporarily unavailable')):
        return AskRetryableError(
            'Model gratis sementara tidak tersedia, mencoba ulang kembali',
            code='model_unavailable',
            retry_after=2,
        )
    return None


@dataclass
class Reference:
    n: int
    edge_uuid: str
    fact: str
    valid_at: str | None
    invalid_at: str | None


@dataclass
class Answer:
    answer: str
    references: list[Reference]
    ms: int
    group_id: str


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


async def _graph_overview(driver, group_id: str) -> str:
    """Compact structural summary of all nodes and edges in ``group_id`` for meta/overview questions."""
    if driver is None:
        return ''
    node_rows, _, _ = await driver.execute_query(
        'MATCH (n:Entity {group_id: $gid}) '
        "RETURN n.name AS name, [x IN labels(n) WHERE x <> 'Entity'][0] AS kind "
        'ORDER BY kind, n.name LIMIT 60',
        gid=group_id,
    )
    edge_rows, _, _ = await driver.execute_query(
        'MATCH (a:Entity {group_id: $gid})-[r:RELATES_TO]->(b:Entity {group_id: $gid}) '
        'RETURN a.name AS s, r.name AS rel, b.name AS t, r.valid_at AS valid_at, r.invalid_at AS invalid_at '
        'ORDER BY r.name, a.name, b.name LIMIT 80',
        gid=group_id,
    )
    if not node_rows and not edge_rows:
        return ''
    by_kind: dict[str, list[str]] = {}
    for r in node_rows:
        kind = r.get('kind') or 'Entity'
        by_kind.setdefault(kind, []).append(r['name'])
    parts = [f'Total: {len(node_rows)} node, {len(edge_rows)} relasi.']
    for kind, names in by_kind.items():
        parts.append(f'- {kind} ({len(names)}): {", ".join(names)}')
    if edge_rows:
        parts.append('Relasi:')
        for e in edge_rows:
            va = e.get('valid_at')
            ia = e.get('invalid_at')
            v_str = va.isoformat() if hasattr(va, 'isoformat') else (str(va) if va else '?')
            if ia:
                i_str = ia.isoformat() if hasattr(ia, 'isoformat') else str(ia)
                suffix = f' [valid {v_str} – {i_str}, usang]'
            elif va:
                suffix = f' [valid {v_str} – sekarang]'
            else:
                suffix = ''
            parts.append(f'- {e["s"]} —{e["rel"]}→ {e["t"]}{suffix}')
    return '\n'.join(parts)


async def ask(
    graphiti: Graphiti,
    llm: BudgetedGroqClient | OpenRouterClient,
    question: str,
    *,
    group_id: str,
    top_k: int = 10,
    point_in_time: datetime | None = None,
    include_invalid: bool = False,
    model: str | None = None,
    temperature: float = 0.2,
) -> Answer:
    t0 = time.monotonic()
    config = copy.deepcopy(COMBINED_HYBRID_SEARCH_CROSS_ENCODER)
    config.limit = top_k

    search_filter = SearchFilters()
    if point_in_time is not None:
        search_filter.valid_at = [
            [DateFilter(date=point_in_time, comparison_operator=ComparisonOperator.less_than_equal)]
        ]
        search_filter.invalid_at = [
            [DateFilter(comparison_operator=ComparisonOperator.is_null)],
            [DateFilter(date=point_in_time, comparison_operator=ComparisonOperator.greater_than)],
        ]
    elif not include_invalid:
        search_filter.invalid_at = [[DateFilter(comparison_operator=ComparisonOperator.is_null)]]

    results = await graphiti.search_(question, config=config, group_ids=[group_id], search_filter=search_filter)

    refs = [Reference(i, e.uuid, e.fact, _iso(e.valid_at), _iso(e.invalid_at)) for i, e in enumerate(results.edges, 1)]
    lines = [f'[{r.n}] {r.fact} (valid {r.valid_at or "?"} – {r.invalid_at or "sekarang"})' for r in refs]
    nodes = [] if point_in_time else [f'- {n.name}: {n.summary}' for n in results.nodes[:5] if n.summary]
    overview = '' if point_in_time else await _graph_overview(getattr(graphiti, 'driver', None), group_id)
    if not lines and not nodes and not overview:
        return Answer(NO_ANSWER, [], int((time.monotonic() - t0) * 1000), group_id)

    context = 'Fakta:\n' + ('\n'.join(lines) or '(tidak ada)')
    if nodes:
        context += '\n\nEntitas:\n' + '\n'.join(nodes)
    if overview:
        context += '\n\nStruktur Graf:\n' + overview
    content = ''
    for _ in range(1 + EMPTY_ANSWER_RETRIES):
        try:
            content, _ = await llm.complete(
                [
                    {'role': 'system', 'content': SYSTEM_PROMPT},
                    {'role': 'user', 'content': f'{context}\n\nPertanyaan: {question}'},
                ],
                model=model or llm.model or '',
                max_tokens=1024,
                temperature=temperature,
                json_mode=False,
            )
        except Exception as error:
            if retryable := _retryable_error(error):
                raise retryable from error
            raise
        if content.strip():
            break
    return Answer(content.strip() or NO_ANSWER, refs, int((time.monotonic() - t0) * 1000), group_id)
