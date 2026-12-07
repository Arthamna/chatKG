"""All 20 proposal test cases (T01-T20) covering CQ1-CQ8, R1-R6, conflicts, cutoffs, and proof traces."""

from __future__ import annotations

from datetime import UTC, datetime

from app.kbs.models import Assertion, EntityRecord, EvidenceGroup, EvidenceItem, GraphSnapshot, Revision
from app.kbs.rules import evaluate_cq


def _dt(h: int, m: int = 0, day: int = 12) -> datetime:
    return datetime(2026, 11, day, h, m, tzinfo=UTC)


def _ev(quote: str, at: datetime, msg_id: str = 'm1') -> list[EvidenceGroup]:
    return [EvidenceGroup(items=[EvidenceItem(message_id=msg_id, quote=quote, recorded_at=at)])]


def _a(
    aid: str,
    pred: str,
    subj: str,
    obj,
    start: datetime,
    end: datetime | None = None,
    quote: str = 'bukti',
    rec: datetime | None = None,
    msg_id: str = 'm1',
) -> Assertion:
    return Assertion(
        id=aid,
        predicate=pred,  # type: ignore[arg-type]
        subject=subj,
        object_value=obj,
        valid_from=start,
        valid_to=end,
        evidence_groups=_ev(quote, rec or start, msg_id),
        review_status='approved',
    )


def _snap(*assertions: Assertion, revisions: list[Revision] | None = None, version: str = 'v1') -> GraphSnapshot:
    entities = {
        'p_nara': EntityRecord(id='p_nara', label='Nara', kind='Person'),
        'p_bima': EntityRecord(id='p_bima', label='Bima', kind='Person'),
        'g_demo': EntityRecord(id='g_demo', label='Proyek Demo', kind='Project'),
        'g_lain': EntityRecord(id='g_lain', label='Proyek Lain', kind='Project'),
        't_x': EntityRecord(id='t_x', label='Tugas X', kind='Task'),
        't_y': EntityRecord(id='t_y', label='Tugas Y', kind='Task'),
    }
    return GraphSnapshot(version=version, entities=entities, assertions=list(assertions), revisions=revisions or [])


def test_t01_cq1_list_project_tasks():
    s = _snap(_a('F1', 'PART_OF', 't_x', 'g_demo', _dt(9)), _a('F2', 'PART_OF', 't_y', 'g_lain', _dt(9)))
    r = evaluate_cq(s, 'CQ1', valid_at=_dt(10), target_id='g_demo')
    assert r.status == 'Supported'
    assert [i['task_id'] for i in r.items] == ['t_x']


def test_t02_cq2_list_assignees_with_sources():
    s = _snap(
        _a('F1', 'ASSIGNED_TO', 't_x', 'p_nara', _dt(9), quote='Nara kerjain X', msg_id='m10'),
        _a('F2', 'ASSIGNED_TO', 't_x', 'p_bima', _dt(9), quote='Bima ikut X', msg_id='m11'),
    )
    r = evaluate_cq(s, 'CQ2', valid_at=_dt(10), target_id='t_x')
    assert r.status == 'Supported'
    assert {i['person_id'] for i in r.items} == {'p_nara', 'p_bima'}
    assert len(r.proof_trace) == 2


def test_t03_cq3_r1_assigned_to_project_supported():
    s = _snap(
        _a('F12', 'ASSIGNED_TO', 't_x', 'p_nara', _dt(9), msg_id='m12'),
        _a('F19', 'PART_OF', 't_x', 'g_demo', _dt(9), msg_id='m19'),
    )
    r = evaluate_cq(s, 'CQ3', valid_at=_dt(10), target_id='g_demo', secondary_id='p_nara')
    assert r.status == 'Supported'
    assert r.proof_trace[0].rule_id == 'R1'
    assert set(r.proof_trace[0].premise_ids) == {'F12', 'F19'}


def test_t04_cq3_missing_project_link_undetermined():
    s = _snap(_a('F12', 'ASSIGNED_TO', 't_x', 'p_nara', _dt(9)))
    r = evaluate_cq(s, 'CQ3', valid_at=_dt(10), target_id='g_demo', secondary_id='p_nara')
    assert r.status == 'Undetermined'


def test_t05_cq4_r2_overdue_supported():
    s = _snap(_a('F1', 'DUE_AT', 't_x', _dt(14), _dt(9)), _a('F2', 'HAS_STATUS', 't_x', 'open', _dt(9)))
    r = evaluate_cq(s, 'CQ4', valid_at=_dt(15), target_id='t_x')
    assert r.status == 'Supported'
    assert {step.rule_id for step in r.proof_trace} >= {'R5', 'R2'}


def test_t06_cq4_exact_deadline_contradicted():
    s = _snap(_a('F1', 'DUE_AT', 't_x', _dt(14), _dt(9)), _a('F2', 'HAS_STATUS', 't_x', 'open', _dt(9)))
    r = evaluate_cq(s, 'CQ4', valid_at=_dt(14), target_id='t_x')
    assert r.status == 'Contradicted'


def test_t07_cq4_done_task_contradicted():
    s = _snap(_a('F1', 'DUE_AT', 't_x', _dt(14), _dt(9)), _a('F2', 'HAS_STATUS', 't_x', 'done', _dt(13)))
    r = evaluate_cq(s, 'CQ4', valid_at=_dt(15), target_id='t_x')
    assert r.status == 'Contradicted'


def test_t08_cq4_expired_open_interval_undetermined():
    s = _snap(_a('F1', 'DUE_AT', 't_x', _dt(14), _dt(9)), _a('F2', 'HAS_STATUS', 't_x', 'open', _dt(9), _dt(13)))
    r = evaluate_cq(s, 'CQ4', valid_at=_dt(15), target_id='t_x')
    assert r.status == 'Undetermined'


def test_t09_cq5_r3_blocked_supported():
    s = _snap(
        _a('F1', 'DEPENDS_ON', 't_x', 't_y', _dt(9)),
        _a('F2', 'HAS_STATUS', 't_x', 'open', _dt(9)),
        _a('F3', 'HAS_STATUS', 't_y', 'open', _dt(9)),
    )
    r = evaluate_cq(s, 'CQ5', valid_at=_dt(10), target_id='t_x')
    assert r.status == 'Supported'
    assert any(step.rule_id == 'R3' for step in r.proof_trace)


def test_t10_cq5_unverified_prereq_status_undetermined():
    s = _snap(_a('F1', 'DEPENDS_ON', 't_x', 't_y', _dt(9)), _a('F2', 'HAS_STATUS', 't_x', 'open', _dt(9)))
    r = evaluate_cq(s, 'CQ5', valid_at=_dt(10), target_id='t_x')
    assert r.status == 'Undetermined'


def test_t11_cq5_dependency_cycle_conflict():
    s = _snap(
        _a('F1', 'DEPENDS_ON', 't_x', 't_y', _dt(9)),
        _a('F2', 'DEPENDS_ON', 't_y', 't_x', _dt(9)),
        _a('F3', 'HAS_STATUS', 't_x', 'open', _dt(9)),
        _a('F4', 'HAS_STATUS', 't_y', 'open', _dt(9)),
    )
    r = evaluate_cq(s, 'CQ5', valid_at=_dt(10), target_id='t_x', secondary_id='t_y')
    assert r.status == 'Conflict'
    assert len(r.conflicts) == 2


def test_t12_cq7_r4_owner_conflict_detected():
    s = _snap(
        _a('F1', 'ASSIGNED_TO', 't_x', 'p_nara', _dt(9)),
        _a('F2', 'ASSIGNED_TO', 't_x', 'p_bima', _dt(9)),
        _a('F3', 'PRIMARY_OWNER', 't_x', 'p_nara', _dt(9)),
        _a('F4', 'PRIMARY_OWNER', 't_x', 'p_bima', _dt(9)),
    )
    r = evaluate_cq(s, 'CQ7', valid_at=_dt(10), target_id='t_x')
    assert r.status == 'Conflict'
    assert any(step.rule_id == 'R4' for step in r.proof_trace)


def test_t13_cq7_one_person_leads_two_tasks_no_conflict():
    s = _snap(
        _a('F1', 'ASSIGNED_TO', 't_x', 'p_nara', _dt(9)),
        _a('F2', 'ASSIGNED_TO', 't_y', 'p_nara', _dt(9)),
        _a('F3', 'PRIMARY_OWNER', 't_x', 'p_nara', _dt(9)),
        _a('F4', 'PRIMARY_OWNER', 't_y', 'p_nara', _dt(9)),
    )
    r = evaluate_cq(s, 'CQ7', valid_at=_dt(10))
    assert r.status == 'Contradicted'


def test_t14_cq7_handover_at_exact_boundary_no_conflict():
    s = _snap(
        _a('F1', 'ASSIGNED_TO', 't_x', 'p_nara', _dt(9)),
        _a('F2', 'ASSIGNED_TO', 't_x', 'p_bima', _dt(12)),
        _a('F3', 'PRIMARY_OWNER', 't_x', 'p_nara', _dt(9), _dt(12)),
        _a('F4', 'PRIMARY_OWNER', 't_x', 'p_bima', _dt(12)),
    )
    r = evaluate_cq(s, 'CQ7', valid_at=_dt(12), target_id='t_x')
    assert r.status == 'Contradicted'


def test_t15_cq6_overdue_without_primary_owner_undetermined():
    s = _snap(_a('F1', 'DUE_AT', 't_x', _dt(14), _dt(9)), _a('F2', 'HAS_STATUS', 't_x', 'open', _dt(9)))
    r = evaluate_cq(s, 'CQ6', valid_at=_dt(15), target_id='t_x')
    assert r.status == 'Undetermined'
    assert any(step.rule_id == 'R2' for step in r.proof_trace)


def test_t16_cq6_r6_follow_up_contact_supported():
    s = _snap(
        _a('F1', 'DUE_AT', 't_x', _dt(14), _dt(9)),
        _a('F2', 'HAS_STATUS', 't_x', 'open', _dt(9)),
        _a('F3', 'ASSIGNED_TO', 't_x', 'p_nara', _dt(9)),
        _a('F4', 'PRIMARY_OWNER', 't_x', 'p_nara', _dt(9)),
    )
    r = evaluate_cq(s, 'CQ6', valid_at=_dt(15), target_id='t_x')
    assert r.status == 'Supported'
    assert {step.rule_id for step in r.proof_trace} >= {'R5', 'R2', 'R6'}
    assert r.items[0]['person_id'] == 'p_nara'


def test_t17_cq6_owner_conflict_blocks_r6():
    s = _snap(
        _a('F1', 'DUE_AT', 't_x', _dt(14), _dt(9)),
        _a('F2', 'HAS_STATUS', 't_x', 'open', _dt(9)),
        _a('F3', 'ASSIGNED_TO', 't_x', 'p_nara', _dt(9)),
        _a('F4', 'ASSIGNED_TO', 't_x', 'p_bima', _dt(9)),
        _a('F5', 'PRIMARY_OWNER', 't_x', 'p_nara', _dt(9)),
        _a('F6', 'PRIMARY_OWNER', 't_x', 'p_bima', _dt(9)),
    )
    r = evaluate_cq(s, 'CQ6', valid_at=_dt(15), target_id='t_x')
    assert r.status == 'Conflict'
    assert any(step.rule_id == 'R4' for step in r.proof_trace)
    assert not any(step.rule_id == 'R6' for step in r.proof_trace)


def test_t18_cq8_retroactive_correction_with_evidence_cutoff():
    open_a = _a('F1', 'HAS_STATUS', 't_x', 'open', _dt(14), _dt(15), rec=_dt(14))
    done_a = _a('F2', 'HAS_STATUS', 't_x', 'done', _dt(14, 30), rec=_dt(15, 10))
    rev = Revision(id='REV1', target_id='F1', effective_at=_dt(14, 30), replacement_id='F2', evidence_groups=_ev('koreksi', _dt(15, 10)))
    s = _snap(open_a, done_a, revisions=[rev])

    r_early = evaluate_cq(s, 'CQ8', valid_at=_dt(14, 45), evidence_cutoff=_dt(14, 45), target_id='t_x')
    assert r_early.status == 'Supported' and r_early.items[0]['status'] == 'open'

    r_late = evaluate_cq(s, 'CQ8', valid_at=_dt(14, 45), evidence_cutoff=_dt(15, 10), target_id='t_x')
    assert r_late.status == 'Supported' and r_late.items[0]['status'] == 'done'


def test_t19_cq4_version_comparison_v1_vs_v2():
    s_v1 = _snap(_a('F1', 'DUE_AT', 't_x', _dt(14), _dt(9)), _a('F2', 'HAS_STATUS', 't_x', 'open', _dt(9)), version='v1')
    rev = Revision(id='REV1', target_id='F1', effective_at=_dt(16), replacement_id='F3', evidence_groups=_ev('undur ke 18.00', _dt(16)))
    s_v2 = _snap(
        _a('F1', 'DUE_AT', 't_x', _dt(14), _dt(9)),
        _a('F2', 'HAS_STATUS', 't_x', 'open', _dt(9)),
        _a('F3', 'DUE_AT', 't_x', _dt(18), _dt(16), rec=_dt(16)),
        revisions=[rev],
        version='v2',
    )
    r1 = evaluate_cq(s_v1, 'CQ4', valid_at=_dt(17), evidence_cutoff=_dt(17), target_id='t_x')
    r2 = evaluate_cq(s_v2, 'CQ4', valid_at=_dt(17), evidence_cutoff=_dt(17), target_id='t_x')
    assert r1.status == 'Supported' and r2.status == 'Contradicted'


def test_t20_cq8_overlapping_open_and_done_conflict():
    s = _snap(
        _a('F1', 'HAS_STATUS', 't_x', 'open', _dt(14), _dt(16)),
        _a('F2', 'HAS_STATUS', 't_x', 'done', _dt(14, 30), _dt(16)),
    )
    r = evaluate_cq(s, 'CQ8', valid_at=_dt(15), target_id='t_x')
    assert r.status == 'Conflict'
    assert len(r.conflicts) == 2
