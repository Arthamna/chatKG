"""Evaluate 1-request LLM extraction & deterministic KBS rules against sample/eval/ground_truth.json.

Usage (from chatKG-v1/backend):
  uv run python sample/eval/evaluate.py --check-gt   # verify GT + rule engine CQs (0 LLM calls)
  uv run python sample/eval/evaluate.py --live       # run live 1-request LLM extraction on all 4 scenarios
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from graphiti_core.edges import EntityEdge, EpisodicEdge
from graphiti_core.nodes import EntityNode, EpisodicNode

from app.ai.discovery import deterministic_coordination_schema
from app.config import get_settings
from app.ingest.prepare import prepare_source
from app.kbs.models import Assertion, EntityRecord, EvidenceGroup, EvidenceItem, GraphSnapshot, Revision
from app.kbs.rules import evaluate_cq
from app.kg.graph import build_budget, build_generation
from app.kg.ingest import ingest_episodes
from app.kg.schema import Ontology

EVAL_DIR = Path(__file__).resolve().parent
GT_PATH = EVAL_DIR / 'ground_truth.json'


def _norm_label(text: str) -> str:
    s = ' '.join(text.strip().lower().split())
    if s.startswith('proyek '):
        s = s[len('proyek ') :]
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            return dt.astimezone(UTC).isoformat()
    except ValueError:
        pass
    return s


def compute_metrics(predicted: set[tuple[str, ...]], gold: set[tuple[str, ...]]) -> dict[str, float | int]:
    tp = len(predicted & gold)
    fp = len(predicted - gold)
    fn = len(gold - predicted)
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return {
        'tp': tp,
        'fp': fp,
        'fn': fn,
        'precision': round(precision * 100, 1),
        'recall': round(recall * 100, 1),
        'f1': round(f1 * 100, 1),
    }


def _gt_sets(sc: dict) -> tuple[set[tuple[str, str]], set[tuple[str, str, str]]]:
    labels = {e['id']: e['label'] for e in sc['entities']}
    gt_entities = {(_norm_label(e['label']), e['kind']) for e in sc['entities']}
    gt_facts = {
        (
            _norm_label(labels.get(a['subject'], a['subject'])),
            a['predicate'],
            _norm_label(labels.get(str(a['object_value']), str(a['object_value']))),
        )
        for a in sc['assertions']
    }
    return gt_entities, gt_facts


def check_ground_truth_cqs(gt: dict) -> tuple[int, int]:
    total, passed = 0, 0
    for sc in gt['scenarios']:
        entities = {e['id']: EntityRecord(**e) for e in sc['entities']}
        assertions = [
            Assertion(
                id=a['id'],
                predicate=a['predicate'],
                subject=a['subject'],
                object_value=a['object_value'],
                valid_from=datetime.fromisoformat(a['valid_from']),
                valid_to=datetime.fromisoformat(a['valid_to']) if a.get('valid_to') else None,
                evidence_groups=[
                    EvidenceGroup(
                        items=[
                            EvidenceItem(
                                message_id=a.get('message_id'),
                                quote=a.get('quote', a['id']),
                                recorded_at=datetime.fromisoformat(a.get('recorded_at', a['valid_from'])),
                            )
                        ]
                    )
                ],
                review_status='approved',
            )
            for a in sc['assertions']
        ]
        revisions = [
            Revision(
                id=r['id'],
                target_id=r['target_id'],
                effective_at=datetime.fromisoformat(r['effective_at']),
                replacement_id=r.get('replacement_id'),
                evidence_groups=[
                    EvidenceGroup(
                        items=[
                            EvidenceItem(
                                quote=r['id'],
                                recorded_at=datetime.fromisoformat(r.get('recorded_at', r['effective_at'])),
                            )
                        ]
                    )
                ],
                review_status='approved',
            )
            for r in sc.get('revisions', [])
        ]
        snap = GraphSnapshot(version='v1', entities=entities, assertions=assertions, revisions=revisions)
        for q in sc.get('competency_questions', []):
            total += 1
            res = evaluate_cq(
                snap,
                q['cq'],
                valid_at=datetime.fromisoformat(q['valid_at']),
                evidence_cutoff=datetime.fromisoformat(q['evidence_cutoff']) if q.get('evidence_cutoff') else None,
                target_id=q.get('target'),
            )
            ok = res.status == q['expected_status']
            if ok and 'expected_value' in q:
                ok = bool(res.items and res.items[0].get('status') == q['expected_value'])
            if ok:
                passed += 1
            else:
                print(f"[FAIL CQ] {sc['id']} {q['cq']} target={q.get('target')}: got {res.status} vs {q['expected_status']}")
    return passed, total


async def run_live_eval(gt: dict) -> None:
    s = get_settings()
    llm = build_generation(s, build_budget(s))
    ontology, _ = deterministic_coordination_schema(Ontology(), 1)

    saved_nodes: list[EntityNode] = []
    saved_edges: list[EntityEdge] = []

    async def cap_node(self, _driver):
        saved_nodes.append(self)

    async def cap_edge(self, _driver):
        saved_edges.append(self)

    EntityNode.generate_name_embedding = AsyncMock(return_value=None)  # type: ignore[method-assign]
    EntityNode.save = cap_node  # type: ignore[method-assign]
    EpisodicNode.save = AsyncMock(return_value=None)  # type: ignore[method-assign]
    EntityEdge.generate_embedding = AsyncMock(return_value=None)  # type: ignore[method-assign]
    EntityEdge.save = cap_edge  # type: ignore[method-assign]
    EpisodicEdge.save = AsyncMock(return_value=None)  # type: ignore[method-assign]

    graphiti = SimpleNamespace(
        driver=SimpleNamespace(execute_query=AsyncMock(return_value=([], None, None))),
        embedder=SimpleNamespace(),
        llm_client=llm,
    )

    tot_tp = tot_fp = tot_fn = 0
    print('| Skenario | GT | Pred | TP | FP | FN | Precision | Recall | F1 |')
    print('| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |')
    for sc in gt['scenarios']:
        saved_nodes.clear()
        saved_edges.clear()
        text = (EVAL_DIR / sc['file']).read_text(encoding='utf-8')
        prep = prepare_source(text, filename=sc['file'], owner=sc['owner'], aliases=sc.get('aliases') or {})
        await ingest_episodes(graphiti, prep.episodes, group_id=f"eval_{sc['id']}", instructions='', ontology=ontology)  # type: ignore[arg-type]

        by_uuid = {n.uuid: n.name for n in saved_nodes}
        pred_facts = {
            (_norm_label(by_uuid.get(e.source_node_uuid, '')), e.name, _norm_label(by_uuid.get(e.target_node_uuid, '')))
            for e in saved_edges
        }
        _, gt_facts = _gt_sets(sc)
        m = compute_metrics(pred_facts, gt_facts)
        tot_tp += int(m['tp'])
        tot_fp += int(m['fp'])
        tot_fn += int(m['fn'])
        print(
            f"| {sc['id']} | {len(gt_facts)} | {len(pred_facts)} | {m['tp']} | {m['fp']} | {m['fn']} | {m['precision']}% | {m['recall']}% | {m['f1']}% |"
        )

    p = tot_tp / (tot_tp + tot_fp) if (tot_tp + tot_fp) else 0.0
    r = tot_tp / (tot_tp + tot_fn) if (tot_tp + tot_fn) else 0.0
    f1 = (2 * p * r / (p + r)) if (p + r) else 0.0
    print(f'| **TOTAL** | {tot_tp + tot_fn} | {tot_tp + tot_fp} | {tot_tp} | {tot_fp} | {tot_fn} | **{p*100:.1f}%** | **{r*100:.1f}%** | **{f1*100:.1f}%** |')


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--live', action='store_true', help='Jalankan ekstraksi LLM 1-request pada seluruh skenario')
    parser.add_argument('--check-gt', action='store_true', help='Verifikasi ground_truth.json dan semua CQ')
    args = parser.parse_args()

    gt = json.loads(GT_PATH.read_text(encoding='utf-8'))
    total_assertions = sum(len(sc['assertions']) for sc in gt['scenarios'])
    passed, total_cq = check_ground_truth_cqs(gt)
    print(f'Ground truth: {len(gt["scenarios"])} skenario, {total_assertions} assertion unik, CQ rule check: {passed}/{total_cq} lulus.')
    if args.live:
        asyncio.run(run_live_eval(gt))


if __name__ == '__main__':
    main()
