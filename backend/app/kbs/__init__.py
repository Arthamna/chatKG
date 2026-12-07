"""Deterministic Knowledge-Based System (KBS) layer: assertions, versioning, rules R1-R6, and proof traces."""

from .models import (
    Assertion,
    ClaimStatus,
    EntityRecord,
    EvidenceGroup,
    EvidenceItem,
    GraphSnapshot,
    Predicate,
    ProofStep,
    ReasonResult,
    ReviewStatus,
    Revision,
)
from .rules import evaluate_cq

__all__ = [
    'Assertion',
    'ClaimStatus',
    'EntityRecord',
    'EvidenceGroup',
    'EvidenceItem',
    'GraphSnapshot',
    'Predicate',
    'ProofStep',
    'ReasonResult',
    'ReviewStatus',
    'Revision',
    'evaluate_cq',
]
