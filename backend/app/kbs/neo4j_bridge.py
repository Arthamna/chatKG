"""Build a KBS GraphSnapshot directly from a Neo4j KG version (draft or vN)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.kg import versions as V

from .models import (
    Assertion,
    EntityKind,
    EntityRecord,
    EvidenceGroup,
    EvidenceItem,
    GraphSnapshot,
    Predicate,
)

_PREDICATES: set[str] = {'PART_OF', 'ASSIGNED_TO', 'PRIMARY_OWNER', 'DEPENDS_ON', 'DUE_AT', 'HAS_STATUS'}
_ENTITY_KINDS: set[str] = {'Person', 'Project', 'Task'}


def _to_dt(val: Any, fallback: datetime) -> datetime:
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=UTC)
    if hasattr(val, 'to_native'):
        dt = val.to_native()
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    if isinstance(val, str):
        try:
            dt = datetime.fromisoformat(val)
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        except ValueError:
            pass
    return fallback


async def snapshot_from_neo4j(driver, kg_id: str, version: str | None = None) -> GraphSnapshot:
    kg = await V.require_kg(driver, kg_id)
    ver = version or ('latest' if kg.latest else 'draft')
    if ver == 'latest':
        ver = f'v{kg.latest}' if kg.latest else 'draft'
    group_id = V.resolve_group(kg_id, ver)

    node_rows = await V._q(
        driver,
        'MATCH (n:Entity {group_id: $gid}) '
        "RETURN n.uuid AS uuid, n.name AS name, [x IN labels(n) WHERE x <> 'Entity'][0] AS kind",
        gid=group_id,
    )
    entities: dict[str, EntityRecord] = {}
    for r in node_rows:
        kind = r.get('kind')
        if kind in _ENTITY_KINDS and r.get('uuid') and r.get('name'):
            entities[r['uuid']] = EntityRecord(
                id=r['uuid'],
                label=r['name'],
                kind=kind,  # type: ignore[arg-type]
            )

    edge_rows = await V._q(
        driver,
        'MATCH (a:Entity {group_id: $gid})-[r:RELATES_TO]->(b:Entity {group_id: $gid}) '
        'RETURN r.uuid AS uuid, r.name AS rel, a.uuid AS src, b.uuid AS tgt, b.name AS tgt_name, '
        '  r.fact AS fact, r.quote AS quote, r.valid_at AS valid_at, r.invalid_at AS invalid_at, '
        '  r.created_at AS created_at',
        gid=group_id,
    )
    now = datetime.now(UTC)
    assertions: list[Assertion] = []
    for idx, r in enumerate(edge_rows, 1):
        rel = r.get('rel')
        if rel not in _PREDICATES:
            continue
        pred: Predicate = rel  # type: ignore[assignment]
        created = _to_dt(r.get('created_at'), now)
        valid_from = _to_dt(r.get('valid_at'), created)
        valid_to = _to_dt(r['invalid_at'], now) if r.get('invalid_at') is not None else None
        obj_val = str(r.get('tgt_name') or '') if pred in ('DUE_AT', 'HAS_STATUS') else str(r['tgt'])
        quote = (r.get('quote') or r.get('fact') or '').strip() or pred
        assertions.append(
            Assertion(
                id=f'F{idx}',
                predicate=pred,
                subject=str(r['src']),
                object_value=obj_val,
                valid_from=valid_from,
                valid_to=valid_to,
                evidence_groups=[
                    EvidenceGroup(
                        items=[
                            EvidenceItem(
                                message_id=str(r['uuid'])[:8],
                                quote=quote,
                                recorded_at=created,
                                source_type='whatsapp',
                            )
                        ]
                    )
                ],
                review_status='approved',
            )
        )

    return GraphSnapshot(version=ver, entities=entities, assertions=assertions)
