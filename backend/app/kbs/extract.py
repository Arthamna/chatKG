"""Single-request LLM candidate extractor producing typed Proposal assertions & revisions."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from graphiti_core.prompts.models import Message
from pydantic import BaseModel, Field

from app.ingest.whatsapp import ParseResult

from .models import (
    Assertion,
    EntityRecord,
    EvidenceGroup,
    EvidenceItem,
    Predicate,
    Revision,
)
from .store import KbsStoreState, load_kbs, save_kbs

EXTRACTION_PROMPT = """Anda mengekstrak kandidat fakta koordinasi tugas dari log percakapan WhatsApp dalam SATU langkah.
Gunakan HANYA 3 tipe entitas dan 6 predikat baku berikut:
Entitas (kind): Person | Project | Task
Predikat:
- PART_OF(subject=Task_id, object_value=Project_id)
- ASSIGNED_TO(subject=Task_id, object_value=Person_id)
- PRIMARY_OWNER(subject=Task_id, object_value=Person_id) -> hanya jika jelas ditunjuk/mengaku sebagai PJ utama
- DEPENDS_ON(subject=Task_id, object_value=Prereq_Task_id) -> subject baru berjalan setelah object_value selesai
- DUE_AT(subject=Task_id, object_value=ISO8601_timestamp)
- HAS_STATUS(subject=Task_id, object_value="open" | "done")

Aturan penting:
1. Gunakan ID singkat konsisten: p_<nama> untuk Person, g_<nama> untuk Project, t_<nama> untuk Task; F1, F2, ... untuk assertion; REV1, REV2, ... untuk revision.
2. Setiap assertion dan revision WAJIB menyertakan message_id (mis. "m8"), quote singkat dari pesan, valid_from (ISO 8601), dan recorded_at (timestamp pesan).
3. JANGAN menyelesaikan konflik secara diam-diam: jika dua orang mengklaim PRIMARY_OWNER atau ada klaim bertentangan tanpa koreksi eksplisit, keluarkan KEDUA assertion agar rule engine mendeteksi konfliknya.
4. Jika ada koreksi/perubahan eksplisit (mis. deadline diundur atau status dikoreksi selesai sejak jam tertentu), keluarkan assertion baru DAN satu entri revision dengan target_id ke assertion lama, effective_at waktu berlakunya koreksi, dan replacement_id ke assertion baru.
5. Abaikan basa-basi/noise (seperti "p", stiker, ajakan mabar).
Kembalikan SATU objek JSON sesuai skema: {"entities": [...], "assertions": [...], "revisions": [...]}."""


class ExtractedAssertion(BaseModel):
    id: str
    predicate: Predicate
    subject: str
    object_value: str | datetime
    valid_from: datetime
    valid_to: datetime | None = None
    message_id: str
    quote: str
    recorded_at: datetime | None = None


class ExtractedRevision(BaseModel):
    id: str
    target_id: str
    effective_at: datetime
    replacement_id: str | None = None
    message_id: str
    quote: str
    recorded_at: datetime | None = None
    reason: str | None = None


class KbsExtractionOutput(BaseModel):
    entities: list[EntityRecord] = Field(default_factory=list)
    assertions: list[ExtractedAssertion] = Field(default_factory=list)
    revisions: list[ExtractedRevision] = Field(default_factory=list)


def format_chat_for_extraction(parsed: ParseResult) -> str:
    lines = []
    for m in parsed.messages:
        if m.kind != 'text':
            continue
        lines.append(f'[m{m.line_no} | {m.ts_local.isoformat()}] {m.sender}: {m.text}')
    return '\n'.join(lines)


async def extract_kbs_candidates(
    llm,
    parsed: ParseResult,
    *,
    model: str | None = None,
    auto_approve: bool = False,
) -> KbsExtractionOutput:
    transcript = format_chat_for_extraction(parsed)
    if not transcript.strip():
        raise ValueError('Tidak ada pesan teks yang dapat diekstrak.')
    messages = [
        Message(role='system', content=EXTRACTION_PROMPT),
        Message(role='user', content=f'Peserta: {", ".join(parsed.participants)}\n\nPercakapan:\n{transcript}'),
    ]
    raw = await llm.generate_response(messages, response_model=KbsExtractionOutput, model=model)
    return KbsExtractionOutput.model_validate(raw)


def apply_extraction_to_store(
    data_dir: Path,
    kg_id: str,
    extracted: KbsExtractionOutput,
    *,
    auto_approve: bool = False,
    reviewer: str = 'llm-1shot',
) -> KbsStoreState:
    state = load_kbs(data_dir, kg_id)
    review_status: Literal['pending', 'approved'] = 'approved' if auto_approve else 'pending'

    for ent in extracted.entities:
        state.draft.entities[ent.id] = ent

    new_assertions: list[Assertion] = []
    for a in extracted.assertions:
        rec_at = a.recorded_at or a.valid_from
        new_assertions.append(
            Assertion(
                id=a.id,
                predicate=a.predicate,
                subject=a.subject,
                object_value=a.object_value,
                valid_from=a.valid_from,
                valid_to=a.valid_to,
                evidence_groups=[
                    EvidenceGroup(
                        items=[
                            EvidenceItem(
                                message_id=a.message_id,
                                quote=a.quote,
                                recorded_at=rec_at,
                                source_type='whatsapp',
                            )
                        ]
                    )
                ],
                review_status=review_status,
                reviewer=reviewer if auto_approve else None,
                reviewed_at=rec_at if auto_approve else None,
            )
        )

    new_revisions: list[Revision] = []
    for r in extracted.revisions:
        rec_at = r.recorded_at or r.effective_at
        new_revisions.append(
            Revision(
                id=r.id,
                target_id=r.target_id,
                effective_at=r.effective_at,
                replacement_id=r.replacement_id,
                evidence_groups=[
                    EvidenceGroup(
                        items=[
                            EvidenceItem(
                                message_id=r.message_id,
                                quote=r.quote,
                                recorded_at=rec_at,
                                source_type='whatsapp',
                            )
                        ]
                    )
                ],
                review_status=review_status,
                reviewer=reviewer if auto_approve else None,
                reviewed_at=rec_at if auto_approve else None,
                reason=r.reason,
            )
        )

    state.draft.assertions = new_assertions
    state.draft.revisions = new_revisions
    return save_kbs(data_dir, kg_id, state)
