"""Pydantic models for typed assertions, evidence groups, revisions, snapshots, and proof traces."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

Predicate = Literal[
    'PART_OF',
    'ASSIGNED_TO',
    'PRIMARY_OWNER',
    'DEPENDS_ON',
    'DUE_AT',
    'HAS_STATUS',
]
EntityKind = Literal['Person', 'Project', 'Task']
ReviewStatus = Literal['pending', 'approved', 'rejected']
ClaimStatus = Literal['Supported', 'Contradicted', 'Undetermined', 'Conflict']
CQId = Literal['CQ1', 'CQ2', 'CQ3', 'CQ4', 'CQ5', 'CQ6', 'CQ7', 'CQ8']

PREDICATE_ARG_TYPES: dict[Predicate, tuple[EntityKind, EntityKind | None]] = {
    'PART_OF': ('Task', 'Project'),
    'ASSIGNED_TO': ('Task', 'Person'),
    'PRIMARY_OWNER': ('Task', 'Person'),
    'DEPENDS_ON': ('Task', 'Task'),
    'DUE_AT': ('Task', None),
    'HAS_STATUS': ('Task', None),
}


class EntityRecord(BaseModel):
    id: str
    label: str
    kind: EntityKind


class EvidenceItem(BaseModel):
    message_id: str | None = None
    quote: str
    recorded_at: datetime
    source_type: Literal['whatsapp', 'manual'] = 'whatsapp'
    author: str | None = None


class EvidenceGroup(BaseModel):
    items: list[EvidenceItem] = Field(min_length=1)


class Assertion(BaseModel):
    id: str
    predicate: Predicate
    subject: str
    object_value: str | datetime
    valid_from: datetime
    valid_to: datetime | None = None
    evidence_groups: list[EvidenceGroup] = Field(default_factory=list)
    review_status: ReviewStatus = 'pending'
    reviewer: str | None = None
    reviewed_at: datetime | None = None
    reason: str | None = None


class Revision(BaseModel):
    id: str
    target_id: str
    effective_at: datetime
    replacement_id: str | None = None
    evidence_groups: list[EvidenceGroup] = Field(default_factory=list)
    review_status: ReviewStatus = 'approved'
    reviewer: str | None = None
    reviewed_at: datetime | None = None
    reason: str | None = None


class GraphSnapshot(BaseModel):
    version: str = 'v1'
    policy_version: str = '1.0'
    released_at: datetime | None = None
    entities: dict[str, EntityRecord] = Field(default_factory=dict)
    assertions: list[Assertion] = Field(default_factory=list)
    revisions: list[Revision] = Field(default_factory=list)


class ProofStep(BaseModel):
    rule_id: str | None = None
    conclusion: str
    premise_ids: list[str] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    note: str = ''


class ReasonResult(BaseModel):
    cq: CQId
    status: ClaimStatus
    summary: str
    version: str
    policy_version: str
    valid_at: datetime
    evidence_cutoff: datetime
    proof_trace: list[ProofStep] = Field(default_factory=list)
    items: list[dict[str, Any]] = Field(default_factory=list)
    conflicts: list[dict[str, Any]] = Field(default_factory=list)
    missing_premises: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def validate_assertion_types(assertion: Assertion, entities: dict[str, EntityRecord]) -> str | None:
    """Return an error message if assertion subject/object entity kinds or literal values violate predicate signature."""
    expected_subj, expected_obj = PREDICATE_ARG_TYPES[assertion.predicate]
    subj = entities.get(assertion.subject)
    if subj is None or subj.kind != expected_subj:
        actual = subj.kind if subj else 'unknown'
        subj_name = subj.label if subj else assertion.subject
        return f'{assertion.predicate} membutuhkan subjek bertipe {expected_subj}, ditemukan {actual} ({subj_name}).'
    if expected_obj is not None:
        obj_id = str(assertion.object_value)
        obj = entities.get(obj_id)
        if obj is None or obj.kind != expected_obj:
            actual = obj.kind if obj else 'unknown'
            obj_name = obj.label if obj else obj_id
            return f'{assertion.predicate} membutuhkan objek bertipe {expected_obj}, ditemukan {actual} ({obj_name}).'
    elif assertion.predicate == 'HAS_STATUS':
        val = str(assertion.object_value).strip().lower()
        if val not in ('open', 'done'):
            return f"HAS_STATUS hanya mendukung nilai 'open' atau 'done', ditemukan '{assertion.object_value}'."
    elif assertion.predicate == 'DUE_AT':
        if not isinstance(assertion.object_value, datetime):
            try:
                datetime.fromisoformat(str(assertion.object_value))
            except ValueError:
                return f"DUE_AT membutuhkan timestamp ISO 8601 yang valid, ditemukan '{assertion.object_value}'."
    return None
