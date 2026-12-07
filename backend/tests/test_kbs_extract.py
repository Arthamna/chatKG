"""Tests for 1-request KBS candidate extraction and store persistence."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.ingest.whatsapp import parse_whatsapp
from app.kbs.extract import apply_extraction_to_store, extract_kbs_candidates, format_chat_for_extraction
from app.kbs.rules import evaluate_cq


async def test_single_request_extraction_calls_llm_once_and_runs_rules(tmp_path):
    chat = (
        '[12/11/26, 09.05.00] Nara: Proyek Demo punya tugas Kerangka Demo.\n'
        '[12/11/26, 09.08.00] Nara: Aku PJ utama Kerangka Demo.\n'
        '[12/11/26, 09.18.00] Nara: Deadline hari ini jam 14.00.\n'
        '[12/11/26, 13.30.00] Nara: Masih open ya.\n'
    )
    parsed = parse_whatsapp(chat, owner_name='Nara', date_order='DMY')
    transcript = format_chat_for_extraction(parsed)
    assert '[m1 |' in transcript and 'Nara:' in transcript

    payload = {
        'entities': [
            {'id': 'p_nara', 'label': 'Nara', 'kind': 'Person'},
            {'id': 'g_demo', 'label': 'Proyek Demo', 'kind': 'Project'},
            {'id': 't_demo', 'label': 'Kerangka Demo', 'kind': 'Task'},
        ],
        'assertions': [
            {
                'id': 'F1',
                'predicate': 'PART_OF',
                'subject': 't_demo',
                'object_value': 'g_demo',
                'valid_from': '2026-11-12T09:05:00+07:00',
                'message_id': 'm1',
                'quote': 'Proyek Demo punya tugas Kerangka Demo.',
            },
            {
                'id': 'F2',
                'predicate': 'ASSIGNED_TO',
                'subject': 't_demo',
                'object_value': 'p_nara',
                'valid_from': '2026-11-12T09:08:00+07:00',
                'message_id': 'm2',
                'quote': 'Aku PJ utama Kerangka Demo.',
            },
            {
                'id': 'F3',
                'predicate': 'PRIMARY_OWNER',
                'subject': 't_demo',
                'object_value': 'p_nara',
                'valid_from': '2026-11-12T09:08:00+07:00',
                'message_id': 'm2',
                'quote': 'Aku PJ utama Kerangka Demo.',
            },
            {
                'id': 'F4',
                'predicate': 'DUE_AT',
                'subject': 't_demo',
                'object_value': '2026-11-12T14:00:00+07:00',
                'valid_from': '2026-11-12T09:18:00+07:00',
                'message_id': 'm3',
                'quote': 'Deadline hari ini jam 14.00.',
            },
            {
                'id': 'F5',
                'predicate': 'HAS_STATUS',
                'subject': 't_demo',
                'object_value': 'open',
                'valid_from': '2026-11-12T13:30:00+07:00',
                'message_id': 'm4',
                'quote': 'Masih open ya.',
            },
        ],
        'revisions': [],
    }
    llm = SimpleNamespace(generate_response=AsyncMock(return_value=payload))
    extracted = await extract_kbs_candidates(llm, parsed, model='openai/gpt-oss-120b')
    assert llm.generate_response.await_count == 1

    state = apply_extraction_to_store(tmp_path, 'kg1', extracted, auto_approve=True)
    res = evaluate_cq(
        state.draft,
        'CQ6',
        valid_at=datetime(2026, 11, 12, 8, 0, tzinfo=UTC),  # 15:00 WIB
        target_id='t_demo',
    )
    assert res.status == 'Supported'
    assert res.items[0]['person_id'] == 'p_nara'
