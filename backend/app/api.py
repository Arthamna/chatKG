"""REST API for the web UI (design/backend-pipeline.md §9).

Run: ``uv run uvicorn app.api:app --port 8000`` (the web dev server proxies /api).
One process hosts the API and the ingest worker (see app/jobs.py).
"""

from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.ingest.prepare import parse_aliases, prepare_source
from app.jobs import JobRunner, save_source, source_record
from app.kbs import Assertion, EntityRecord, EvidenceGroup, EvidenceItem, evaluate_cq
from app.kbs import store as kbs_store
from app.kbs.extract import apply_extraction_to_store, extract_kbs_candidates
from app.kbs.models import CQId, EntityKind, Predicate, ReviewStatus
from app.kbs.neo4j_bridge import resolve_snapshot, snapshot_from_neo4j
from app.kbs.seed import seed_coordination_demo
from app.kg import draft as D
from app.kg import versions as V
from app.kg.ontology import DEFAULT_GLOSSARY, EDGE_TYPE_MAP, EDGE_TYPES, ENTITY_TYPES, INSTRUCTIONS_TEMPLATE
from app.kg.schema import Ontology
from app.kg.schema_store import SchemaConflict, approved_snapshot, edit_proposal, proposal

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- wiring


def _build(settings: Settings):
    from app.ai.cli_llm import CliError
    from app.kg.graph import build_graphiti

    has_llm = settings.llm_configured
    try:
        graphiti, groq_client = build_graphiti(settings, with_llm=has_llm)
    except CliError as e:
        # A missing agent CLI should not keep the rest of the app from starting.
        logger.warning('LLM %s tidak tersedia, backend berjalan tanpa LLM: %s', settings.llm_provider, e)
        graphiti, groq_client = build_graphiti(settings, with_llm=False)
    budget = groq_client.budget if groq_client else None
    return graphiti, groq_client, budget


def create_app(build=_build, settings: Settings | None = None, ingest_fn=None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        graphiti, groq_client, budget = build(settings)
        await graphiti.build_indices_and_constraints()
        await V.ensure_schema(graphiti.driver)
        kwargs = {'ingest_fn': ingest_fn} if ingest_fn else {}
        runner = JobRunner(graphiti, settings, budget=budget, llm=groq_client, **kwargs)
        await runner.start()
        app.state.graphiti, app.state.groq, app.state.runner = graphiti, groq_client, runner
        app.state.llm = groq_client
        try:
            yield
        finally:
            await runner.stop()
            await graphiti.close()

    app = FastAPI(title='chatKG API', lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=['http://localhost:5173', 'http://localhost:4173'],
        allow_methods=['*'],
        allow_headers=['*'],
    )
    app.state.settings = settings
    _routes(app)
    return app


def _g(request: Request):
    return request.app.state.graphiti


def _d(request: Request):
    return request.app.state.graphiti.driver


async def _kg(request: Request, kg_id: str) -> V.KnowledgeGraph:
    kg = await V.get_kg(_d(request), kg_id)
    if kg is None:
        raise HTTPException(404, f'KG {kg_id!r} tidak ditemukan')
    return kg


def _slug(name: str) -> str:
    s = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')
    return re.sub(r'-+', '-', s) or 'kg'


class NewKG(BaseModel):
    name: str
    id: str | None = None
    description: str = ''


class CommitIn(BaseModel):
    message: str = Field(min_length=1)
    kind: str = 'edit'


class RestoreIn(BaseModel):
    message: str = ''


class EntityPatch(BaseModel):
    name: str | None = None
    summary: str | None = None
    attributes: dict[str, Any] | None = None


class MergeIn(BaseModel):
    target_uuid: str
    name: str | None = None
    summary_mode: str = 'concat'


class EdgePatch(BaseModel):
    fact: str | None = None
    name: str | None = None
    invalidate: bool = False


class EdgeCreate(BaseModel):
    source_uuid: str
    target_uuid: str
    name: str = Field(min_length=1, max_length=64)
    fact: str = Field(min_length=1, max_length=2000)


class AskIn(BaseModel):
    question: str = Field(min_length=1)
    version: str = 'latest'
    top_k: int = Field(10, ge=1, le=50)
    point_in_time: datetime | None = None
    include_invalid: bool = False
    model: str | None = None


class JobIn(BaseModel):
    source_id: str
    schema_revision: str


class SchemaEdit(BaseModel):
    revision: str
    ontology: Ontology
    extraction_instructions: str = Field('', max_length=4000)


class SchemaJobIn(BaseModel):
    force: bool = False
    model: str | None = None
    mode: str = 'llm'


class KbsEntityIn(BaseModel):
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    kind: EntityKind


class KbsAssertionIn(BaseModel):
    id: str | None = None
    predicate: Predicate
    subject: str = Field(min_length=1)
    object_value: str | datetime
    valid_from: datetime
    valid_to: datetime | None = None
    quote: str = Field(min_length=1)
    recorded_at: datetime | None = None
    message_id: str | None = None
    source_type: str = 'manual'
    author: str | None = None
    review_status: ReviewStatus = 'pending'
    reviewer: str | None = None
    reason: str | None = None


class KbsReviewIn(BaseModel):
    review_status: ReviewStatus
    reviewer: str = Field(min_length=1)
    reason: str | None = None


class KbsReasonIn(BaseModel):
    cq: CQId
    version: str | None = None
    valid_at: datetime
    evidence_cutoff: datetime | None = None
    target_id: str | None = None
    secondary_id: str | None = None


def _kg_json(kg: V.KnowledgeGraph) -> dict[str, Any]:
    return asdict(kg)


def _preview(sid: str, prepared, filename: str) -> dict[str, Any]:
    p = prepared.parsed
    eps = prepared.episodes
    return {
        'source_id': sid,
        'filename': filename,
        'date_order': p.date_order,
        'tz': p.tz,
        'counts': p.counts,
        'participants': p.participants,
        'partner': prepared.partner,
        'date_from': eps[0].start_local.isoformat() if eps else None,
        'date_to': eps[-1].end_local.isoformat() if eps else None,
        'episodes': [
            {
                'name': e.name,
                'start': e.start_local.isoformat(),
                'end': e.end_local.isoformat(),
                'messages': e.message_count,
                'lines': e.line_count,
                'body': e.body,
            }
            for e in eps
        ],
    }


async def _duplicate_extractions(driver, content_hash: str) -> list[dict[str, Any]]:
    """Find drafts/versions that already contain episodes from this exact chat export."""
    prefix = f'wa:{content_hash}:'
    draft_rows = await V._q(
        driver,
        'MATCH (k:KnowledgeGraph) '
        "MATCH (e:Episodic {group_id: 'kg_' + k.id + '__draft'}) "
        'WHERE e.name STARTS WITH $prefix '
        'RETURN k.id AS kg_id, k.name AS kg_name, "draft" AS version, count(e) AS episodes',
        prefix=prefix,
    )
    version_rows = await V._q(
        driver,
        'MATCH (k:KnowledgeGraph)-[:HAS_VERSION]->(v:Version) '
        'MATCH (e:Episodic {group_id: v.group_id}) WHERE e.name STARTS WITH $prefix '
        'RETURN k.id AS kg_id, k.name AS kg_name, "v" + toString(v.n) AS version, '
        'v.n AS version_number, count(e) AS episodes ORDER BY v.n DESC',
        prefix=prefix,
    )
    found: dict[str, dict[str, Any]] = {}
    for row in draft_rows:
        found[row['kg_id']] = dict(row)
    for row in version_rows:
        found.setdefault(row['kg_id'], dict(row))
    return sorted(found.values(), key=lambda row: (row['kg_name'].lower(), row['kg_id']))


def _routes(app: FastAPI) -> None:
    @app.exception_handler(SchemaConflict)
    async def _schema_error(request: Request, exc: SchemaConflict):
        from fastapi.responses import JSONResponse

        return JSONResponse({'detail': str(exc)}, status_code=409)

    async def source_for(request, kg_id, source_id):
        await _kg(request, kg_id)
        src = await source_record(_d(request), source_id)
        if src is None or src['kg_id'] != kg_id:
            raise HTTPException(404, 'Source tidak ditemukan di KG ini')
        return src

    async def require_idle(request, kg_id):
        runner = request.app.state.runner
        jobs = await runner.list(kg_id)
        if any(
            j['status'] in ('queued', 'running', 'retrying', 'waiting_quota') and j.get('kind', 'ingest') == 'ingest'
            for j in jobs
        ):
            raise HTTPException(409, 'Tunggu atau batalkan ekstraksi sebelum mengubah versi/draft')

    @app.exception_handler(D.DraftError)
    async def _draft_error(request: Request, exc: D.DraftError):
        from fastapi.responses import JSONResponse

        return JSONResponse({'detail': str(exc)}, status_code=409)

    @app.get('/api/health')
    async def health(request: Request):
        s: Settings = request.app.state.settings
        try:
            await _d(request).execute_query('RETURN 1')
            neo4j = True
        except Exception:  # noqa: BLE001
            neo4j = False
        return {
            'llm': bool(request.app.state.llm),
            'llm_provider': s.llm_provider,
            'llm_model': s.llm_model,
            'llm_models': s.llm_models,
            'default_tz': s.default_tz,
            'neo4j': neo4j,
            'neo4j_uri': s.neo4j_uri,
            'groq': s.llm_provider == 'groq' and bool(request.app.state.llm),
            'groq_model': s.groq_model,
            'groq_small_model': s.groq_small_model,
            'entity_extractor': s.entity_extractor if s.llm_provider == 'groq' else 'llm',
            'embedding_model': s.embedding_model_name,
            'reranker_model': s.reranker_model_name if s.reranker != 'none' else None,
        }

    @app.get('/api/quota')
    async def quota(request: Request):
        groq = request.app.state.llm
        if not groq:
            return {'limits': None, 'models': {}}
        s: Settings = request.app.state.settings
        b = groq.budget
        models = [groq.quota_key] if s.llm_provider != 'groq' else (s.groq_model, s.groq_small_model)
        return {'provider': s.llm_provider, 'limits': asdict(b.limits), 'models': {m: b.usage(m) for m in models}}

    @app.get('/api/schema')
    async def schema():
        def fields(model):
            return {k: (f.description or '') for k, f in model.model_fields.items()}

        return {
            'entity_types': [
                {'name': k, 'description': (m.__doc__ or '').strip(), 'attributes': fields(m)}
                for k, m in ENTITY_TYPES.items()
            ],
            'edge_types': [{'name': k, 'description': (m.__doc__ or '').strip()} for k, m in EDGE_TYPES.items()],
            'edge_type_map': [{'source': a, 'target': b, 'relations': rels} for (a, b), rels in EDGE_TYPE_MAP.items()],
            'glossary': DEFAULT_GLOSSARY,
            'instructions_template': INSTRUCTIONS_TEMPLATE,
        }

    # ---- KGs ----
    @app.get('/api/kgs')
    async def list_kgs(request: Request):
        return [_kg_json(k) for k in await V.list_kgs(_d(request))]

    @app.post('/api/kgs', status_code=201)
    async def create_kg(request: Request, body: NewKG):
        kg_id = body.id or _slug(body.name)
        try:
            kg = await V.create_kg(_d(request), kg_id, body.name, body.description)
        except ValueError as e:
            raise HTTPException(409 if 'exists' in str(e) else 422, str(e)) from e
        return _kg_json(kg)

    @app.get('/api/kgs/{kg_id}')
    async def get_kg(request: Request, kg_id: str):
        return _kg_json(await _kg(request, kg_id))

    @app.delete('/api/kgs/{kg_id}')
    async def delete_kg(request: Request, kg_id: str):
        await _kg(request, kg_id)
        runner = request.app.state.runner
        jobs = await runner.list(kg_id)
        if any(j['status'] in ('queued', 'running', 'retrying', 'waiting_quota') for j in jobs):
            raise HTTPException(409, 'Batalkan atau tunggu semua proses AI sebelum menghapus knowledge graph')
        source_rows = await V._q(_d(request), 'MATCH (s:Source {kg_id: $id}) RETURN DISTINCT s.path AS path', id=kg_id)
        result = await V.delete_kg(_d(request), kg_id)
        uploads = (request.app.state.settings.data_dir / 'uploads').resolve()
        removed_files = 0
        for row in source_rows:
            if not row.get('path'):
                continue
            path = Path(row['path']).resolve()
            remaining = await V._q(_d(request), 'MATCH (s:Source {path: $path}) RETURN count(s) AS n', path=str(path))
            if path.parent == uploads and not remaining[0]['n'] and path.exists():
                path.unlink()
                removed_files += 1
        return {**result, 'files': removed_files}

    # ---- sources (A3) ----
    @app.post('/api/kgs/{kg_id}/sources', status_code=201)
    async def upload_source(
        request: Request,
        kg_id: str,
        file: Annotated[UploadFile, File()],
        owner: Annotated[str, Form()],
        aliases: Annotated[str, Form()] = '',
        tz: Annotated[str, Form()] = '',
        date_order: Annotated[str, Form()] = '',
    ):
        await _kg(request, kg_id)
        s: Settings = request.app.state.settings
        raw = await file.read()
        try:
            text = raw.decode('utf-8-sig')
            prepared = prepare_source(
                text,
                filename=file.filename or 'chat.txt',
                owner=owner.strip(),
                aliases=parse_aliases(aliases),
                tz=tz or s.default_tz,
                date_order=(date_order or None),  # type: ignore[arg-type]
                gap_hours=s.episode_gap_hours,
                max_messages=s.episode_max_messages,
            )
        except (UnicodeDecodeError, ValueError) as e:
            raise HTTPException(422, str(e)) from e
        sid = f'{kg_id}-{prepared.source_id}'
        duplicates = await _duplicate_extractions(_d(request), prepared.source_id)
        if duplicates:
            return {**_preview(sid, prepared, file.filename or 'chat.txt'), 'duplicate_extractions': duplicates}
        upload_dir = s.data_dir / 'uploads'
        upload_dir.mkdir(parents=True, exist_ok=True)
        path = upload_dir / f'{prepared.source_id}.txt'
        path.write_text(text, encoding='utf-8')
        await save_source(
            _d(request),
            kg_id=kg_id,
            source_id=sid,
            filename=file.filename or 'chat.txt',
            path=str(path),
            owner=owner.strip(),
            aliases=parse_aliases(aliases),
            tz=prepared.parsed.tz,
            date_order=date_order or None,
            counts=prepared.parsed.counts,
        )
        return {**_preview(sid, prepared, file.filename or 'chat.txt'), 'duplicate_extractions': []}

    @app.post('/api/kgs/{kg_id}/sources/{source_id}/schema-jobs', status_code=202)
    async def schema_job(request: Request, kg_id: str, source_id: str, body: SchemaJobIn | None = None):
        src = await source_for(request, kg_id, source_id)
        mode = body.mode if body else 'llm'
        if mode == 'deterministic' or (body and body.model == 'deterministic'):
            from app.ai.discovery import deterministic_coordination_schema
            from app.jobs import _now, save_proposal
            from app.kg.schema import active_schema

            baseline = await active_schema(_d(request), kg_id)
            ontology, sampled = deterministic_coordination_schema(baseline, 1)
            job_id = f'det-{prepared_id}' if (prepared_id := src.get('id', source_id)[-8:]) else 'det-schema'
            await V._q(
                _d(request),
                'MATCH (s:Source {id: $sid, kg_id: $kg}) SET s.schema_job_id = $job',
                sid=source_id,
                kg=kg_id,
                job=job_id,
            )
            await save_proposal(
                _d(request),
                src,
                ontology,
                baseline,
                job_id=job_id,
                sampled=sampled,
                model='deterministic',
            )
            now = _now()
            return {
                'id': job_id,
                'kg_id': kg_id,
                'source_id': source_id,
                'kind': 'schema',
                'model': 'deterministic',
                'status': 'done',
                'total': 1,
                'done': 1,
                'sampled_episodes': sampled,
                'created_at': now,
                'updated_at': now,
                'finished_at': now,
                'log': ['Pemetaan skema deterministik selesai (0 request LLM)'],
            }
        if not request.app.state.llm:
            raise HTTPException(503, 'LLM belum dikonfigurasi (API key atau login CLI); periksa konfigurasi provider')
        s: Settings = request.app.state.settings
        model = body.model if body and body.model else s.llm_model
        if model not in s.llm_models:
            raise HTTPException(422, f'Model {model!r} tidak ada dalam allowlist provider')
        if s.llm_provider == 'openrouter':
            from app.ai.openrouter_llm import free_model

            try:
                free_model(model)
            except ValueError as e:
                raise HTTPException(422, str(e)) from e
        return await request.app.state.runner.submit(
            kg_id, source_id, kind='schema', force=bool(body and body.force), model=model
        )

    @app.get('/api/kgs/{kg_id}/sources/{source_id}/schema')
    async def source_schema(request: Request, kg_id: str, source_id: str):
        return proposal(await source_for(request, kg_id, source_id))

    @app.put('/api/kgs/{kg_id}/sources/{source_id}/schema')
    async def update_schema(request: Request, kg_id: str, source_id: str, body: SchemaEdit):
        src = await source_for(request, kg_id, source_id)
        try:
            return await edit_proposal(
                _d(request),
                src,
                body.revision,
                body.ontology,
                extraction_instructions=body.extraction_instructions,
            )
        except SchemaConflict:
            raise
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    @app.get('/api/sources/{source_id}')
    async def get_source(request: Request, source_id: str):
        src = await source_record(_d(request), source_id)
        if src is None:
            raise HTTPException(404, 'source tidak ditemukan')
        return src

    # ---- ingest jobs (A5) ----
    @app.post('/api/kgs/{kg_id}/ingest-jobs', status_code=202)
    async def start_job(request: Request, kg_id: str, body: JobIn):
        await _kg(request, kg_id)
        if not request.app.state.llm:
            raise HTTPException(503, 'LLM belum dikonfigurasi; ekstraksi butuh LLM')
        src = await source_for(request, kg_id, body.source_id)
        snapshot = await approved_snapshot(_d(request), src, body.schema_revision)
        return await request.app.state.runner.submit(kg_id, body.source_id, snapshot=snapshot)

    @app.get('/api/kgs/{kg_id}/ingest-jobs')
    async def list_jobs(request: Request, kg_id: str):
        return await request.app.state.runner.list(kg_id)

    @app.get('/api/ingest-jobs')
    async def latest_jobs(request: Request):
        return await request.app.state.runner.latest_per_kg()

    @app.get('/api/ingest-jobs/{job_id}')
    async def get_job(request: Request, job_id: str):
        job = await request.app.state.runner.get(job_id)
        if job is None:
            raise HTTPException(404, 'job tidak ditemukan')
        return job

    @app.post('/api/ingest-jobs/{job_id}/cancel')
    async def cancel_job(request: Request, job_id: str):
        await request.app.state.runner.cancel(job_id)
        return await request.app.state.runner.get(job_id)

    @app.post('/api/ingest-jobs/{job_id}/retry', status_code=202)
    async def retry_job(request: Request, job_id: str):
        if not request.app.state.llm:
            raise HTTPException(503, 'LLM belum dikonfigurasi')
        return await request.app.state.runner.retry(job_id)

    # ---- draft & review (A6, B) ----
    @app.post('/api/kgs/{kg_id}/draft')
    async def ensure_draft(request: Request, kg_id: str):
        await _kg(request, kg_id)
        return {'group_id': await V.ensure_draft(_d(request), kg_id)}

    @app.delete('/api/kgs/{kg_id}/draft')
    async def discard_draft(request: Request, kg_id: str):
        await _kg(request, kg_id)
        await require_idle(request, kg_id)
        return {'deleted': await V.discard_draft(_d(request), kg_id)}

    @app.get('/api/kgs/{kg_id}/draft/changes')
    async def draft_changes(request: Request, kg_id: str):
        await _kg(request, kg_id)
        return await D.review_changes(_d(request), kg_id)

    @app.post('/api/kgs/{kg_id}/draft/changes/{item_id}/reject')
    async def reject_change(request: Request, kg_id: str, item_id: str):
        await D.reject_change(_g(request), kg_id, item_id)
        return await D.review_changes(_d(request), kg_id)

    @app.post('/api/kgs/{kg_id}/draft/conflicts/{edge_uuid}/keep')
    async def keep_conflict(request: Request, kg_id: str, edge_uuid: str):
        n = await D.resolve_conflict(_d(request), kg_id, edge_uuid)
        return {'invalidated': n}

    @app.patch('/api/kgs/{kg_id}/draft/entities/{uuid}')
    async def patch_entity(request: Request, kg_id: str, uuid: str, body: EntityPatch):
        return await D.update_entity(
            _g(request), kg_id, uuid, name=body.name, summary=body.summary, attributes=body.attributes
        )

    @app.delete('/api/kgs/{kg_id}/draft/entities/{uuid}')
    async def delete_entity(request: Request, kg_id: str, uuid: str):
        return {'edges_removed': await D.delete_entity(_d(request), kg_id, uuid)}

    @app.post('/api/kgs/{kg_id}/draft/entities/{uuid}/merge')
    async def merge_entity(request: Request, kg_id: str, uuid: str, body: MergeIn):
        return await D.merge_entities(
            _g(request), kg_id, uuid, body.target_uuid, name=body.name, summary_mode=body.summary_mode
        )

    @app.patch('/api/kgs/{kg_id}/draft/edges/{uuid}')
    async def patch_edge(request: Request, kg_id: str, uuid: str, body: EdgePatch):
        return await D.update_edge(_g(request), kg_id, uuid, fact=body.fact, name=body.name, invalidate=body.invalidate)

    @app.post('/api/kgs/{kg_id}/draft/edges', status_code=201)
    async def create_edge(request: Request, kg_id: str, body: EdgeCreate):
        await _kg(request, kg_id)
        return await D.create_edge(
            _g(request),
            kg_id,
            body.source_uuid,
            body.target_uuid,
            name=body.name,
            fact=body.fact,
        )

    @app.delete('/api/kgs/{kg_id}/draft/edges/{uuid}')
    async def delete_edge(request: Request, kg_id: str, uuid: str):
        await D.delete_edge(_d(request), kg_id, uuid)
        return {'deleted': uuid}

    @app.get('/api/kgs/{kg_id}/graph')
    async def graph(request: Request, kg_id: str, version: str = 'draft', limit: int = 500):
        kg = await _kg(request, kg_id)
        if version == 'latest':
            version = 'draft' if kg.has_draft or not kg.latest else f'v{kg.latest}'
        return await D.graph_view(_d(request), kg_id, version, limit)

    # ---- versions (A7, B5, C) ----
    @app.get('/api/kgs/{kg_id}/versions')
    async def versions(request: Request, kg_id: str):
        kg = await _kg(request, kg_id)
        return {'kg': _kg_json(kg), 'versions': [asdict(v) for v in await V.list_versions(_d(request), kg_id)]}

    @app.post('/api/kgs/{kg_id}/versions', status_code=201)
    async def commit(request: Request, kg_id: str, body: CommitIn):
        await _kg(request, kg_id)
        await require_idle(request, kg_id)
        try:
            return asdict(await V.commit(_d(request), kg_id, body.message, kind=body.kind))
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.post('/api/kgs/{kg_id}/versions/{n}/restore', status_code=201)
    async def restore(request: Request, kg_id: str, n: int, body: RestoreIn):
        await _kg(request, kg_id)
        await require_idle(request, kg_id)
        try:
            return asdict(await V.restore(_d(request), kg_id, n, body.message))
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.get('/api/kgs/{kg_id}/versions/diff')
    async def version_diff(request: Request, kg_id: str, base: str, compare: str):
        await _kg(request, kg_id)
        return await V.diff(_d(request), V.resolve_group(kg_id, base), V.resolve_group(kg_id, compare))

    # ---- ask (D) ----
    @app.post('/api/kgs/{kg_id}/ask')
    async def ask(request: Request, kg_id: str, body: AskIn):
        from app.kg.ask import AskRetryableError
        from app.kg.ask import ask as run_ask

        kg = await _kg(request, kg_id)
        groq = request.app.state.llm
        if not groq:
            raise HTTPException(503, 'LLM belum dikonfigurasi; jawaban butuh LLM')
        version = body.version
        if version == 'latest':
            if not kg.latest and not kg.has_draft:
                raise HTTPException(409, 'KG ini belum punya data')
            version = f'v{kg.latest}' if kg.latest else 'draft'
        group_id = V.resolve_group(kg_id, version)
        s: Settings = request.app.state.settings
        try:
            result = await run_ask(
                _g(request),
                groq,
                body.question,
                group_id=group_id,
                top_k=body.top_k,
                point_in_time=body.point_in_time,
                include_invalid=body.include_invalid,
                model=body.model,
                temperature=s.groq_answer_temperature,
            )
        except AskRetryableError as e:
            raise HTTPException(
                503,
                detail={'code': e.code, 'message': str(e), 'retry_after': e.retry_after},
                headers={'Retry-After': str(e.retry_after)},
            ) from e
        refs = [asdict(r) for r in result.references]
        sub = await _subgraph(_d(request), [r['edge_uuid'] for r in refs])
        return {
            'answer': result.answer,
            'references': refs,
            'subgraph': sub,
            'ms': result.ms,
            'group_id': group_id,
            'version': version,
        }

    # ------------------------------------------------------------ KBS rules

    @app.get('/api/kgs/{kg_id}/kbs')
    async def kbs_state(request: Request, kg_id: str, version: str = 'latest'):
        await _kg(request, kg_id)
        data_dir = request.app.state.settings.data_dir
        st = kbs_store.load_kbs(data_dir, kg_id)
        try:
            draft_snap = await resolve_snapshot(_d(request), data_dir, kg_id, version)
        except KeyError:
            draft_snap = st.draft
        return {
            'draft': draft_snap.model_dump(mode='json'),
            'versions': [
                {
                    'version': r.version,
                    'policy_version': r.policy_version,
                    'released_at': r.released_at.isoformat() if r.released_at else None,
                    'assertions': len(r.assertions),
                }
                for r in st.releases
            ],
        }

    @app.post('/api/kgs/{kg_id}/kbs/entities', status_code=201)
    async def kbs_add_entity(request: Request, kg_id: str, body: KbsEntityIn):
        await _kg(request, kg_id)
        st = kbs_store.add_entity(
            request.app.state.settings.data_dir,
            kg_id,
            EntityRecord(id=body.id, label=body.label, kind=body.kind),
        )
        return st.draft.model_dump(mode='json')

    @app.post('/api/kgs/{kg_id}/kbs/assertions', status_code=201)
    async def kbs_add_assertion(request: Request, kg_id: str, body: KbsAssertionIn):
        await _kg(request, kg_id)
        data_dir = request.app.state.settings.data_dir
        st = kbs_store.load_kbs(data_dir, kg_id)
        aid = body.id or kbs_store.next_assertion_id(st)
        rec_at = body.recorded_at or body.valid_from
        ev = [
            EvidenceGroup(
                items=[
                    EvidenceItem(
                        message_id=body.message_id,
                        quote=body.quote,
                        recorded_at=rec_at,
                        source_type='manual' if body.source_type == 'manual' else 'whatsapp',
                        author=body.author,
                    )
                ]
            )
        ]
        assertion = Assertion(
            id=aid,
            predicate=body.predicate,
            subject=body.subject,
            object_value=body.object_value,
            valid_from=body.valid_from,
            valid_to=body.valid_to,
            evidence_groups=ev,
            review_status=body.review_status,
            reviewer=body.reviewer,
            reviewed_at=datetime.now() if body.review_status != 'pending' and body.reviewer else None,
            reason=body.reason,
        )
        if st.draft.entities:
            err = kbs_models.validate_assertion_types(assertion, st.draft.entities)
            if err:
                raise HTTPException(422, err)
        updated = kbs_store.add_assertion(data_dir, kg_id, assertion)
        return updated.draft.model_dump(mode='json')

    @app.patch('/api/kgs/{kg_id}/kbs/assertions/{assertion_id}/review')
    async def kbs_review_assertion(request: Request, kg_id: str, assertion_id: str, body: KbsReviewIn):
        await _kg(request, kg_id)
        try:
            updated = kbs_store.review_assertion(
                request.app.state.settings.data_dir,
                kg_id,
                assertion_id,
                review_status=body.review_status,
                reviewer=body.reviewer,
                reason=body.reason,
            )
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        return updated.draft.model_dump(mode='json')

    @app.post('/api/kgs/{kg_id}/kbs/release', status_code=201)
    async def kbs_release(request: Request, kg_id: str):
        await _kg(request, kg_id)
        snap = kbs_store.release_snapshot(request.app.state.settings.data_dir, kg_id)
        return snap.model_dump(mode='json')

    @app.post('/api/kgs/{kg_id}/kbs/seed-demo')
    async def kbs_seed_demo(request: Request, kg_id: str):
        await _kg(request, kg_id)
        st = seed_coordination_demo(request.app.state.settings.data_dir, kg_id)
        return st.draft.model_dump(mode='json')

    @app.post('/api/kgs/{kg_id}/kbs/extract-chat')
    async def kbs_extract_chat(
        request: Request,
        kg_id: str,
        file: Annotated[UploadFile, File()],
        owner: Annotated[str, Form()] = 'Anda',
        tz: Annotated[str, Form()] = 'Asia/Jakarta',
        auto_approve: Annotated[bool, Form()] = True,
        model: Annotated[str | None, Form()] = None,
    ):
        await _kg(request, kg_id)
        llm = request.app.state.llm
        if not llm:
            raise HTTPException(503, 'API key LLM belum diisi; periksa konfigurasi provider')
        raw_bytes = await file.read()
        text = raw_bytes.decode('utf-8', errors='replace')
        s: Settings = request.app.state.settings
        try:
            prepared = prepare_source(
                text,
                filename=file.filename or 'chat.txt',
                owner=owner.strip() or 'Anda',
                tz=tz or s.default_tz,
                gap_hours=s.episode_gap_hours,
                max_messages=s.episode_max_messages,
            )
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        chosen_model = model or s.llm_model
        extracted = await extract_kbs_candidates(llm, prepared.parsed, model=chosen_model, auto_approve=auto_approve)
        st = apply_extraction_to_store(s.data_dir, kg_id, extracted, auto_approve=auto_approve)
        return {
            'draft': st.draft.model_dump(mode='json'),
            'model': chosen_model,
            'entities': len(extracted.entities),
            'assertions': len(extracted.assertions),
            'revisions': len(extracted.revisions),
        }

    @app.post('/api/kgs/{kg_id}/kbs/reason')
    async def kbs_reason(request: Request, kg_id: str, body: KbsReasonIn):
        await _kg(request, kg_id)
        data_dir = request.app.state.settings.data_dir
        try:
            snap = await resolve_snapshot(_d(request), data_dir, kg_id, body.version)
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        res = evaluate_cq(
            snap,
            body.cq,
            valid_at=body.valid_at,
            evidence_cutoff=body.evidence_cutoff,
            target_id=body.target_id,
            secondary_id=body.secondary_id,
        )
        return res.model_dump(mode='json')


async def _subgraph(driver, edge_uuids: list[str]) -> dict[str, Any]:
    if not edge_uuids:
        return {'nodes': [], 'edges': []}
    rows = await V._q(
        driver,
        'MATCH (a:Entity)-[r:RELATES_TO]->(b:Entity) WHERE r.uuid IN $u '
        'RETURN r.uuid AS id, r.name AS name, r.invalid_at IS NOT NULL AS stale, '
        "  a.uuid AS s, a.name AS sn, [x IN labels(a) WHERE x <> 'Entity'][0] AS st, "
        "  b.uuid AS t, b.name AS tn, [x IN labels(b) WHERE x <> 'Entity'][0] AS tt",
        u=edge_uuids,
    )
    nodes: dict[str, dict] = {}
    edges = []
    for r in rows:
        nodes[r['s']] = {'id': r['s'], 'label': r['sn'], 'type': r['st'] or 'Entity'}
        nodes[r['t']] = {'id': r['t'], 'label': r['tn'], 'type': r['tt'] or 'Entity'}
        n = edge_uuids.index(r['id']) + 1
        edges.append(
            {'id': r['id'], 'source': r['s'], 'target': r['t'], 'label': f'[{n}] {r["name"]}', 'stale': r['stale']}
        )
    return {'nodes': list(nodes.values()), 'edges': edges}


app = create_app()
