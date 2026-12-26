from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from comfy_private_region_worker.contract import RegionWorkerError, WorkerGraph


@pytest.fixture
def witness() -> tuple[dict[str, Any], dict[str, str], dict[str, str]]:
    raw = json.loads((Path(__file__).parent / "fixtures" / "app_native_stage_a.json").read_text(encoding="utf-8"))
    return json.loads(raw["graph_json"]), json.loads(raw["roles_json"]), raw


def parse(graph: dict[str, Any], roles: dict[str, str], raw: dict[str, str]) -> WorkerGraph:
    return WorkerGraph.parse(
        json.dumps(graph), json.dumps(roles), raw["source_name"], raw["source_sha256"], raw["worker_id"]
    )


def test_approved_app_parameters_and_retry_paths_preserve_the_same_native_graph(witness):
    graph, roles, raw = witness
    # These are the user input values from the real app binder, not template expressions.
    for node_id, value in {
        "2": "jacket",
        "3": "",
        "6": True,
        "7": "",
        "8": 0.95,
        "9": 160,
        "27": True,
    }.items():
        graph[node_id]["inputs"]["value"] = value
    first = parse(graph, roles, raw)
    assert len(first.graph) == 103
    assert first.protection_requested is True  # attribute mode protects face/hair automatically
    assert set(first.roles.values()) == {"mask", "protected", "status", "verdict", "automatic_region_margin"}
    assert set(first.graph) == {str(index) for index in range(103)}

    graph["20"]["inputs"]["value"] = "inpainter-launcher/new-parent-time"
    # Relabel every template node and its edges. Neither app titles nor IDs carry
    # detector semantics, so this is still the same approved native DAG.
    renames = {node_id: f"renamed-{index}" for index, node_id in enumerate(reversed(graph))}
    renamed_graph = {}
    for node_id, node in graph.items():
        inputs = {
            key: [renames[value[0]], value[1]] if isinstance(value, list) else value
            for key, value in node["inputs"].items()
        }
        renamed_graph[renames[node_id]] = {
            "class_type": node["class_type"],
            "inputs": inputs,
            "_meta": {"title": "presentation-only title"},
        }
    second = parse(renamed_graph, {renames[node_id]: role for node_id, role in roles.items()}, raw)
    assert second.graph == first.graph
    assert second.roles == first.roles
    assert second.fingerprint == first.fingerprint

    graph["8"]["inputs"]["value"] = 0.1
    assert parse(graph, roles, raw).fingerprint != first.fingerprint
    graph["27"]["inputs"]["value"] = False
    assert parse(graph, roles, raw).protection_requested is False
    graph["7"]["inputs"]["value"] = "face"
    assert parse(graph, roles, raw).protection_requested is True


def test_mask_cannot_select_a_synthetic_result_while_detector_is_dormant(witness):
    graph, roles, raw = witness
    # Still contains the complete SAM/Qwen branch through on_true, but the
    # attacker has made the output deterministically choose its zero-mask arm.
    graph["128"]["inputs"]["switch"] = ["116", 0]
    with pytest.raises(RegionWorkerError, match="topology"):
        parse(graph, roles, raw)


def test_identical_bytes_at_another_upload_reference_have_different_provenance(witness):
    graph, roles, raw = witness
    first = parse(graph, roles, raw)
    alternate = "inpainter-launcher/another-canonical-upload.png"
    graph["1"]["inputs"]["image"] = alternate
    second = parse(graph, roles, {**raw, "source_name": alternate})
    assert second.source_sha256 == first.source_sha256
    assert second.worker_id == first.worker_id
    assert second.graph == first.graph
    assert second.fingerprint != first.fingerprint


def test_equivalent_native_and_web_numbers_have_one_worker_identity(witness):
    graph, roles, raw = witness
    graph["8"]["inputs"]["value"] = 1.0
    first = parse(graph, roles, raw)
    for node in graph.values():
        node["inputs"] = {
            key: int(value) if isinstance(value, float) and value.is_integer() else value
            for key, value in node["inputs"].items()
        }
    second = parse(graph, roles, raw)
    assert second.graph == first.graph
    assert second.fingerprint == first.fingerprint


def test_role_roots_cannot_be_swapped_or_replace_fixed_detector_expressions(witness):
    graph, roles, raw = witness
    roles["138"], roles["139"] = roles["139"], roles["138"]
    with pytest.raises(RegionWorkerError, match="topology|parameter"):
        parse(graph, roles, raw)
    roles["138"], roles["139"] = roles["139"], roles["138"]
    graph["72"]["inputs"]["expression"] = "True"
    with pytest.raises(RegionWorkerError, match="topology"):
        parse(graph, roles, raw)


def test_unassigned_preview_roots_are_not_forwarded_to_native_comfy(witness):
    graph, roles, raw = witness
    first = parse(graph, roles, raw)
    graph["unassigned-value"] = {"class_type": "PrimitiveString", "inputs": {"value": "UNASSIGNED_MARKER"}}
    graph["unassigned-preview"] = {"class_type": "PreviewAny", "inputs": {"source": ["unassigned-value", 0]}}
    second = parse(graph, roles, raw)
    assert second.graph == first.graph
    assert second.fingerprint == first.fingerprint
    assert "UNASSIGNED_MARKER" not in json.dumps(second.graph)
    output_nodes = {
        node_id for node_id, node in second.graph.items() if node["class_type"] in {"SaveImage", "PreviewAny"}
    }
    assert output_nodes == set(second.roles)


@pytest.mark.parametrize(
    ("node_id", "value"),
    [("2", "  "), ("7", "x" * 4097), ("6", "true"), ("8", True), ("8", 1.01), ("9", 161), ("9", 16.5)],
)
def test_mutable_detector_values_have_explicit_bounds_and_types(witness, node_id, value):
    graph, roles, raw = witness
    graph[node_id]["inputs"]["value"] = value
    with pytest.raises(RegionWorkerError, match="invalid detector parameter"):
        parse(graph, roles, raw)


def test_painted_mask_and_nonapp_expansion_switch_cannot_be_authorized(witness):
    graph, roles, raw = witness
    graph["5"]["inputs"]["value"] = True
    with pytest.raises(RegionWorkerError, match="topology"):
        parse(graph, roles, raw)
    graph["5"]["inputs"]["value"] = False
    graph["14"]["inputs"]["value"] = 200
    with pytest.raises(RegionWorkerError, match="topology"):
        parse(graph, roles, raw)


def test_bounded_graph_rejects_cycles_oversize_and_duplicate_json_keys(witness):
    graph, roles, raw = witness
    graph["85"]["inputs"]["string"] = ["85", 0]
    with pytest.raises(RegionWorkerError, match="cyclic"):
        parse(graph, roles, raw)
    graph["85"]["inputs"]["string"] = ["2", 0]
    for index in range(80):
        graph[f"extra-{index}"] = {"class_type": "PrimitiveString", "inputs": {"value": "x"}}
    with pytest.raises(RegionWorkerError, match="graph size"):
        parse(graph, roles, raw)
    for index in range(80):
        del graph[f"extra-{index}"]
    graph["2"]["_meta"]["title"] = "x" * (128 * 1024)
    with pytest.raises(RegionWorkerError, match="graph JSON"):
        parse(graph, roles, raw)
    with pytest.raises(RegionWorkerError, match="graph JSON"):
        WorkerGraph.parse(
            '{"1":{},"1":{}}', raw["roles_json"], raw["source_name"], raw["source_sha256"], raw["worker_id"]
        )
