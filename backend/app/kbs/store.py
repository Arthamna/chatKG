"""Persistent per-KG KBS workspace (draft entities/assertions/revisions + released immutable snapshots)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from .models import Assertion, EntityRecord, GraphSnapshot, Revision


class KbsStoreState(BaseModel):
    draft: GraphSnapshot = Field(default_factory=lambda: GraphSnapshot(version='draft'))
    releases: list[GraphSnapshot] = Field(default_factory=list)


def _store_path(data_dir: Path, kg_id: str) -> Path:
    safe = ''.join(c if c.isalnum() or c in '-_' else '_' for c in kg_id)
    return data_dir / 'kbs' / f'{safe}.json'


def load_kbs(data_dir: Path, kg_id: str) -> KbsStoreState:
    path = _store_path(data_dir, kg_id)
    if not path.exists():
        return KbsStoreState()
    return KbsStoreState.model_validate_json(path.read_text(encoding='utf-8'))


def save_kbs(data_dir: Path, kg_id: str, state: KbsStoreState) -> KbsStoreState:
    path = _store_path(data_dir, kg_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(state.model_dump_json(indent=2), encoding='utf-8')
    tmp.replace(path)
    return state


def add_entity(data_dir: Path, kg_id: str, entity: EntityRecord) -> KbsStoreState:
    state = load_kbs(data_dir, kg_id)
    state.draft.entities[entity.id] = entity
    return save_kbs(data_dir, kg_id, state)


def add_assertion(data_dir: Path, kg_id: str, assertion: Assertion) -> KbsStoreState:
    state = load_kbs(data_dir, kg_id)
    state.draft.assertions = [a for a in state.draft.assertions if a.id != assertion.id]
    state.draft.assertions.append(assertion)
    return save_kbs(data_dir, kg_id, state)


def review_assertion(
    data_dir: Path,
    kg_id: str,
    assertion_id: str,
    *,
    review_status: str,
    reviewer: str,
    reason: str | None = None,
) -> KbsStoreState:
    state = load_kbs(data_dir, kg_id)
    for idx, a in enumerate(state.draft.assertions):
        if a.id == assertion_id:
            state.draft.assertions[idx] = a.model_copy(
                update={
                    'review_status': review_status,
                    'reviewer': reviewer,
                    'reviewed_at': datetime.now(UTC),
                    'reason': reason,
                }
            )
            return save_kbs(data_dir, kg_id, state)
    raise KeyError(f'Assertion {assertion_id!r} tidak ditemukan')


def add_revision(data_dir: Path, kg_id: str, revision: Revision) -> KbsStoreState:
    state = load_kbs(data_dir, kg_id)
    state.draft.revisions = [r for r in state.draft.revisions if r.id != revision.id]
    state.draft.revisions.append(revision)
    return save_kbs(data_dir, kg_id, state)


def release_snapshot(data_dir: Path, kg_id: str, policy_version: str = '1.0') -> GraphSnapshot:
    state = load_kbs(data_dir, kg_id)
    ver = f'v{len(state.releases) + 1}'
    snap = GraphSnapshot(
        version=ver,
        policy_version=policy_version,
        released_at=datetime.now(UTC),
        entities=dict(state.draft.entities),
        assertions=[a.model_copy() for a in state.draft.assertions if a.review_status == 'approved'],
        revisions=[r.model_copy() for r in state.draft.revisions if r.review_status == 'approved'],
    )
    state.releases.append(snap)
    save_kbs(data_dir, kg_id, state)
    return snap


def get_snapshot(data_dir: Path, kg_id: str, version: str | None = None) -> GraphSnapshot:
    state = load_kbs(data_dir, kg_id)
    if not version or version == 'draft':
        return state.draft
    for snap in state.releases:
        if snap.version == version:
            return snap
    raise KeyError(f'Versi KBS {version!r} tidak ditemukan')


def next_assertion_id(state: KbsStoreState) -> str:
    existing = {a.id for a in state.draft.assertions}
    n = len(existing) + 1
    while f'F{n}' in existing:
        n += 1
    return f'F{n}'
