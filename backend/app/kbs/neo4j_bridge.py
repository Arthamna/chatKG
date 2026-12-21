"""Build a KBS GraphSnapshot directly from a Neo4j KG version (draft or vN)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.kg import versions as V

from . import store as kbs_store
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

    ep_rows = await V._q(
        driver,
        'MATCH (e:Episodic {group_id: $gid}) RETURN e.uuid AS uuid, e.valid_at AS valid_at',
        gid=group_id,
    )
    now = datetime.now(UTC)
    ep_times: dict[str, datetime] = {}
    for er in ep_rows:
        if er.get('uuid') and er.get('valid_at') is not None:
            ep_times[str(er['uuid'])] = _to_dt(er['valid_at'], now)

    edge_rows = await V._q(
        driver,
        'MATCH (a:Entity {group_id: $gid})-[r:RELATES_TO]->(b:Entity {group_id: $gid}) '
        'RETURN r.uuid AS uuid, r.name AS rel, a.uuid AS src, b.uuid AS tgt, b.name AS tgt_name, '
        '  r.fact AS fact, r.quote AS quote, r.valid_at AS valid_at, r.invalid_at AS invalid_at, '
        '  r.created_at AS created_at, r.reference_time AS reference_time, r.recorded_at AS recorded_at, '
        '  r.review_status AS review_status, coalesce(r.episodes, []) AS episodes',
        gid=group_id,
    )
    assertions: list[Assertion] = []
    for idx, r in enumerate(edge_rows, 1):
        rel = r.get('rel')
        if rel not in _PREDICATES:
            continue
        pred: Predicate = rel  # type: ignore[assignment]
        created = _to_dt(r.get('created_at'), now)
        if r.get('recorded_at') is not None:
            recorded = _to_dt(r.get('recorded_at'), created)
        elif r.get('reference_time') is not None:
            recorded = _to_dt(r.get('reference_time'), created)
        else:
            ep_dts = [ep_times[str(eid)] for eid in (r.get('episodes') or []) if str(eid) in ep_times]
            recorded = max(ep_dts) if ep_dts else created
        valid_from = _to_dt(r.get('valid_at'), recorded)
        valid_to = _to_dt(r['invalid_at'], now) if r.get('invalid_at') is not None else None
        obj_val = str(r.get('tgt_name') or '') if pred in ('DUE_AT', 'HAS_STATUS') else str(r['tgt'])
        quote = (r.get('quote') or r.get('fact') or '').strip() or pred
        rev_status = r.get('review_status')
        review_status = rev_status if rev_status in ('pending', 'approved', 'rejected') else 'approved'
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
                                recorded_at=recorded,
                                source_type='whatsapp',
                            )
                        ]
                    )
                ],
                review_status=review_status,  # type: ignore[arg-type]
            )
        )

    return GraphSnapshot(version=ver, entities=entities, assertions=assertions)


def merge_snapshots(neo_snap: GraphSnapshot, kbs_snap: GraphSnapshot) -> GraphSnapshot:
    """Merge Neo4j-derived snapshot with KBS store reviews, revisions, and manual assertions."""
    if not neo_snap.assertions and not neo_snap.entities:
        return kbs_snap
    if not kbs_snap.assertions and not kbs_snap.entities and not kbs_snap.revisions:
        return neo_snap

    entities = {**neo_snap.entities, **kbs_snap.entities}
    merged_assertions = list(neo_snap.assertions)
    idx_by_id = {a.id: i for i, a in enumerate(merged_assertions)}

    for ka in kbs_snap.assertions:
        existing_idx = idx_by_id.get(ka.id)
        if existing_idx is not None and ka.subject in neo_snap.entities:
            merged_assertions[existing_idx] = ka
        elif existing_idx is None:
            idx_by_id[ka.id] = len(merged_assertions)
            merged_assertions.append(ka)
        else:
            # Avoid ID collision when KBS store has independent F1..Fn assertions alongside Neo4j.
            new_id = f'K_{ka.id}'
            while new_id in idx_by_id:
                new_id = f'K_{new_id}'
            idx_by_id[new_id] = len(merged_assertions)
            merged_assertions.append(ka.model_copy(update={'id': new_id}))

    rev_by_id = {r.id: r for r in neo_snap.revisions}
    for kr in kbs_snap.revisions:
        rev_by_id[kr.id] = kr

    return GraphSnapshot(
        version=neo_snap.version,
        policy_version=kbs_snap.policy_version or neo_snap.policy_version,
        released_at=kbs_snap.released_at or neo_snap.released_at,
        entities=entities,
        assertions=merged_assertions,
        revisions=list(rev_by_id.values()),
    )


async def resolve_snapshot(
    driver,
    data_dir: Path,
    kg_id: str,
    version: str | None = None,
) -> GraphSnapshot:
    """Return a single unified GraphSnapshot combining Neo4j KG data and KBS store state."""
    neo_snap = await snapshot_from_neo4j(driver, kg_id, version)
    try:
        kbs_snap = kbs_store.get_snapshot(data_dir, kg_id, version)
    except KeyError:
        if not neo_snap.assertions and not neo_snap.entities:
            raise
        kbs_snap = kbs_store.load_kbs(data_dir, kg_id).draft
    return merge_snapshots(neo_snap, kbs_snap)
