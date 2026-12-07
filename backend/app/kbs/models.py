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
