"""Check, before submitting, that the server has every node class and model file."""

from __future__ import annotations

from typing import Any

from inpaint_run.domain.errors import MissingDependencyError, ServerError
from inpaint_run.domain.workflow import Graph, required_classes, required_models


def _choices(info: dict[str, Any], class_type: str, field: str) -> list[str]:
    """Read a combo's options in either /object_info shape.

    Legacy nodes publish [[options...], {config}]; V3-schema nodes publish
    ["COMBO", {"options": [...]}].
    """
    try:
        spec = info[class_type]["input"]["required"][field]
        options = spec[1]["options"] if spec[0] == "COMBO" else spec[0]
    except (KeyError, IndexError, TypeError) as exc:
        raise ServerError(
            f"/object_info has no choice list for {class_type}.{field}; unexpected response shape"
        ) from exc
    if not isinstance(options, list):
        raise ServerError(f"/object_info {class_type}.{field} is not a list of files")
    return options


def check(graph: Graph, info: dict[str, Any]) -> None:
    missing_nodes = sorted(c for c in required_classes(graph) if c not in info)
    if missing_nodes:
        raise MissingDependencyError(
            "ComfyUI lacks node classes: "
            + ", ".join(missing_nodes)
            + ". Install the packs listed in docs/adr/comfyui_inpaint_workflow_adr.md."
        )
    missing_models = [
        f"{r.class_type}.{r.field}={r.filename!r}"
        for r in required_models(graph)
        if r.filename not in _choices(info, r.class_type, r.field)
    ]
    if missing_models:
        raise MissingDependencyError(
            "ComfyUI lacks model files: "
            + "; ".join(missing_models)
            + ". Place them in the matching models/ folder (see the ADR install list)."
        )
