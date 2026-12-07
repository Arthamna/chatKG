"""Seed a ready-to-explore coordination assertion set matching sample_wa_santai_ios_id.txt."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .models import Assertion, EntityRecord, EvidenceGroup, EvidenceItem, Revision
from .store import KbsStoreState, load_kbs, save_kbs

WIB = ZoneInfo('Asia/Jakarta')


def _dt(day: int, h: int, m: int = 0) -> datetime:
    return datetime(2026, 11, day, h, m, tzinfo=WIB).astimezone(timezone.utc)


def seed_coordination_demo(data_dir: Path, kg_id: str) -> KbsStoreState:
    state = load_kbs(data_dir, kg_id)
    entities = {
        'p_raka': EntityRecord(id='p_raka', label='Raka', kind='Person'),
        'p_dinda': EntityRecord(id='p_dinda', label='Dinda', kind='Person'),
        'p_bagas': EntityRecord(id='p_bagas', label='Bagas', kind='Person'),
        'p_fajar': EntityRecord(id='p_fajar', label='Fajar', kind='Person'),
        'g_jadwal': EntityRecord(id='g_jadwal', label='Proyek Aplikasi Jadwal', kind='Project'),
        't_db': EntityRecord(id='t_db', label='Desain Database', kind='Task'),
        't_api': EntityRecord(id='t_api', label='Backend API', kind='Task'),
        't_fe': EntityRecord(id='t_fe', label='Halaman Frontend', kind='Task'),
    }

    def ev(msg_id: str, quote: str, day: int, h: int, m: int = 0) -> list[EvidenceGroup]:
        return [EvidenceGroup(items=[EvidenceItem(message_id=msg_id, quote=quote, recorded_at=_dt(day, h, m))])]

    def a(aid: str, pred: str, subj: str, obj, day: int, h: int, m: int, msg_id: str, quote: str, end=None) -> Assertion:
        return Assertion(
            id=aid,
            predicate=pred,  # type: ignore[arg-type]
            subject=subj,
            object_value=obj,
            valid_from=_dt(day, h, m),
            valid_to=end,
            evidence_groups=ev(msg_id, quote, day, h, m),
            review_status='approved',
            reviewer='demo-seed',
            reviewed_at=_dt(day, h, m),
        )

    assertions = [
        a('F1', 'PART_OF', 't_db', 'g_jadwal', 8, 19, 5, 'm8', 'desain database masuk ke Proyek Aplikasi Jadwal ya'),
        a('F2', 'PART_OF', 't_api', 'g_jadwal', 8, 19, 6, 'm11', 'tugas backend API juga bagian dari Proyek Aplikasi Jadwal'),
        a('F3', 'PART_OF', 't_fe', 'g_jadwal', 8, 19, 9, 'm15', 'tugas halaman frontend, bagian dari Proyek Aplikasi Jadwal'),
        a('F4', 'ASSIGNED_TO', 't_db', 'p_dinda', 8, 19, 5, 'm8', 'Aku yang kerjain bagian desain database deh'),
        a('F5', 'PRIMARY_OWNER', 't_db', 'p_dinda', 8, 19, 5, 'm8', 'sekalian jadi penanggung jawab utama tugas desain database'),
        a('F6', 'ASSIGNED_TO', 't_db', 'p_raka', 8, 19, 6, 'm10', 'aku ikut bantu kerjain desain database juga ya'),
        a('F7', 'ASSIGNED_TO', 't_api', 'p_bagas', 8, 19, 6, 'm11', 'aku ambil backend API ya'),
        a('F8', 'PRIMARY_OWNER', 't_api', 'p_bagas', 8, 19, 6, 'm11', 'dan aku jadi PJ utamanya'),
        a('F9', 'ASSIGNED_TO', 't_fe', 'p_fajar', 8, 19, 9, 'm15', 'aku pegang tugas halaman frontend ya'),
        a('F10', 'PRIMARY_OWNER', 't_fe', 'p_fajar', 8, 19, 9, 'm15', 'aku pegang tugas halaman frontend ya'),
        a('F11', 'DEPENDS_ON', 't_api', 't_db', 8, 19, 8, 'm14', 'backend API tergantung desain database'),
        a('F12', 'DEPENDS_ON', 't_fe', 't_api', 8, 19, 10, 'm17', 'halaman frontend baru bisa lanjut integrasi setelah backend API selesai'),
        a('F13', 'DUE_AT', 't_db', _dt(10, 14, 0), 8, 19, 12, 'm19', 'fix ya deadline desain database tanggal 10 November jam 14.00 WIB'),
        a('F14', 'DUE_AT', 't_api', _dt(11, 16, 0), 8, 19, 13, 'm22', 'lock jam 16.00 tanggal 11 Nov'),
        a('F15', 'HAS_STATUS', 't_db', 'open', 10, 13, 30, 'm29', 'desain database masih open ya'),
        a('F16', 'HAS_STATUS', 't_db', 'done', 10, 14, 20, 'm33', 'koreksi: file final desain database udah beres dari jam 14.20'),
        a('F17', 'HAS_STATUS', 't_api', 'open', 11, 13, 0, 'm35', 'info tugas backend API masih open ya'),
        a('F18', 'HAS_STATUS', 't_fe', 'open', 11, 15, 6, 'm38', 'halaman frontend masih open juga ya'),
        a('F19', 'DUE_AT', 't_api', _dt(11, 20, 0), 11, 15, 5, 'm37', 'sepakat deadline backend API diundur jadi 11 November jam 20.00 WIB'),
    ]
    # Note: F16 recorded at 15:10 retroactive to 14:20
    assertions[15] = assertions[15].model_copy(
        update={'evidence_groups': ev('m33', 'koreksi: file final desain database udah beres dari jam 14.20', 10, 15, 10)}
    )
    revisions = [
        Revision(
            id='REV1',
            target_id='F15',
            effective_at=_dt(10, 14, 20),
            replacement_id='F16',
            evidence_groups=ev('m33', 'koreksi: file final desain database udah beres dari jam 14.20', 10, 15, 10),
            review_status='approved',
            reviewer='demo-seed',
            reviewed_at=_dt(10, 15, 10),
            reason='Koreksi status selesai pada 14:20 WIB',
        ),
        Revision(
            id='REV2',
            target_id='F14',
            effective_at=_dt(11, 15, 5),
            replacement_id='F19',
            evidence_groups=ev('m37', 'sepakat deadline backend API diundur jadi 11 November jam 20.00 WIB', 11, 15, 5),
            review_status='approved',
            reviewer='demo-seed',
            reviewed_at=_dt(11, 15, 5),
            reason='Perpanjangan deadline Backend API ke 20:00 WIB',
        ),
    ]
    state.draft.entities.update(entities)
    state.draft.assertions = assertions
    state.draft.revisions = revisions
    return save_kbs(data_dir, kg_id, state)
