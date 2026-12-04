import copy
import json
from unittest.mock import MagicMock

import pytest

from tr_ars import utils

BLOCKLIST = {"BAD:1": "blocked"}


@pytest.fixture(params=["1.6", "2.0"])
def bind(request):
    """Builds a node, edge or path binding in the TRAPI 1.6 or 2.0 shape."""
    if request.param == "2.0":
        return lambda *ids: {"ids": list(ids)}
    return lambda *ids: [{"id": identifier} for identifier in ids]


def ids_of(binding):
    if isinstance(binding, dict):
        return binding["ids"]
    return [entry["id"] for entry in binding]


def edge(subject, obj, support_graphs=None):
    e = {"subject": subject, "object": obj, "predicate": "biolink:related_to"}
    if support_graphs is not None:
        e["attributes"] = [{"attribute_type_id": "biolink:support_graphs", "value": support_graphs}]
    return e


def result(bind, drug, *analyses):
    return {"node_bindings": {"n0": bind(drug), "n1": bind("DISEASE:1")},
            "analyses": [{"edge_bindings": {"e0": bind(*a)}} for a in analyses]}


def drug_of(res):
    return ids_of(res["node_bindings"]["n0"])[0]


@pytest.fixture
def message(bind):
    """BAD:1 is block-listed. It is used directly by a result, and indirectly through
    support graphs behind inferred edges."""
    return {
        "results": [
            result(bind, "BAD:1", ["bad-direct"]),                      # bound to the blocked node
            result(bind, "DRUG:1", ["good-direct", "inferred-lost"]),   # one of two bound edges goes
            result(bind, "DRUG:2", ["inferred-lost"]),                  # its only edge goes
            result(bind, "DRUG:3", ["inferred-kept"]),                  # untouched apart from support
        ],
        "knowledge_graph": {
            "nodes": {n: {"name": n.lower()} for n in
                      ("BAD:1", "DRUG:1", "DRUG:2", "DRUG:3", "GENE:1", "DISEASE:1")},
            "edges": {
                "bad-direct": edge("BAD:1", "DISEASE:1"),
                "good-direct": edge("DRUG:1", "DISEASE:1"),
                "bad-support": edge("BAD:1", "GENE:1"),
                "good-support": edge("DRUG:3", "GENE:1"),
                "gene-disease": edge("GENE:1", "DISEASE:1"),
                "inferred-lost": edge("DRUG:2", "DISEASE:1", support_graphs=["aux-all-bad"]),
                "inferred-kept": edge("DRUG:3", "DISEASE:1", support_graphs=["aux-all-bad", "aux-clean"]),
            },
        },
        "auxiliary_graphs": {
            "aux-all-bad": {"edges": ["bad-support"]},
            "aux-mixed": {"edges": ["bad-support", "gene-disease"]},
            "aux-clean": {"edges": ["good-support", "gene-disease"]},
        },
    }


@pytest.fixture
def cleaned(message):
    utils.remove_blocked(MagicMock(), {"message": message}, blocklist=BLOCKLIST)
    return message


def test_blocked_node_is_gone_from_the_whole_message(cleaned):
    assert "BAD:1" not in json.dumps(cleaned)


def test_other_nodes_are_kept(cleaned):
    assert set(cleaned["knowledge_graph"]["nodes"]) == {"DRUG:1", "DRUG:2", "DRUG:3", "GENE:1", "DISEASE:1"}


def test_edges_touching_the_blocked_node_are_removed(cleaned):
    edges = cleaned["knowledge_graph"]["edges"]
    assert "bad-direct" not in edges
    assert "bad-support" not in edges
    assert {"good-direct", "good-support", "gene-disease"} <= set(edges)


def test_auxiliary_graph_with_only_removed_edges_is_removed(cleaned):
    assert "aux-all-bad" not in cleaned["auxiliary_graphs"]


def test_auxiliary_graph_with_some_removed_edges_keeps_the_rest(cleaned):
    assert cleaned["auxiliary_graphs"]["aux-mixed"]["edges"] == ["gene-disease"]


def test_unaffected_auxiliary_graph_is_unchanged(cleaned):
    assert cleaned["auxiliary_graphs"]["aux-clean"]["edges"] == ["good-support", "gene-disease"]


def test_auxiliary_graphs_are_omitted_when_all_are_removed(message):
    message["auxiliary_graphs"] = {"aux-all-bad": {"edges": ["bad-support"]}}

    utils.remove_blocked(MagicMock(), {"message": message}, blocklist=BLOCKLIST)

    assert "auxiliary_graphs" not in message


def test_edge_that_lost_all_its_support_graphs_is_removed(cleaned):
    assert "inferred-lost" not in cleaned["knowledge_graph"]["edges"]


def test_edge_with_support_left_is_kept_without_the_removed_graph(cleaned):
    kept = cleaned["knowledge_graph"]["edges"]["inferred-kept"]
    assert kept["attributes"][0]["value"] == ["aux-clean"]


def test_results_bound_to_the_blocked_node_or_left_without_analyses_are_removed(cleaned):
    assert [drug_of(r) for r in cleaned["results"]] == ["DRUG:1", "DRUG:3"]


def test_removed_edge_is_dropped_from_a_binding_that_has_others(cleaned, bind):
    drug_one = next(r for r in cleaned["results"] if drug_of(r) == "DRUG:1")
    assert drug_one["analyses"][0]["edge_bindings"]["e0"] == bind("good-direct")


def test_analysis_support_graphs_lose_removed_graphs_and_are_omitted_when_empty(message, bind):
    drug_three = next(r for r in message["results"] if drug_of(r) == "DRUG:3")
    drug_three["analyses"] = [
        {"edge_bindings": {"e0": bind("inferred-kept")}, "support_graphs": ["aux-all-bad", "aux-clean"]},
        {"edge_bindings": {"e0": bind("inferred-kept")}, "support_graphs": ["aux-all-bad"]},
    ]

    utils.remove_blocked(MagicMock(), {"message": message}, blocklist=BLOCKLIST)

    assert drug_three["analyses"] == [
        {"edge_bindings": {"e0": bind("inferred-kept")}, "support_graphs": ["aux-clean"]},
        {"edge_bindings": {"e0": bind("inferred-kept")}},
    ]


def test_nothing_left_refers_to_something_removed(cleaned):
    edges = cleaned["knowledge_graph"]["edges"]
    nodes = cleaned["knowledge_graph"]["nodes"]
    aux_graphs = cleaned["auxiliary_graphs"]
    for e in edges.values():
        assert e["subject"] in nodes and e["object"] in nodes
        for attribute in e.get("attributes", []):
            assert set(attribute["value"]) <= set(aux_graphs)
    for aux_graph in aux_graphs.values():
        assert set(aux_graph["edges"]) <= set(edges)
    for res in cleaned["results"]:
        for binding in res["node_bindings"].values():
            assert set(ids_of(binding)) <= set(nodes)
        for analysis in res["analyses"]:
            for binding in analysis["edge_bindings"].values():
                assert set(ids_of(binding)) <= set(edges)


def test_report_lists_the_removed_nodes_and_results(message):
    mesg = MagicMock()
    mesg.id = "some-pk"

    pk, removed_nodes, removed_results = utils.remove_blocked(mesg, {"message": message}, blocklist=BLOCKLIST)

    assert pk == "some-pk"
    assert removed_nodes == [{"name": "bad:1"}]
    assert [drug_of(r) for r in removed_results] == ["BAD:1", "DRUG:2"]


def test_message_without_blocked_nodes_is_unchanged(message):
    before = copy.deepcopy(message)

    utils.remove_blocked(MagicMock(), {"message": message}, blocklist={"NOT:PRESENT": "x"})

    assert message == before


def test_pathfinder_analysis_whose_path_was_removed_is_removed(message, bind):
    message["results"] = [{
        "node_bindings": {"n0": bind("DRUG:3"), "n1": bind("DISEASE:1")},
        "analyses": [{"path_bindings": {"p0": bind("aux-all-bad")}},
                     {"path_bindings": {"p0": bind("aux-clean")}}],
    }]

    utils.remove_blocked(MagicMock(), {"message": message}, blocklist=BLOCKLIST)

    assert message["results"][0]["analyses"] == [{"path_bindings": {"p0": bind("aux-clean")}}]
