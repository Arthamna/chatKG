from __future__ import annotations

import logging
import re
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from graphiti_core import Graphiti
from graphiti_core.edges import EntityEdge, EpisodicEdge
from graphiti_core.nodes import EntityNode, EpisodeType, EpisodicNode
from graphiti_core.prompts.models import Message
from pydantic import BaseModel, Field

from app.ingest.segment import Episode

from .ontology import EDGE_TYPE_MAP, EDGE_TYPES, ENTITY_TYPES
from .schema import Ontology

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str, dict], None]

_PREDICATE_ALIASES = {
    'DEADLINE': 'DUE_AT',
    'STATUS': 'HAS_STATUS',
}
_TASK_TO_PERSON_RELATIONS = {'ASSIGNED_TO', 'PRIMARY_OWNER'}


_LINE_TS_RE = re.compile(r'^\[(\d{2}):(\d{2})\]\s*(.+)$')


def _match_line_ts(ep: Episode, quote: str, fact: str) -> datetime:
    """Resolve the exact message timestamp inside an episode by matching quote/fact against [HH:MM] lines."""
    needle = ' '.join((quote or fact).lower().split())
    lines = [ln for ln in ep.body.splitlines() if ln.strip()]
    best_ts = ep.reference_time
    best_score = -1
    tokens = [w for w in re.findall(r'\w+', needle) if len(w) > 2]
    for ln in lines:
        m = _LINE_TS_RE.match(ln.strip())
        if not m:
            continue
        hh, mm, body = int(m.group(1)), int(m.group(2)), m.group(3).lower()
        score = 0
        if needle and needle in body:
            score += 100
        elif tokens:
            score += sum(1 for tok in tokens if tok in body)
        if score > best_score:
            best_score = score
            cand = ep.start_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if cand < ep.start_local - timedelta(hours=1):
                cand += timedelta(days=1)
            best_ts = cand.astimezone(UTC)
    return best_ts if best_score > 0 else ep.reference_time


@dataclass
class IngestReport:
    group_id: str
    done: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    nodes: int = 0
    edges: int = 0
    seconds: float = 0.0


class _ExtractedNode(BaseModel):
    name: str = Field(min_length=1)
    type: str = Field(min_length=1)
    summary: str = ''
    attributes: dict[str, Any] = Field(default_factory=dict)


class _ExtractedEdge(BaseModel):
    source: str = Field(min_length=1)
    relation: str = Field(min_length=1)
    target: str = Field(min_length=1)
    fact: str = Field(min_length=1)
    quote: str = ''
    episode: str | None = None
    valid_at: datetime | None = None
    invalid_at: datetime | None = None


class _SingleShotGraph(BaseModel):
    entities: list[_ExtractedNode] = Field(default_factory=list)
    facts: list[_ExtractedEdge] = Field(default_factory=list)


async def existing_episodes(graphiti: Graphiti, group_id: str) -> dict[str, str]:
    """name -> uuid of episodes already stored in ``group_id``."""
    records, _, _ = await graphiti.driver.execute_query(
        'MATCH (e:Episodic {group_id: $gid}) RETURN e.name AS name, e.uuid AS uuid',
        gid=group_id,
    )
    return {r['name']: r['uuid'] for r in records}


def _schema_guide(ontology: Ontology | None) -> str:
    if ontology:
        ent_desc = [
            f'- {t.name}: {t.description}'
            + (f' (atribut: {", ".join(a.name for a in t.attributes)})' if t.attributes else '')
            for t in ontology.entity_types
        ]
        edge_desc = [f'- {e.name}: {e.description}' for e in ontology.edge_types]
        map_desc = [f'- {m.source} -> {m.target}: {", ".join(m.relations)}' for m in ontology.edge_type_map]
    else:
        ent_desc = [f'- {k}: {(m.__doc__ or "").strip()}' for k, m in ENTITY_TYPES.items()]
        edge_desc = [f'- {k}: {(m.__doc__ or "").strip()}' for k, m in EDGE_TYPES.items()]
        map_desc = [f'- {s} -> {t}: {", ".join(rels)}' for (s, t), rels in EDGE_TYPE_MAP.items()]
    return (
        'Tipe Entitas:\n'
        + '\n'.join(ent_desc)
        + '\n\nTipe Relasi:\n'
        + '\n'.join(edge_desc)
        + '\n\nPemetaan Relasi:\n'
        + '\n'.join(map_desc)
    )


def _normalize_relation(name: str) -> str:
    rel = name.strip().upper().replace(' ', '_')
    return _PREDICATE_ALIASES.get(rel, rel)


async def ingest_episodes(
    graphiti: Graphiti,
    episodes: list[Episode],
    *,
    group_id: str,
    instructions: str,
    progress: ProgressCallback | None = None,
    ontology: Ontology | None = None,
) -> IngestReport:
    """Extract entities and facts for all pending episodes in ONE single LLM request."""
    report = IngestReport(group_id=group_id)
    started = time.monotonic()
    known = await existing_episodes(graphiti, group_id)
    sorted_eps = sorted(episodes, key=lambda e: e.reference_time)
    pending: list[Episode] = []
    for ep in sorted_eps:
        if ep.name in known:
            report.skipped.append(ep.name)
        else:
            pending.append(ep)

    if not pending:
        report.seconds = round(time.monotonic() - started, 2)
        return report

    if progress:
        progress('episode_start', {'i': 1, 'total': len(pending), 'name': pending[0].name})

    episode_blocks = [
        f'=== Episode {ep.name} ({ep.reference_time.isoformat()}) ===\n{ep.body}' for ep in pending
    ]
    sys_prompt = (
        'Anda mengekstrak Knowledge Graph dari percakapan WhatsApp dalam SATU langkah.\n'
        'Kembalikan satu objek JSON dengan format {"entities": [...], "facts": [...]}.\n'
        'Setiap entity berisi: name, type, summary, attributes.\n'
        'Setiap fact berisi: source (nama entity), relation, target (nama entity), fact (kalimat fakta ringkas), '
        'quote (kutipan singkat klausa relevan dari pesan sumber), episode (nama episode sumber), '
        'valid_at (ISO 8601 atau null), invalid_at (ISO 8601 jika fakta sudah diganti/usang, else null).\n'
        'Aturan penting:\n'
        '- Ekstrak fakta dari SEMUA episode yang diberikan (jangan berhenti di episode pertama).\n'
        '- Gunakan arah relasi Task -> Person untuk ASSIGNED_TO dan PRIMARY_OWNER.\n'
        '- Gunakan DUE_AT untuk tanggal/jam deadline; target WAJIB berupa timestamp ISO 8601 (mis. "2026-11-24T12:00:00+07:00"), BUKAN nama Task. JANGAN ekstrak pesan deadline sebagai HAS_STATUS open.\n'
        '- Jika deadline diundur/diubah, ekstrak deadline awal (dengan invalid_at saat perubahan) DAN deadline baru; jangan duplikasi usulan dan persetujuan menjadi dua fakta identik.\n'
        '- HAS_STATUS hanya bernilai "open" atau "done". Ekstrak SETIAP laporan status tugas (termasuk bahasa santai/daerah seperti "sek open", "sik open", "lagi debug/ngerjain" -> "open"; "wes beres", "done", "selesai" -> "done"). Jika status berubah dari open ke done, ekstrak KEDUANYA: fakta "open" (valid_at saat dilaporkan open, invalid_at saat berubah) DAN fakta "done" (valid_at waktu selesai).\n'
        '- Abaikan basa-basi/noise.\n\n'
        + _schema_guide(ontology)
        + (f'\n\nInstruksi tambahan:\n{instructions}' if instructions else '')
    )
    user_prompt = '\n\n'.join(episode_blocks)
    raw = await graphiti.llm_client.generate_response(
        [Message(role='system', content=sys_prompt), Message(role='user', content=user_prompt)],
        response_model=_SingleShotGraph,
    )
    extracted = _SingleShotGraph.model_validate(raw)

    driver = graphiti.driver
    embedder = graphiti.embedder
    now = datetime.now(UTC)

    existing_rows, _, _ = await driver.execute_query(
        'MATCH (n:Entity {group_id: $gid}) RETURN n.name AS name, n.uuid AS uuid, labels(n) AS labels',
        gid=group_id,
    )
    node_by_name: dict[str, EntityNode] = {}
    name_to_uuid: dict[str, str] = {}
    name_to_type: dict[str, str] = {}
    for r in existing_rows:
        if r.get('name'):
            k = r['name'].lower()
            name_to_uuid[k] = r['uuid']
            rest = [x for x in (r.get('labels') or []) if x != 'Entity']
            name_to_type[k] = rest[0] if rest else 'Entity'

    allowed_types = {t.name for t in ontology.entity_types} if ontology else set(ENTITY_TYPES)
    new_nodes: list[EntityNode] = []
    for item in extracted.entities:
        key = item.name.strip().lower()
        if not key or key in name_to_uuid or key in node_by_name:
            continue
        ent_type = item.type if item.type in allowed_types else 'Entity'
        labels = ['Entity'] if ent_type == 'Entity' else ['Entity', ent_type]
        node = EntityNode(
            uuid=str(uuid.uuid4()),
            name=item.name.strip(),
            group_id=group_id,
            labels=labels,
            created_at=now,
            summary=item.summary or '',
            attributes=item.attributes or {},
        )
        await node.generate_name_embedding(embedder)
        await node.save(driver)
        node_by_name[key] = node
        name_to_uuid[key] = node.uuid
        name_to_type[key] = ent_type
        new_nodes.append(node)

    # Normalize predicates, directions (Task -> Person), status values, and deduplicate identical facts.
    deduped: dict[tuple[str, str, str], tuple[str, str, str, _ExtractedEdge]] = {}
    for f in extracted.facts:
        rel = _normalize_relation(f.relation)
        src_name = f.source.strip()
        tgt_name = f.target.strip()
        src_type = name_to_type.get(src_name.lower(), '')
        tgt_type = name_to_type.get(tgt_name.lower(), '')
        if rel in _TASK_TO_PERSON_RELATIONS and src_type == 'Person' and tgt_type == 'Task':
            src_name, tgt_name = tgt_name, src_name
        if rel == 'DUE_AT':
            if tgt_name.lower() == src_name.lower() or not re.search(r'\d{4}-\d{2}-\d{2}', tgt_name):
                if f.valid_at is not None:
                    tgt_name = f.valid_at.isoformat()
                else:
                    continue
        if rel == 'HAS_STATUS':
            tgt_low = tgt_name.lower()
            if tgt_low not in ('open', 'done'):
                continue
            tgt_name = tgt_low
        key = (src_name.lower(), rel, tgt_name.lower())
        existing = deduped.get(key)
        if existing is None or (f.invalid_at is not None and existing[3].invalid_at is None):
            deduped[key] = (src_name, rel, tgt_name, f)
    normalized_facts: list[tuple[str, str, str, _ExtractedEdge]] = list(deduped.values())

    for src_name, rel, tgt_name, _ in normalized_facts:
        for endpoint, inferred_type in (
            (src_name, 'Entity'),
            (tgt_name, 'Timestamp' if rel == 'DUE_AT' else ('Status' if rel == 'HAS_STATUS' else 'Entity')),
        ):
            key = endpoint.lower()
            if key and key not in name_to_uuid:
                labels = ['Entity'] if inferred_type == 'Entity' else ['Entity', inferred_type]
                node = EntityNode(
                    uuid=str(uuid.uuid4()),
                    name=endpoint,
                    group_id=group_id,
                    labels=labels,
                    created_at=now,
                    summary='',
                    attributes={},
                )
                await node.generate_name_embedding(embedder)
                await node.save(driver)
                node_by_name[key] = node
                name_to_uuid[key] = node.uuid
                name_to_type[key] = inferred_type
                new_nodes.append(node)

    ep_nodes: dict[str, EpisodicNode] = {}
    for ep in pending:
        ep_node = EpisodicNode(
            uuid=str(uuid.uuid4()),
            name=ep.name,
            group_id=group_id,
            labels=['Episodic'],
            created_at=now,
            source=EpisodeType.message,
            source_description=ep.source_description,
            content=ep.body,
            valid_at=ep.reference_time,
        )
        await ep_node.save(driver)
        ep_nodes[ep.name] = ep_node

    default_ep = ep_nodes[pending[0].name]
    new_edges: list[EntityEdge] = []
    for src_name, rel, tgt_name, f in normalized_facts:
        src_uuid = name_to_uuid.get(src_name.lower())
        tgt_uuid = name_to_uuid.get(tgt_name.lower())
        if not src_uuid or not tgt_uuid:
            continue
        ep_node = ep_nodes.get(f.episode or '', default_ep)
        ep_src = next((ep for ep in pending if ep.name == ep_node.name), pending[0])
        msg_ts = _match_line_ts(ep_src, f.quote, f.fact)
        attrs: dict[str, Any] = {'recorded_at': msg_ts.isoformat()}
        if f.quote and f.quote.strip():
            attrs['quote'] = f.quote.strip()
        edge = EntityEdge(
            uuid=str(uuid.uuid4()),
            group_id=group_id,
            source_node_uuid=src_uuid,
            target_node_uuid=tgt_uuid,
            created_at=now,
            name=rel,
            fact=f.fact.strip(),
            episodes=[ep_node.uuid],
            valid_at=f.valid_at or msg_ts,
            invalid_at=f.invalid_at,
            reference_time=msg_ts,
            attributes=attrs,
        )
        await edge.generate_embedding(embedder)
        await edge.save(driver)
        new_edges.append(edge)

        for n_uuid in (src_uuid, tgt_uuid):
            mention = EpisodicEdge(
                uuid=str(uuid.uuid4()),
                group_id=group_id,
                source_node_uuid=ep_node.uuid,
                target_node_uuid=n_uuid,
                created_at=now,
            )
            await mention.save(driver)

    report.nodes = len(new_nodes)
    report.edges = len(new_edges)
    for i, ep in enumerate(pending, 1):
        report.done.append(ep.name)
        if progress:
            progress(
                'episode_done',
                {
                    'i': i,
                    'total': len(pending),
                    'name': ep.name,
                    'seconds': round(time.monotonic() - started, 1),
                    'nodes': [
                        f'{n.name} ({", ".join(x for x in n.labels if x != "Entity") or "Entity"})'
                        for n in new_nodes
                    ],
                    'edges': [e.fact for e in new_edges],
                },
            )

    report.seconds = round(time.monotonic() - started, 2)
    return report
