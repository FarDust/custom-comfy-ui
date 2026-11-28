from __future__ import annotations

import json

import pytest

from inpaint_run.adapters.settings import DEFAULT_WORKFLOW
from inpaint_run.domain import workflow
from inpaint_run.domain.errors import WorkflowError


def test_shipped_workflow_links_resolve(graph):
    for node_id, node in graph.items():
        for value in node["inputs"].values():
            if isinstance(value, list):
                assert value[0] in graph, f"node {node_id} links to missing node {value[0]}"


def test_inject_sets_inputs_and_leaves_original_untouched(graph):
    before = json.dumps(graph, sort_keys=True)
    out = workflow.inject(graph, image_name="i.png", mask_name="m.png", prompt="hat", seed=7)
    assert out[workflow.find_node(out, workflow.TITLE_IMAGE)]["inputs"]["image"] == "i.png"
    assert out[workflow.find_node(out, workflow.TITLE_MASK)]["inputs"]["image"] == "m.png"
    assert out[workflow.find_node(out, workflow.TITLE_PROMPT)]["inputs"]["text"] == "hat"
    assert out[workflow.find_node(out, workflow.TITLE_SAMPLER)]["inputs"]["seed"] == 7
    assert json.dumps(graph, sort_keys=True) == before


def test_inject_override_and_unknown_override(graph):
    out = workflow.inject(
        graph,
        image_name="i",
        mask_name="m",
        prompt="p",
        seed=1,
        overrides={"Sampler": {"steps": 30}},
    )
    assert out[workflow.find_node(out, "Sampler")]["inputs"]["steps"] == 30
    with pytest.raises(WorkflowError, match="no input 'nope'"):
        workflow.inject(
            graph,
            image_name="i",
            mask_name="m",
            prompt="p",
            seed=1,
            overrides={"Sampler": {"nope": 1}},
        )


def test_inject_rejects_blank_prompt(graph):
    with pytest.raises(WorkflowError, match="prompt"):
        workflow.inject(graph, image_name="i", mask_name="m", prompt="  ", seed=1)


def test_missing_and_duplicate_title(graph):
    del graph[workflow.find_node(graph, "Sampler")]
    with pytest.raises(WorkflowError, match="'Sampler'"):
        workflow.validate_graph(graph)
    graph2 = workflow.load_graph(DEFAULT_WORKFLOW)
    graph2["99"] = json.loads(json.dumps(graph2[workflow.find_node(graph2, "Crop")]))
    with pytest.raises(WorkflowError, match="'Crop'"):
        workflow.validate_graph(graph2)


def test_ui_format_workflow_is_rejected(tmp_path):
    p = tmp_path / "ui.json"
    p.write_text(json.dumps({"nodes": [], "links": []}))
    with pytest.raises(WorkflowError, match="class_type"):
        workflow.load_graph(p)
