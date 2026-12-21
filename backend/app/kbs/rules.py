"""Deterministic rule engine (R1-R6), temporal cutoff filtering, conflict detection, and proof traces."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from .models import (
    Assertion,
    ClaimStatus,
    CQId,
    EvidenceGroup,
    GraphSnapshot,
    Predicate,
    ProofStep,
    ReasonResult,
    validate_assertion_types,
)


def _norm_dt(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _has_evidence_at(groups: list[EvidenceGroup], cutoff: datetime) -> list[dict[str, Any]] | None:
    """Return the first evidence group whose items are all recorded at or before ``cutoff``."""
    c = _norm_dt(cutoff)
    for g in groups:
        if g.items and all(_norm_dt(item.recorded_at) <= c for item in g.items):
            return [item.model_dump(mode='json') for item in g.items]
    return None


def _in_half_open(a: datetime, b: datetime | None, t: datetime) -> bool:
    tn = _norm_dt(t)
    if tn < _norm_dt(a):
        return False
    if b is not None and tn >= _norm_dt(b):
        return False
    return True


class _CompiledState:
    """Snapshot materialized at (valid_at=t, evidence_cutoff=c)."""

    def __init__(self, snapshot: GraphSnapshot, valid_at: datetime, cutoff: datetime) -> None:
        self.snapshot = snapshot
        self.t = valid_at
        self.c = cutoff
        self.active: list[tuple[Assertion, list[dict[str, Any]]]] = []
        self.by_pred: dict[Predicate, list[tuple[Assertion, list[dict[str, Any]]]]] = defaultdict(list)
        self.evidence_by_id: dict[str, list[dict[str, Any]]] = {}
        self.held_cycles: set[str] = set()
        self.cycle_details: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self.revision_by_assertion: dict[str, list[ProofStep]] = defaultdict(list)
        self._compile()

    def _compile(self) -> None:
        # 1. Determine approved assertions with qualifying evidence, and apply qualifying revisions.
        closed_at: dict[str, datetime] = {}
        for rev in self.snapshot.revisions:
            if rev.review_status != 'approved':
                continue
            rev_ev = _has_evidence_at(rev.evidence_groups, self.c)
            if rev_ev is None:
                continue
            prev = closed_at.get(rev.target_id)
            if prev is None or _norm_dt(rev.effective_at) < _norm_dt(prev):
                closed_at[rev.target_id] = rev.effective_at
            rev_step = ProofStep(
                rule_id='REV',
                conclusion=f'Revision({rev.id}: closes {rev.target_id} at {rev.effective_at.isoformat()})',
                premise_ids=[rev.id, *([rev.replacement_id] if rev.replacement_id else [])],
                evidence=rev_ev,
                note=rev.reason or f'Menutup interval fakta {rev.target_id} pada {rev.effective_at.isoformat()}.',
            )
            self.revision_by_assertion[rev.target_id].append(rev_step)
            if rev.replacement_id:
                self.revision_by_assertion[rev.replacement_id].append(rev_step)

        for a in self.snapshot.assertions:
            if a.review_status != 'approved':
                continue
            type_err = validate_assertion_types(a, self.snapshot.entities)
            if type_err is not None:
                self.warnings.append(f'Fakta diabaikan: {type_err}')
                continue
            ev = _has_evidence_at(a.evidence_groups, self.c)
            if ev is None:
                continue
            self.evidence_by_id[a.id] = ev
            effective_end = a.valid_to
            if a.id in closed_at:
                rev_end = closed_at[a.id]
                if effective_end is None or _norm_dt(rev_end) < _norm_dt(effective_end):
                    effective_end = rev_end
            if _in_half_open(a.valid_from, effective_end, self.t):
                updated = a.model_copy(update={'valid_to': effective_end})
                self.active.append((updated, ev))
                self.by_pred[a.predicate].append((updated, ev))

        self._detect_dependency_cycles()

    def _detect_dependency_cycles(self) -> None:
        adj: dict[str, list[tuple[str, Assertion]]] = defaultdict(list)
        deps = self.by_pred['DEPENDS_ON']
        for a, _ in deps:
            adj[a.subject].append((str(a.object_value), a))

        def reaches(start: str, target: str) -> bool:
            seen = set()
            stack = [start]
            while stack:
                cur = stack.pop()
                if cur == target:
                    return True
                if cur in seen:
                    continue
                seen.add(cur)
                for nxt, _ in adj.get(cur, ()):
                    stack.append(nxt)
            return False

        for a, ev in deps:
            src, dst = a.subject, str(a.object_value)
            if src == dst or reaches(dst, src):
                self.held_cycles.add(a.id)
                self.cycle_details.append(
                    {
                        'type': 'depends_on_cycle',
                        'assertion_id': a.id,
                        'source': src,
                        'target': dst,
                        'evidence': ev,
                    }
                )

    def label(self, entity_id: str) -> str:
        ent = self.snapshot.entities.get(entity_id)
        return ent.label if ent else entity_id

    def for_subject(self, predicate: Predicate, subject: str) -> list[tuple[Assertion, list[dict[str, Any]]]]:
        return [(a, ev) for a, ev in self.by_pred[predicate] if a.subject == subject]

    def status_at(self, task_id: str) -> tuple[ClaimStatus, str | None, list[ProofStep], list[dict[str, Any]]]:
        """R5: StatusAt(x, s, t) if StatusAssertion(x, s, a, b) & a <= t < b & StatusUncontested(x, t)."""
        claims = self.for_subject('HAS_STATUS', task_id)
        if not claims:
            return 'Undetermined', None, [], []
        by_val: dict[str, list[tuple[Assertion, list[dict[str, Any]]]]] = defaultdict(list)
        for a, ev in claims:
            by_val[str(a.object_value).lower()].append((a, ev))
        if len(by_val) > 1:
            conflicts = [
                {'assertion_id': a.id, 'value': str(a.object_value), 'evidence': ev}
                for a, ev in claims
            ]
            step = ProofStep(
                rule_id='R5',
                conclusion=f'StatusConflict({task_id})',
                premise_ids=[a.id for a, _ in claims],
                evidence=[item for _, ev in claims for item in ev],
                note='Klaim status open dan done bertumpang tindih; R5 tidak menetapkan status.',
            )
            return 'Conflict', None, [step], conflicts
        val, group = next(iter(by_val.items()))
        step = ProofStep(
            rule_id='R5',
            conclusion=f'StatusAt({task_id}, {val})',
            premise_ids=[a.id for a, _ in group],
            evidence=[item for _, ev in group for item in ev],
        )
        return 'Supported', val, [step], []

    def due_at(self, task_id: str) -> tuple[ClaimStatus, datetime | None, list[ProofStep], list[dict[str, Any]]]:
        claims = self.for_subject('DUE_AT', task_id)
        if not claims:
            return 'Undetermined', None, [], []
        by_dt: dict[datetime, list[tuple[Assertion, list[dict[str, Any]]]]] = defaultdict(list)
        for a, ev in claims:
            if isinstance(a.object_value, datetime):
                val = a.object_value
            else:
                try:
                    val = datetime.fromisoformat(str(a.object_value))
                except ValueError:
                    continue
            by_dt[_norm_dt(val)].append((a, ev))
        if not by_dt:
            return 'Undetermined', None, [], []
        if len(by_dt) > 1:
            conflicts = [{'assertion_id': a.id, 'value': str(a.object_value), 'evidence': ev} for a, ev in claims]
            step = ProofStep(
                rule_id='CONSTRAINT',
                conclusion=f'DeadlineConflict({task_id})',
                premise_ids=[a.id for a, _ in claims],
                evidence=[item for _, ev in claims for item in ev],
                note='Terdapat lebih dari satu deadline aktif pada waktu query.',
            )
            return 'Conflict', None, [step], conflicts
        dt_val, group = next(iter(by_dt.items()))
        step = ProofStep(
            rule_id=None,
            conclusion=f'DueAt({task_id}, {dt_val.isoformat()})',
            premise_ids=[a.id for a, _ in group],
            evidence=[item for _, ev in group for item in ev],
        )
        return 'Supported', dt_val, [step], []

    def owner_check(self, task_id: str) -> tuple[ClaimStatus, str | None, list[ProofStep], list[dict[str, Any]]]:
        """R4: detect PrimaryOwner conflicts; return single eligible primary owner if uncontested."""
        assigned_by_person: dict[str, list[tuple[Assertion, list[dict[str, Any]]]]] = defaultdict(list)
        for a, ev in self.for_subject('ASSIGNED_TO', task_id):
            assigned_by_person[str(a.object_value)].append((a, ev))
        raw_owners = self.for_subject('PRIMARY_OWNER', task_id)
        eligible = [(a, ev) for a, ev in raw_owners if str(a.object_value) in assigned_by_person]
        if not eligible:
            return 'Undetermined', None, [], []
        by_person: dict[str, list[tuple[Assertion, list[dict[str, Any]]]]] = defaultdict(list)
        for a, ev in eligible:
            by_person[str(a.object_value)].append((a, ev))
        if len(by_person) > 1:
            conflicts = [{'assertion_id': a.id, 'person': str(a.object_value), 'evidence': ev} for a, ev in eligible]
            assigned_items = [pair for p in by_person for pair in assigned_by_person[p]]
            step = ProofStep(
                rule_id='R4',
                conclusion=f'OwnerConflict({task_id})',
                premise_ids=[a.id for a, _ in [*eligible, *assigned_items]],
                evidence=[item for _, ev in [*eligible, *assigned_items] for item in ev],
                note='Lebih dari satu penanggung jawab utama aktif terdeteksi.',
            )
            return 'Conflict', None, [step], conflicts
        person, group = next(iter(by_person.items()))
        p_assigned = assigned_by_person[person]
        assigned_step = ProofStep(
            rule_id=None,
            conclusion=f'AssignedTo({task_id}, {person})',
            premise_ids=[a.id for a, _ in p_assigned],
            evidence=[item for _, ev in p_assigned for item in ev],
        )
        owner_step = ProofStep(
            rule_id=None,
            conclusion=f'PrimaryOwner({task_id}, {person})',
            premise_ids=[a.id for a, _ in group],
            evidence=[item for _, ev in group for item in ev],
        )
        return 'Supported', person, [assigned_step, owner_step], []

    def check_overdue(self, task_id: str) -> tuple[ClaimStatus, list[ProofStep], list[dict[str, Any]], list[str]]:
        """R2: DueAt(x, d) & d < t & StatusAt(x, open, t) => Overdue(x, t)."""
        d_status, due_dt, d_steps, d_conf = self.due_at(task_id)
        s_status, s_val, s_steps, s_conf = self.status_at(task_id)
        steps = [*d_steps, *s_steps]
        conflicts = [*d_conf, *s_conf]
        missing: list[str] = []

        if d_status == 'Conflict' or s_status == 'Conflict':
            return 'Conflict', steps, conflicts, missing
        if s_status == 'Supported' and s_val == 'done':
            steps.append(
                ProofStep(
                    rule_id='R2',
                    conclusion=f'NotOverdue({task_id})',
                    premise_ids=[s.premise_ids[0] for s in s_steps if s.premise_ids],
                    note='Tugas terverifikasi done.',
                )
            )
            return 'Contradicted', steps, [], missing
        if d_status == 'Supported' and due_dt is not None and not (due_dt < _norm_dt(self.t)):
            steps.append(
                ProofStep(
                    rule_id='R2',
                    conclusion=f'NotOverdue({task_id})',
                    premise_ids=[s.premise_ids[0] for s in d_steps if s.premise_ids],
                    note=f'Deadline {due_dt.isoformat()} belum lewat terhadap {self.t.isoformat()}.',
                )
            )
            return 'Contradicted', steps, [], missing
        if d_status == 'Undetermined':
            missing.append(f'Deadline tugas {task_id} belum terverifikasi.')
        if s_status == 'Undetermined':
            missing.append(f'Status tugas {task_id} pada {self.t.isoformat()} belum terverifikasi.')
        elif s_status == 'Supported' and s_val != 'open':
            missing.append(f'Status tugas {task_id} harus terverifikasi open (ditemukan {s_val}).')
        if missing:
            return 'Undetermined', steps, [], missing

        steps.append(
            ProofStep(
                rule_id='R2',
                conclusion=f'Overdue({task_id})',
                premise_ids=[pid for st in steps for pid in st.premise_ids],
                note=f'Deadline {due_dt.isoformat()} < {self.t.isoformat()} dan status open.',
            )
        )
        return 'Supported', steps, [], []


def evaluate_cq(
    snapshot: GraphSnapshot,
    cq: CQId,
    *,
    valid_at: datetime,
    evidence_cutoff: datetime | None = None,
    target_id: str | None = None,
    secondary_id: str | None = None,
) -> ReasonResult:
    """Evaluate Competency Questions CQ1-CQ8 deterministically on ``snapshot``."""
    cutoff = evidence_cutoff or valid_at
    st = _CompiledState(snapshot, valid_at, cutoff)

    def make(
        status: ClaimStatus,
        summary: str,
        *,
        trace: list[ProofStep] | None = None,
        items: list[dict[str, Any]] | None = None,
        conflicts: list[dict[str, Any]] | None = None,
        missing: list[str] | None = None,
    ) -> ReasonResult:
        full_trace = list(trace or [])
        seen_rev: set[str] = set()
        for step in list(full_trace):
            for pid in step.premise_ids:
                for rev_step in st.revision_by_assertion.get(pid, ()):
                    if rev_step.conclusion not in seen_rev:
                        seen_rev.add(rev_step.conclusion)
                        full_trace.append(rev_step)
        return ReasonResult(
            cq=cq,
            status=status,
            summary=summary,
            version=snapshot.version,
            policy_version=snapshot.policy_version,
            valid_at=valid_at,
            evidence_cutoff=cutoff,
            proof_trace=full_trace,
            items=items or [],
            conflicts=conflicts or [],
            missing_premises=missing or [],
            warnings=st.warnings,
        )

    if cq == 'CQ1':
        if not target_id:
            return make('Undetermined', 'Pilih proyek terlebih dahulu.', missing=['project_id'])
        matches = [(a, ev) for a, ev in st.by_pred['PART_OF'] if str(a.object_value) == target_id]
        if not matches:
            return make('Undetermined', f'Belum ada tugas tercatat pada {st.label(target_id)}.')
        items = [{'task_id': a.subject, 'task': st.label(a.subject), 'assertion_id': a.id, 'evidence': ev} for a, ev in matches]
        trace = [ProofStep(rule_id=None, conclusion=f'PartOf({a.subject}, {target_id})', premise_ids=[a.id], evidence=ev) for a, ev in matches]
        return make('Supported', f'{len(items)} tugas ditemukan di {st.label(target_id)}.', trace=trace, items=items)

    if cq == 'CQ2':
        if not target_id:
            return make('Undetermined', 'Pilih tugas terlebih dahulu.', missing=['task_id'])
        matches = st.for_subject('ASSIGNED_TO', target_id)
        if not matches:
            return make('Undetermined', f'Belum ada penugasan terverifikasi untuk {st.label(target_id)}.')
        items = [{'person_id': str(a.object_value), 'person': st.label(str(a.object_value)), 'assertion_id': a.id, 'evidence': ev} for a, ev in matches]
        trace = [ProofStep(rule_id=None, conclusion=f'AssignedTo({target_id}, {a.object_value})', premise_ids=[a.id], evidence=ev) for a, ev in matches]
        return make('Supported', f'{len(items)} orang ditugaskan pada {st.label(target_id)}.', trace=trace, items=items)

    if cq == 'CQ3':
        if not target_id:
            return make('Undetermined', 'Pilih proyek terlebih dahulu.', missing=['project_id'])
        part_of = {a.subject: (a, ev) for a, ev in st.by_pred['PART_OF'] if str(a.object_value) == target_id}
        items: list[dict[str, Any]] = []
        trace: list[ProofStep] = []
        for a, ev in st.by_pred['ASSIGNED_TO']:
            if secondary_id and str(a.object_value) != secondary_id:
                continue
            if a.subject in part_of:
                pa, pev = part_of[a.subject]
                person = str(a.object_value)
                items.append({'person_id': person, 'person': st.label(person), 'task_id': a.subject, 'task': st.label(a.subject)})
                trace.append(
                    ProofStep(
                        rule_id='R1',
                        conclusion=f'AssignedToProject({person}, {target_id})',
                        premise_ids=[a.id, pa.id],
                        evidence=[*ev, *pev],
                    )
                )
        if not items:
            return make('Undetermined', 'Hubungan penugasan dan proyek belum lengkap.', missing=['PART_OF / ASSIGNED_TO'])
        return make('Supported', f'{len(items)} penugasan proyek terverifikasi (R1).', trace=trace, items=items)

    if cq == 'CQ4':
        if target_id:
            status, trace, conflicts, missing = st.check_overdue(target_id)
            msg = {
                'Supported': f'{st.label(target_id)} berstatus overdue (R2).',
                'Contradicted': f'{st.label(target_id)} tidak overdue.',
                'Undetermined': f'Status overdue {st.label(target_id)} belum dapat diputuskan.',
                'Conflict': f'Terdapat konflik premis pada {st.label(target_id)}.',
            }[status]
            return make(status, msg, trace=trace, conflicts=conflicts, missing=missing)
        tasks = sorted({a.subject for pred in ('DUE_AT', 'HAS_STATUS') for a, _ in st.by_pred[pred]})
        overdue_items, all_trace, all_conf = [], [], []
        for tid in tasks:
            s, tr, cf, _ = st.check_overdue(tid)
            if s == 'Supported':
                overdue_items.append({'task_id': tid, 'task': st.label(tid)})
                all_trace.extend(tr)
            elif s == 'Conflict':
                all_conf.extend(cf)
        if all_conf and not overdue_items:
            return make('Conflict', 'Konflik terdeteksi pada data tugas.', trace=all_trace, conflicts=all_conf)
        return make('Supported' if overdue_items else 'Undetermined', f'{len(overdue_items)} tugas overdue ditemukan.', trace=all_trace, items=overdue_items, conflicts=all_conf)

    if cq == 'CQ5':
        if target_id:
            deps = st.for_subject('DEPENDS_ON', target_id)
            if secondary_id:
                deps = [(a, ev) for a, ev in deps if str(a.object_value) == secondary_id]
            cyclic = [(a, ev) for a, ev in deps if a.id in st.held_cycles]
            valid_deps = [(a, ev) for a, ev in deps if a.id not in st.held_cycles]
            if cyclic and not valid_deps:
                return make('Conflict', f'Siklus DEPENDS_ON terdeteksi pada {st.label(target_id)}.', conflicts=st.cycle_details)
            if not valid_deps:
                return make('Undetermined', f'Tidak ada relasi prasyarat aktif untuk {st.label(target_id)}.')

            xs, x_val, x_tr, x_cf = st.status_at(target_id)
            trace = [*x_tr]
            conflicts = [*x_cf]
            if xs == 'Conflict':
                return make('Conflict', f'Konflik status pada {st.label(target_id)}.', trace=trace, conflicts=conflicts)
            if xs == 'Supported' and x_val == 'done':
                return make('Contradicted', f'{st.label(target_id)} sudah selesai (done).', trace=trace)

            blocked_by, missing = [], []
            for dep_a, dep_ev in valid_deps:
                prereq = str(dep_a.object_value)
                ys, y_val, y_tr, y_cf = st.status_at(prereq)
                trace.extend(y_tr)
                if ys == 'Conflict':
                    conflicts.extend(y_cf)
                elif ys == 'Supported' and y_val == 'open' and xs == 'Supported' and x_val == 'open':
                    blocked_by.append({'prereq_id': prereq, 'prereq': st.label(prereq), 'assertion_id': dep_a.id})
                    trace.append(
                        ProofStep(
                            rule_id='R3',
                            conclusion=f'Blocked({target_id}, by={prereq})',
                            premise_ids=[dep_a.id, *[p for pstep in (*x_tr, *y_tr) for p in pstep.premise_ids]],
                            evidence=dep_ev,
                        )
                    )
                elif ys == 'Undetermined':
                    missing.append(f'Status prasyarat {prereq} belum terverifikasi.')
            if blocked_by:
                return make('Supported', f'{st.label(target_id)} terblokir oleh {len(blocked_by)} prasyarat (R3).', trace=trace, items=blocked_by, conflicts=st.cycle_details if cyclic else [])
            if conflicts:
                return make('Conflict', 'Konflik status prasyarat.', trace=trace, conflicts=conflicts)
            if missing or xs == 'Undetermined':
                if xs == 'Undetermined':
                    missing.append(f'Status tugas {target_id} belum terverifikasi.')
                return make('Undetermined', 'Status tugas atau prasyarat belum terverifikasi.', trace=trace, missing=missing)
            return make('Contradicted', f'{st.label(target_id)} tidak terblokir karena prasyarat sudah selesai.', trace=trace)

        blocked_items, all_trace = [], []
        for a, ev in st.by_pred['DEPENDS_ON']:
            if a.id in st.held_cycles:
                continue
            xs, xv, xtr, _ = st.status_at(a.subject)
            ys, yv, ytr, _ = st.status_at(str(a.object_value))
            if xs == 'Supported' and xv == 'open' and ys == 'Supported' and yv == 'open':
                blocked_items.append({'task_id': a.subject, 'task': st.label(a.subject), 'prereq_id': str(a.object_value), 'prereq': st.label(str(a.object_value))})
                all_trace.extend([*xtr, *ytr, ProofStep(rule_id='R3', conclusion=f'Blocked({a.subject})', premise_ids=[a.id], evidence=ev)])
        if st.cycle_details and not blocked_items:
            return make('Conflict', 'Siklus DEPENDS_ON terdeteksi.', conflicts=st.cycle_details)
        return make('Supported' if blocked_items else 'Undetermined', f'{len(blocked_items)} tugas blocked ditemukan.', trace=all_trace, items=blocked_items, conflicts=st.cycle_details)

    if cq == 'CQ6':
        if not target_id:
            return make('Undetermined', 'Pilih tugas terlebih dahulu.', missing=['task_id'])
        ov_status, ov_trace, ov_conf, ov_miss = st.check_overdue(target_id)
        if ov_status != 'Supported':
            return make(ov_status, 'Tugas tidak terbukti overdue untuk tindak lanjut.', trace=ov_trace, conflicts=ov_conf, missing=ov_miss)
        own_status, owner, own_trace, own_conf = st.owner_check(target_id)
        trace = [*ov_trace, *own_trace]
        if own_status == 'Conflict':
            return make('Conflict', f'Konflik penanggung jawab utama pada {st.label(target_id)} (R4).', trace=trace, conflicts=own_conf)
        if own_status == 'Undetermined' or not owner:
            return make('Undetermined', f'{st.label(target_id)} overdue, tetapi penanggung jawab utama belum terverifikasi.', trace=trace, missing=[f'PRIMARY_OWNER({target_id})'])
        trace.append(
            ProofStep(
                rule_id='R6',
                conclusion=f'FollowUpContact({target_id}, {owner})',
                premise_ids=[pid for s in trace for pid in s.premise_ids],
            )
        )
        return make('Supported', f'Hubungi {st.label(owner)} untuk menindaklanjuti {st.label(target_id)} (R6).', trace=trace, items=[{'person_id': owner, 'person': st.label(owner)}])

    if cq == 'CQ7':
        tasks = [target_id] if target_id else sorted({a.subject for a, _ in st.by_pred['PRIMARY_OWNER']})
        all_conf, all_trace = [], []
        for tid in tasks:
            status, _, tr, cf = st.owner_check(tid)
            if status == 'Conflict':
                all_conf.extend(cf)
                all_trace.extend(tr)
        if all_conf:
            return make('Conflict', 'Konflik penanggung jawab utama terdeteksi (R4).', trace=all_trace, conflicts=all_conf)
        return make('Contradicted', 'Tidak ditemukan konflik penanggung jawab utama pada snapshot ini.', trace=all_trace)

    # CQ8
    if not target_id:
        return make('Undetermined', 'Pilih tugas terlebih dahulu.', missing=['task_id'])
    s_status, s_val, s_trace, s_conf = st.status_at(target_id)
    if s_status == 'Conflict':
        return make('Conflict', f'Konflik status open dan done pada {st.label(target_id)}.', trace=s_trace, conflicts=s_conf)
    if s_status == 'Undetermined':
        return make('Undetermined', f'Status {st.label(target_id)} belum terverifikasi pada {valid_at.isoformat()}.', missing=[f'HAS_STATUS({target_id})'])
    return make('Supported', f'Status {st.label(target_id)} adalah {s_val} (R5).', trace=s_trace, items=[{'status': s_val}])
