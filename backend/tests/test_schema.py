import copy
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.ai.discovery import discover_schema, sample_episodes
from app.kg.ingest import ingest_episodes
from app.kg.schema import Ontology
from app.kg.schema_store import merge_active_ontology, proposal, source_key


def example_schema(domain='commerce'):
    item = 'Product' if domain == 'commerce' else 'Appointment'
    return {
        'entity_types': [
            {'name': 'Person', 'description': 'Orang', 'attributes': []},
            {
                'name': item,
                'description': 'Informasi dalam percakapan',
                'attributes': [
                    {'name': 'scheduled_at', 'type': 'datetime', 'description': 'Waktu jika disebutkan'},
                ],
            },
        ],
        'edge_types': [{'name': 'DISCUSSES', 'description': 'Membahas'}],
        'edge_type_map': [{'source': 'Person', 'target': item, 'relations': ['DISCUSSES']}],
        'glossary': {},
    }


@pytest.mark.parametrize('domain', ['commerce', 'appointments'])
def test_dynamic_models_do_not_force_college_types(domain):
    ontology = Ontology.model_validate(example_schema(domain))
    entities, edges, pairs = ontology.graphiti_types()
    assert set(entities) == {'Person', 'Product' if domain == 'commerce' else 'Appointment'}
    assert set(edges) == {'DISCUSSES'}
    assert pairs[('Person', ontology.entity_types[1].name)] == ['DISCUSSES']
    model = entities[ontology.entity_types[1].name]
    assert model().scheduled_at is None
    assert isinstance(model(scheduled_at='2026-11-05T12:00:00+07:00').scheduled_at, datetime)


@pytest.mark.parametrize('attribute', ['uuid', 'summary', 'name', 'model_dump', 'class', '__dict__'])
def test_reserved_attributes_are_rejected(attribute):
    data = example_schema()
    data['entity_types'][1]['attributes'][0]['name'] = attribute
    with pytest.raises(ValidationError):
        Ontology.model_validate(data)


def test_invalid_references_duplicates_and_unsafe_types():
    for mutate in (
        lambda d: d['edge_type_map'][0].update(target='Missing'),
        lambda d: d['entity_types'].append(d['entity_types'][0]),
        lambda d: d['entity_types'][1]['attributes'][0].update(type='object'),
        lambda d: d.update(edge_type_map=[]),
    ):
        data = example_schema()
        mutate(data)
        with pytest.raises(ValidationError):
            Ontology.model_validate(data)


def test_extension_preserves_old_types_attributes_and_mappings():
    original = Ontology.model_validate(example_schema())
    extended = copy.deepcopy(example_schema())
    extended['entity_types'].append({'name': 'Store', 'description': 'Toko', 'attributes': []})
    Ontology.model_validate(extended).extend(original)
    for data in (example_schema('appointments'), example_schema()):
        data['entity_types'][1]['attributes'] = []
        with pytest.raises(ValueError):
            Ontology.model_validate(data).extend(original)


def test_excluded_baseline_type_stays_active_but_not_in_extraction_schema():
    baseline = Ontology.model_validate(example_schema())
    selected = Ontology(
        entity_types=[baseline.entity_types[0]],
        edge_types=[],
        edge_type_map=[],
        glossary={},
    )

    active = merge_active_ontology(selected, baseline)

    assert {item.name for item in selected.entity_types} == {'Person'}
    assert {item.name for item in active.entity_types} == {'Person', 'Product'}
    assert {item.name for item in active.edge_types} == {'DISCUSSES'}


def test_excluded_baseline_attribute_stays_active_but_not_in_extraction_schema():
    baseline = Ontology.model_validate(example_schema())
    selected_data = example_schema()
    selected_data['entity_types'][1]['attributes'] = []
    selected = Ontology.model_validate(selected_data)

    active = merge_active_ontology(selected, baseline)

    selected_product = next(item for item in selected.entity_types if item.name == 'Product')
    active_product = next(item for item in active.entity_types if item.name == 'Product')
    assert selected_product.attributes == []
    assert [attribute.name for attribute in active_product.attributes] == ['scheduled_at']


def test_sampling_is_bounded_and_covers_beginning_middle_end():
    episodes = [
        SimpleNamespace(name=str(i), start_local=datetime(2026, 11, 5), body='short\n' * 500) for i in range(40)
    ]
    sampled = sample_episodes(episodes)
    assert len(sampled) == 8
    assert sampled[0]['episode'] == '0' and sampled[-1]['episode'] == '39'
    assert all(len(s['body']) <= 1500 and s['body'].splitlines()[-1] == 'short' for s in sampled)
    assert sample_episodes([]) == []
    assert len(sample_episodes(episodes[:1])) == 1


async def test_discovery_semantic_repair_and_grounded_input():
    baseline = Ontology.model_validate(example_schema())
    llm = SimpleNamespace(
        generate_response=AsyncMock(side_effect=[example_schema('appointments'), baseline.model_dump()])
    )
    prepared = SimpleNamespace(
        parsed=SimpleNamespace(participants=['Ana', 'Budi'], tz='Asia/Jakarta'),
        episodes=[SimpleNamespace(name='ep', start_local=datetime(2026, 11, 5), body='Ana: Produk ini tersedia?')],
    )
    result, count = await discover_schema(llm, prepared, baseline)
    assert result == baseline and count == 1 and llm.generate_response.await_count == 2
    messages = llm.generate_response.call_args.args[0]
    assert 'existing_schema' in messages[1].content and 'Produk ini tersedia?' in messages[1].content


async def test_discovery_includes_long_compacted_message_without_truncating_full_episode():
    body = '[11:42] Ana: parameter ' + 'power_t ' * 500
    prepared = SimpleNamespace(
        parsed=SimpleNamespace(participants=['Ana'], tz='Asia/Jakarta'),
        episodes=[SimpleNamespace(name='ep', start_local=datetime(2026, 11, 5), body=body)],
    )
    llm = SimpleNamespace(generate_response=AsyncMock(return_value=example_schema()))

    _, count = await discover_schema(llm, prepared, Ontology())

    assert count == 1
    sampled = sample_episodes(prepared.episodes)
    assert sampled[0]['body'] == body[:1500].strip()
    assert sampled[0]['body'] in llm.generate_response.call_args.args[0][1].content
    assert prepared.episodes[0].body == body


async def test_ingest_passes_reviewed_schema_and_resumes_completed_episodes(monkeypatch):
    from graphiti_core.edges import EntityEdge, EpisodicEdge
    from graphiti_core.nodes import EntityNode, EpisodicNode

    schema = Ontology.model_validate(example_schema())
    payload = {
        'entities': [
            {'name': 'Ana', 'type': 'Person', 'summary': 'anggota', 'attributes': {}},
            {'name': 'App', 'type': 'Product', 'summary': 'produk', 'attributes': {}},
        ],
        'facts': [
            {'source': 'Ana', 'relation': 'DISCUSSES', 'target': 'App', 'fact': 'Ana membahas App', 'episode': 'new'}
        ],
    }
    monkeypatch.setattr(EntityNode, 'generate_name_embedding', AsyncMock(return_value=None))
    monkeypatch.setattr(EntityNode, 'save', AsyncMock(return_value=None))
    monkeypatch.setattr(EpisodicNode, 'save', AsyncMock(return_value=None))
    monkeypatch.setattr(EntityEdge, 'generate_embedding', AsyncMock(return_value=None))
    monkeypatch.setattr(EntityEdge, 'save', AsyncMock(return_value=None))
    monkeypatch.setattr(EpisodicEdge, 'save', AsyncMock(return_value=None))

    execute_query = AsyncMock(side_effect=[([{'name': 'old', 'uuid': 'old-id'}], None, None), ([], None, None)])
    graphiti = SimpleNamespace(
        driver=SimpleNamespace(execute_query=execute_query),
        embedder=SimpleNamespace(),
        llm_client=SimpleNamespace(generate_response=AsyncMock(return_value=payload)),
    )
    episodes = [
        SimpleNamespace(name=name, reference_time=datetime(2026, 11, 5), body='message', source_description='test')
        for name in ('old', 'new', 'new2')
    ]
    events = []
    report = await ingest_episodes(
        graphiti,
        episodes,
        group_id='kg_test__draft',
        instructions='test',
        progress=lambda kind, data: events.append((kind, data)),
        ontology=schema,
    )
    assert report.skipped == ['old'] and report.done == ['new', 'new2']
    assert graphiti.llm_client.generate_response.await_count == 1
    assert report.nodes == 2 and report.edges == 1
    done_events = [d for k, d in events if k == 'episode_done']
    assert done_events and 'nodes' in done_events[0] and 'edges' in done_events[0]


def test_changed_participant_mapping_invalidates_proposal():
    import json

    src = {'id': 's', 'owner': 'A', 'aliases': '{}', 'tz': 'Asia/Jakarta', 'date_order': None}
    src['schema_json'] = json.dumps({'source_key': source_key(src), 'ontology': example_schema()})
    assert proposal(src)
    assert proposal({**src, 'owner': 'Different'}) is None


def test_duplicate_edge_type_map_pairs_are_merged():
    raw = example_schema()
    raw['edge_types'].append({'name': 'OWNS', 'description': 'owns'})
    raw['edge_type_map'] = [
        {'source': 'Person', 'target': 'Product', 'relations': ['DISCUSSES', 'DISCUSSES']},
        {'source': 'Person', 'target': 'Product', 'relations': ['OWNS']},
    ]
    ont = Ontology.model_validate(raw)
    assert ont.edge_type_map[0].relations == ['DISCUSSES', 'OWNS']
    assert len(ont.edge_type_map) == 1


async def test_discovery_prunes_unmapped_edge_types():
    raw = example_schema()
    raw['edge_types'].append({'name': 'UNUSED_REL', 'description': 'unused'})
    prepared = SimpleNamespace(
        parsed=SimpleNamespace(participants=['Ana'], tz='Asia/Jakarta'),
        episodes=[SimpleNamespace(name='ep', start_local=datetime(2026, 11, 5), body='Ana: halo')],
    )
    llm = SimpleNamespace(generate_response=AsyncMock(return_value=raw))
    ontology, _ = await discover_schema(llm, prepared, Ontology())
    assert [e.name for e in ontology.edge_types] == ['DISCUSSES']


async def test_discovery_prunes_undefined_edge_type_map_references():
    raw = example_schema()
    raw['edge_type_map'] = [
        {'source': 'Person', 'target': 'Product', 'relations': ['DISCUSSES', 'UNDEFINED_REL']},
        {'source': 'UnknownEntity', 'target': 'Product', 'relations': ['DISCUSSES']},
    ]
    prepared = SimpleNamespace(
        parsed=SimpleNamespace(participants=['Ana'], tz='Asia/Jakarta'),
        episodes=[SimpleNamespace(name='ep', start_local=datetime(2026, 11, 5), body='Ana: halo')],
    )
    llm = SimpleNamespace(generate_response=AsyncMock(return_value=raw))
    ontology, _ = await discover_schema(llm, prepared, Ontology())
    assert [(m.source, m.target, m.relations) for m in ontology.edge_type_map] == [
        ('Person', 'Product', ['DISCUSSES'])
    ]


def test_deterministic_coordination_schema_extends_baseline():
    from app.ai.discovery import deterministic_coordination_schema

    baseline = Ontology.model_validate(example_schema())
    ontology, sampled = deterministic_coordination_schema(baseline, episode_count=3)
    assert sampled == 3
    ontology.extend(baseline)
    assert {'Person', 'Project', 'Task', 'Product'} <= {e.name for e in ontology.entity_types}
    assert {'PART_OF', 'ASSIGNED_TO', 'PRIMARY_OWNER', 'DEPENDS_ON', 'DISCUSSES'} <= {
        e.name for e in ontology.edge_types
    }


async def test_ingest_normalizes_predicates_directions_and_literal_labels(monkeypatch):
    from graphiti_core.edges import EntityEdge, EpisodicEdge
    from graphiti_core.nodes import EntityNode, EpisodicNode

    saved_nodes: list[EntityNode] = []
    saved_edges: list[EntityEdge] = []

    async def cap_node(self, _driver):
        saved_nodes.append(self)

    async def cap_edge(self, _driver):
        saved_edges.append(self)

    monkeypatch.setattr(EntityNode, 'generate_name_embedding', AsyncMock(return_value=None))
    monkeypatch.setattr(EntityNode, 'save', cap_node)
    monkeypatch.setattr(EpisodicNode, 'save', AsyncMock(return_value=None))
    monkeypatch.setattr(EntityEdge, 'generate_embedding', AsyncMock(return_value=None))
    monkeypatch.setattr(EntityEdge, 'save', cap_edge)
    monkeypatch.setattr(EpisodicEdge, 'save', AsyncMock(return_value=None))

    payload = {
        'entities': [
            {'name': 'Andi', 'type': 'Person', 'summary': '', 'attributes': {}},
            {'name': 'Endpoint Presensi', 'type': 'Task', 'summary': '', 'attributes': {}},
        ],
        'facts': [
            {
                'source': 'Andi',
                'relation': 'PRIMARY_OWNER',
                'target': 'Endpoint Presensi',
                'fact': 'Andi PJ utama Endpoint Presensi',
                'quote': '[08:36] Andi: aku ambil dan jadi PJ utamanya ya.',
                'episode': 'ep1',
            },
            {
                'source': 'Endpoint Presensi',
                'relation': 'DEADLINE',
                'target': '2026-11-16T16:00:00+07:00',
                'fact': 'Deadline 16:00',
                'quote': '[08:46] Andi: deadline Endpoint Presensi 16 Nov jam 16.00',
                'episode': 'ep1',
            },
            {
                'source': 'Endpoint Presensi',
                'relation': 'DUE_AT',
                'target': 'Endpoint Presensi',
                'fact': 'Deadline baru 20:00',
                'valid_at': '2026-11-16T20:00:00+07:00',
                'quote': 'diundur jam 20.00',
                'episode': 'ep1',
            },
            {
                'source': 'Endpoint Presensi',
                'relation': 'STATUS',
                'target': 'open',
                'fact': 'Status open',
                'quote': '[14:00] Andi: info tugas Endpoint Presensi masih open ya',
                'episode': 'ep1',
            },
            {
                'source': 'Endpoint Presensi',
                'relation': 'HAS_STATUS',
                'target': 'open',
                'fact': 'Duplikat status open',
                'quote': 'duplikat',
                'episode': 'ep1',
            },
            {
                'source': 'Endpoint Presensi',
                'relation': 'HAS_STATUS',
                'target': 'unknown_status',
                'fact': 'Status tidak valid',
                'quote': 'invalid',
                'episode': 'ep1',
            },
        ],
    }
    graphiti = SimpleNamespace(
        driver=SimpleNamespace(execute_query=AsyncMock(return_value=([], None, None))),
        embedder=SimpleNamespace(),
        llm_client=SimpleNamespace(generate_response=AsyncMock(return_value=payload)),
    )
    ep = SimpleNamespace(name='ep1', reference_time=datetime(2026, 11, 14), body='chat', source_description='test')
    await ingest_episodes(graphiti, [ep], group_id='kg_test__draft', instructions='')

    by_uuid = {n.uuid: n for n in saved_nodes}
    assert [(by_uuid[e.source_node_uuid].name, e.name, by_uuid[e.target_node_uuid].name) for e in saved_edges] == [
        ('Endpoint Presensi', 'PRIMARY_OWNER', 'Andi'),
        ('Endpoint Presensi', 'DUE_AT', '2026-11-16T16:00:00+07:00'),
        ('Endpoint Presensi', 'DUE_AT', '2026-11-16T20:00:00+07:00'),
        ('Endpoint Presensi', 'HAS_STATUS', 'open'),
    ]
    assert saved_edges[0].attributes['quote'] == '[08:36] Andi: aku ambil dan jadi PJ utamanya ya.'
    labels_by_name = {n.name: n.labels for n in saved_nodes}
    assert labels_by_name['2026-11-16T16:00:00+07:00'] == ['Entity', 'Timestamp']
    assert labels_by_name['open'] == ['Entity', 'Status']
