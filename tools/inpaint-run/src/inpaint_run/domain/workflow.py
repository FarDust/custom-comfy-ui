"""Pure graph operations on an API-format ComfyUI workflow."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from inpaint_run.domain.errors import WorkflowError

Graph = dict[str, dict[str, Any]]

# Titles the injection relies on; the workflow file owns them.
TITLE_IMAGE = "Input Image"
TITLE_MASK = "Input Mask"
TITLE_PROMPT = "Positive Prompt"
TITLE_SAMPLER = "Sampler"
TITLE_CROP = "Crop"
TITLE_SAVE = "Result"
REQUIRED_TITLES = (TITLE_IMAGE, TITLE_MASK, TITLE_PROMPT, TITLE_SAMPLER, TITLE_CROP, TITLE_SAVE)

# Loader node classes and the inputs that name a model file.
MODEL_FIELDS: dict[str, tuple[str, ...]] = {
    "UNETLoader": ("unet_name",),
    "DualCLIPLoader": ("clip_name1", "clip_name2"),
    "VAELoader": ("vae_name",),
}


@dataclass(frozen=True)
class ModelRequirement:
    node_id: str
    class_type: str
    field: str
    filename: str


def load_graph(path: Path) -> Graph:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise WorkflowError(f"cannot read workflow {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise WorkflowError(f"workflow {path} is not valid JSON: {exc}") from exc
    return validate_graph(raw)


def validate_graph(raw: Any) -> Graph:
    if not isinstance(raw, dict) or not raw:
        raise WorkflowError("workflow must be a non-empty API-format object (node id -> node)")
    for node_id, node in raw.items():
        if not isinstance(node, dict) or "class_type" not in node or "inputs" not in node:
            raise WorkflowError(
                f"node {node_id!r} lacks class_type/inputs; export with 'Save (API Format)'"
            )
    for title in REQUIRED_TITLES:
        find_node(raw, title)
    return raw


def find_node(graph: Graph, title: str) -> str:
    ids = [i for i, n in graph.items() if n.get("_meta", {}).get("title") == title]
    if len(ids) != 1:
        raise WorkflowError(f"expected exactly one node titled {title!r}, found {len(ids)}")
    return ids[0]


def inject(
    graph: Graph,
    *,
    image_name: str,
    mask_name: str,
    prompt: str,
    seed: int,
    overrides: dict[str, dict[str, Any]] | None = None,
) -> Graph:
    """Return a deep copy with the inputs set; the original stays untouched.

    overrides maps a node title to input values that must already exist on the node.
    """
    if not prompt.strip():
        raise WorkflowError("prompt must not be empty")
    out = copy.deepcopy(graph)
    out[find_node(out, TITLE_IMAGE)]["inputs"]["image"] = image_name
    out[find_node(out, TITLE_MASK)]["inputs"]["image"] = mask_name
    out[find_node(out, TITLE_PROMPT)]["inputs"]["text"] = prompt
    out[find_node(out, TITLE_SAMPLER)]["inputs"]["seed"] = seed
    for title, values in (overrides or {}).items():
        inputs = out[find_node(out, title)]["inputs"]
        for key, value in values.items():
            if key not in inputs:
                raise WorkflowError(f"node {title!r} has no input {key!r} to override")
            inputs[key] = value
    return out


def required_classes(graph: Graph) -> set[str]:
    return {n["class_type"] for n in graph.values()}


def required_models(graph: Graph) -> list[ModelRequirement]:
    found: list[ModelRequirement] = []
    for node_id, node in graph.items():
        for field in MODEL_FIELDS.get(node["class_type"], ()):
            if field not in node["inputs"]:
                raise WorkflowError(f"node {node_id} ({node['class_type']}) lacks input {field!r}")
            found.append(
                ModelRequirement(node_id, node["class_type"], field, node["inputs"][field])
            )
    return found


def save_node_id(graph: Graph) -> str:
    return find_node(graph, TITLE_SAVE)
