import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from tr_ars import api
from tr_ars.ranker_fusion import apply_weighted_rrf
from tr_ars.utils import (
    ScoreStatCalc,
    mergeMessages,
    node_type_filter,
    remove_blocked,
    specific_node_filter,
)


def result(subject, object_, score):
    return {
        "node_bindings": {
            "subject": {"ids": [subject], "attributes": []},
            "object": {"ids": [object_]},
        },
        "analyses": [{"score": score}],
    }


def message(results):
    return {"results": results, "knowledge_graph": {}, "auxiliary_graphs": {}}


def test_merge_preserves_distinct_assignments_and_combines_duplicate_analyses():
    first = message([result("A", "B", 0.1), result("B", "A", 0.2)])
    second = message([result("A", "B", 0.3), result("A", "B", 0.4), result("C", "B", 0.5)])

    merged = mergeMessages([first, second], "test")

    assert [
        (
            answer["node_bindings"]["subject"]["ids"][0],
            answer["node_bindings"]["object"]["ids"][0],
            [analysis["score"] for analysis in answer["analyses"]],
        )
        for answer in merged["results"]
    ] == [("A", "B", [0.3, 0.4, 0.1]), ("C", "B", [0.5]), ("B", "A", [0.2])]
    # the last message is merged into in place and returned, not copied
    assert merged is second
    assert len(first["results"][0]["analyses"]) == 1


def test_saved_merged_versions_are_unchanged_by_later_merges():
    def saved(msg):
        return json.dumps(msg, sort_keys=True)

    first = message([result("A", "B", 0.1)])
    second = message([result("A", "B", 0.2), result("C", "B", 0.3)])
    third = message([result("A", "B", 0.4), result("D", "B", 0.5)])

    # each merged version is stored serialized and reloaded fresh, as the database does
    version1 = saved(first)
    version2 = saved(mergeMessages([json.loads(version1), second], "test"))
    version3 = saved(mergeMessages([json.loads(version2), third], "test"))

    assert json.loads(version1)["results"][0]["analyses"] == [{"score": 0.1}]
    assert len(json.loads(version2)["results"]) == 2
    assert len(json.loads(version3)["results"]) == 3
    assert [a["score"] for a in json.loads(version2)["results"][0]["analyses"]] == [0.2, 0.1]


def test_snapshot_incoming_results_survives_merge(monkeypatch):
    from tr_ars import ranker_fusion
    from tr_ars.utils import snapshot_incoming_results

    monkeypatch.setattr(ranker_fusion, "get_config", lambda: {"enabled": True})
    first = message([result("A", "B", 0.1)])
    second = message([result("A", "B", 0.2)])

    snapshot = snapshot_incoming_results(second)
    mergeMessages([first, second], "test")

    assert [a["score"] for a in snapshot["results"][0]["analyses"]] == [0.2]

    monkeypatch.setattr(ranker_fusion, "get_config", lambda: {"enabled": False})
    assert snapshot_incoming_results(second) is None


def test_rank_fusion_matches_legacy_and_trapi20_bindings_by_query_node():
    forward = result("A", "B", 0.1)
    reverse = result("B", "A", 0.2)
    legacy = {"node_bindings": {"subject": [{"id": "A"}], "object": [{"id": "B"}]}}
    data = {"message": message([reverse, forward])}

    summary = apply_weighted_rrf(data, {"ranker": [legacy]}, {"ranker": 1}, 60)

    assert summary["applied"]
    assert data["message"]["results"] == [forward, reverse]


@pytest.mark.parametrize("binding_format", ["1.6", "2.0"])
def test_blocklist_keeps_surviving_alternative_and_prunes_empty_analysis(binding_format):
    def bind(*ids):
        if binding_format == "2.0":
            return {"ids": list(ids), "attributes": []}
        return [{"id": identifier} for identifier in ids]

    survivor = {
        "node_bindings": {"n": bind("allowed")},
        "analyses": [{"edge_bindings": {"e": bind("removed", "kept")}}],
    }
    removed = {
        "node_bindings": {"n": bind("allowed")},
        "analyses": [{"edge_bindings": {"e": bind("removed")}}],
    }
    message_data = {
        "knowledge_graph": {
            "nodes": {"blocked": {}, "allowed": {}},
            "edges": {
                "removed": {"subject": "blocked", "object": "allowed"},
                "kept": {"subject": "allowed", "object": "allowed"},
            },
        },
        "results": [survivor, removed],
    }
    remove_blocked(SimpleNamespace(id="test"), {"message": message_data}, {"blocked": {}})

    assert list(message_data["knowledge_graph"]["edges"]) == ["kept"]
    assert message_data["results"] == [survivor]
    assert survivor["analyses"][0]["edge_bindings"]["e"] == bind("kept")


def test_score_stats_use_analysis_scores_only_for_ara_responses():
    results = [
        {"analyses": [{"score": 0.25}, {"score": 0.75}], "ordering_components": {"confidence": 0.9}},
        {"analyses": [{"score": 1.0}], "ordering_components": {"confidence": 0.5}},
    ]

    assert ScoreStatCalc(results)["mean"] == pytest.approx(0.7)
    assert ScoreStatCalc(results, use_analysis_scores=True)["mean"] == pytest.approx(0.75)


def test_callback_enqueues_merge_when_validation_is_requested(rf, monkeypatch):
    parent = SimpleNamespace(pk=uuid4(), notify_subscribers=Mock())
    actor = SimpleNamespace(
        inforesid="infores:shepherd-aragorn",
        agent=SimpleNamespace(name="ara-shepherd-aragorn"),
    )
    child = SimpleNamespace(
        pk=uuid4(), actor_id=1, actor=actor, ref_id=parent.pk,
        params={"validate": True}, status="R", result_count=None,
        data=None, save_compressed_dict=Mock(), save=Mock(),
    )
    monkeypatch.setattr(api.Actor.objects, "get", lambda **kwargs: actor)
    monkeypatch.setattr(api, "get_object_or_404", Mock(side_effect=[child, parent]))
    enqueue = Mock()
    validator = Mock()
    monkeypatch.setattr(api.utils.merge_and_post_process, "apply_async", enqueue)
    monkeypatch.setattr(api.utils, "validate", validator)

    payload = {"message": message([result("A", "B", 0.5)])}
    payload["message"]["knowledge_graph"]["nodes"] = {"A": {}, "B": {}}
    request = rf.post(f"/ars/api/messages/{child.pk}", payload, content_type="application/json")
    response = api.message(request, child.pk)

    assert response.status_code == 201
    assert json.loads(response.content) == {"pk": str(child.pk)}
    validator.assert_not_called()
    enqueue.assert_called_once_with((parent.pk, payload["message"], actor.agent.name))
    child.save_compressed_dict.assert_called_once_with(payload)
    child.save.assert_called_once_with()


@pytest.mark.parametrize("binding_format", ["1.6", "2.0"])
def test_node_filters_drop_results_binding_a_forbidden_node(binding_format):
    def bind(identifier):
        if binding_format == "2.0":
            return {"ids": [identifier]}
        return [{"id": identifier}]

    def results():
        return [
            {"node_bindings": {"subject": bind("drug"), "object": bind("disease")}},
            {"node_bindings": {"subject": bind("gene"), "object": bind("disease")}},
        ]

    kept = [{"node_bindings": {"subject": bind("gene"), "object": bind("disease")}}]
    kg_nodes = {
        "drug": {"categories": ["biolink:ChemicalEntity"]},
        "gene": {"categories": ["biolink:Gene"]},
        "disease": {"categories": ["biolink:Disease"]},
    }

    assert specific_node_filter(results(), ["drug"]) == kept
    assert node_type_filter(kg_nodes, results(), ["ChemicalEntity"]) == kept
