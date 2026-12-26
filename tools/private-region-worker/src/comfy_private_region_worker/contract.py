"""Private worker graph contract. Never accepts arbitrary Comfy graph execution."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

NODE_TYPES = frozenset(
    {
        "CheckpointLoaderSimple",
        "CLIPLoader",
        "CLIPTextEncode",
        "ComfyMathExpression",
        "ComfySwitchNode",
        "GetImageSize",
        "ImageScale",
        "LoadImage",
        "MaskComposite",
        "MaskToImage",
        "PreviewAny",
        "PrimitiveBoolean",
        "PrimitiveFloat",
        "PrimitiveInt",
        "PrimitiveString",
        "PrimitiveStringMultiline",
        "SAM3_Detect",
        "SaveImage",
        "SolidMask",
        "StringCompare",
        "StringConcatenate",
        "StringFormat",
        "StringTrim",
        "TextGenerateV2",
    }
)
TEXT_ROLES = frozenset({"status", "verdict", "automatic_region_margin"})
MASK_ROLES = frozenset({"mask", "protected"})
SAM_MODEL = "sam3.1_multiplex_fp16.safetensors"
QWEN_MODEL = "qwen3.5_08b_bf16_2fc06364.safetensors"
_ID = re.compile(r"^[a-zA-Z0-9_:-]{1,80}$")
_SHA = re.compile(r"^[a-f0-9]{64}$")
_FILE = re.compile(r"^[^/\\\x00-\x1f]{1,255}\.png$")
WORKER_FOLDER = "private-inpainter-region"

# The reviewed app-generated Stage A witness in tests/fixtures/app_native_stage_a.json
# defines the complete detector computation. Canonical traversal starts at the five
# sorted semantic roles and follows sorted input slots, so node names, presentation
# metadata, and the parent's output filename do not identify the computation.
_DETECTOR_SCHEMA_SHA256 = "744a7aa9e4609beb393addc3b366b581386d49c206677b649c9c0906f72c9157"
_MAX_GRAPH_BYTES = 128 * 1024
_MAX_ROLE_BYTES = 2 * 1024
_MAX_TEXT_BYTES = 4096
_PROTECT_POSITION = 60
_ATTRIBUTE_POSITION = 68


def _text(value: Any) -> bool:
    return isinstance(value, str) and "\x00" not in value and len(value.encode("utf-8")) <= _MAX_TEXT_BYTES


def _boolean(value: Any) -> bool:
    return type(value) is bool


def _threshold(value: Any) -> bool:
    return type(value) in (int, float) and 0 <= value <= 1


def _margin(value: Any) -> bool:
    return type(value) is int and 0 <= value <= 160


def _native_literal(value: Any) -> Any:
    # Dart native and JavaScript serialize integral doubles differently. Comfy
    # receives the same numeric value, which must not create a new dispatch identity.
    return int(value) if isinstance(value, float) and value.is_integer() else value


# Only these seven literal inputs are supplied by the app binder rather than
# fixed in the approved Stage A template. Numbers below are structural traversal
# positions, not Comfy node IDs. The app's seed/steps are Stage B inputs; expansion
# factors, manual-mask switch, model names and all expressions remain fixed.
_PARAMETERS: dict[int, tuple[str, str, Callable[[Any], bool]]] = {
    5: ("PrimitiveInt", "mask_margin", _margin),
    9: ("PrimitiveStringMultiline", "concept", lambda value: _text(value) and bool(value.strip())),
    21: ("PrimitiveBoolean", "strict", _boolean),
    28: ("PrimitiveFloat", "threshold", _threshold),
    53: ("PrimitiveStringMultiline", "include_also", _text),
    _PROTECT_POSITION: ("PrimitiveStringMultiline", "protect", _text),
    _ATTRIBUTE_POSITION: ("PrimitiveBoolean", "attribute_intent", _boolean),
}


class RegionWorkerError(RuntimeError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


def invalid(detail: str) -> RegionWorkerError:
    return RegionWorkerError("REGION_WORKER_CONTRACT", detail)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stable_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _bounded_json(value: str, limit: int) -> Any:
    if not isinstance(value, str) or len(value.encode("utf-8")) > limit:
        raise ValueError("JSON size")

    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = item
        return result

    return json.loads(value, object_pairs_hook=unique_pairs)


def _canonical_detector(
    graph: dict[str, Any], roles: dict[str, str], worker_id: str
) -> tuple[dict[str, Any], dict[str, str]]:
    """Authorize the whole output-reachable DAG before handing it to Comfy's native queue.

    All unassigned output roots are dropped, including the app's diagnostic box preview.
    The literal computation and every link (including its output socket) must match the
    reviewed schema. Only bounded app parameters and worker-owned paths are normalized.
    """
    ids: dict[str, str] = {}
    active: set[str] = set()
    schema: list[Any] = []
    native: dict[str, Any] = {}

    def visit(node_id: str) -> str:
        if node_id in active:
            raise invalid("cyclic region detector graph")
        if node_id in ids:
            return ids[node_id]
        index = len(ids)
        canonical_id = str(index)
        ids[node_id] = canonical_id
        schema.append(None)
        active.add(node_id)
        node = graph[node_id]
        kind = node["class_type"]
        schema_inputs: dict[str, Any] = {}
        native_inputs: dict[str, Any] = {}
        for key, value in sorted(node["inputs"].items()):
            # SaveImage prefixes in the app depend on its timestamped parent naming
            # graph. Replace the edge before tracing it; this drops that dependency.
            if (kind, key) == ("LoadImage", "image"):
                schema_inputs[key] = {"parameter": "source"}
                native_inputs[key] = f"{WORKER_FOLDER}/{worker_id}.png"
            elif (kind, key) == ("SaveImage", "filename_prefix"):
                schema_inputs[key] = {"parameter": "output"}
                native_inputs[key] = f"{WORKER_FOLDER}/{worker_id}-{roles[node_id]}"
            elif isinstance(value, list):
                link = [visit(value[0]), value[1]]
                schema_inputs[key] = native_inputs[key] = link
            elif index in _PARAMETERS and key == "value":
                expected_kind, name, check = _PARAMETERS[index]
                if kind != expected_kind or not check(value):
                    raise invalid(f"invalid detector parameter: {name}")
                schema_inputs[key] = {"parameter": name}
                native_inputs[key] = _native_literal(value)
            else:
                schema_inputs[key] = native_inputs[key] = _native_literal(value)
        active.remove(node_id)
        schema[index] = [kind, schema_inputs]
        native[canonical_id] = {"class_type": kind, "inputs": native_inputs}
        return canonical_id

    roots = {role: visit(node_id) for role, node_id in sorted((role, node_id) for node_id, role in roles.items())}
    actual = digest(stable_json({"nodes": schema, "roots": roots}))
    if actual != _DETECTOR_SCHEMA_SHA256:
        raise invalid("region graph does not match the approved native detector topology")
    return native, {node_id: role for role, node_id in roots.items()}


@dataclass(frozen=True)
class WorkerGraph:
    worker_id: str
    source_name: str
    source_sha256: str
    graph: dict[str, Any]
    roles: dict[str, str]

    @classmethod
    def parse(
        cls, graph_json: str, roles_json: str, source_name: str, source_sha256: str, worker_id: str
    ) -> WorkerGraph:
        try:
            if (
                not isinstance(worker_id, str)
                or str(UUID(worker_id)) != worker_id
                or not isinstance(source_sha256, str)
                or not _SHA.fullmatch(source_sha256)
            ):
                raise ValueError("identity")
            if (
                not isinstance(source_name, str)
                or not source_name.startswith("inpainter-launcher/")
                or not _FILE.fullmatch(source_name.split("/", 1)[1])
                or ".." in source_name
            ):
                raise ValueError("source path")
            graph, roles = _bounded_json(graph_json, _MAX_GRAPH_BYTES), _bounded_json(roles_json, _MAX_ROLE_BYTES)
        except (ValueError, TypeError, IndexError, RecursionError) as exc:
            raise invalid("invalid worker identity, source or graph JSON") from exc
        if not isinstance(graph, dict) or not 1 <= len(graph) <= 180 or not isinstance(roles, dict):
            raise invalid("invalid region graph size or output roles")
        if (
            not all(isinstance(value, str) for value in roles.values())
            or set(roles) - set(graph)
            or len(roles) != 5
            or set(roles.values()) != MASK_ROLES | TEXT_ROLES
        ):
            raise invalid("exact region output roles required")
        load_nodes = []
        save_nodes = []
        for node_id, node in graph.items():
            if not isinstance(node_id, str) or not _ID.fullmatch(node_id) or not isinstance(node, dict):
                raise invalid("invalid graph node")
            if set(node) - {"class_type", "inputs", "_meta"}:
                raise invalid("unexpected graph node fields")
            kind, inputs = node.get("class_type"), node.get("inputs")
            if not isinstance(kind, str) or kind not in NODE_TYPES or not isinstance(inputs, dict):
                raise invalid("unexpected node class or inputs")
            for value in inputs.values():
                if isinstance(value, list):
                    if (
                        len(value) != 2
                        or not isinstance(value[0], str)
                        or value[0] not in graph
                        or type(value[1]) is not int
                        or value[1] < 0
                    ):
                        raise invalid("invalid graph link")
                elif isinstance(value, float) and not math.isfinite(value):
                    raise invalid("nonfinite graph input")
                elif not isinstance(value, (str, int, float, bool)) and value is not None:
                    raise invalid("unexpected graph input value")
            if kind == "LoadImage":
                if inputs.get("image") != source_name:
                    raise invalid("source does not match the canonical input reference")
                load_nodes.append(node_id)
            elif kind == "CheckpointLoaderSimple" and inputs.get("ckpt_name") != SAM_MODEL:
                raise invalid("only the canonical SAM3 detector is permitted")
            elif kind == "CLIPLoader" and (inputs.get("clip_name") != QWEN_MODEL or inputs.get("type") != "qwen_image"):
                raise invalid("only the canonical Qwen verifier is permitted")
            elif kind == "TextGenerateV2":
                if (
                    type(inputs.get("max_length")) is not int
                    or not 1 <= inputs["max_length"] <= 32
                    or inputs.get("thinking") is not False
                    or inputs.get("sampling_mode") != "off"
                ):
                    raise invalid("unexpected verification generation settings")
            elif kind == "SaveImage":
                if roles.get(node_id) not in MASK_ROLES:
                    raise invalid("only declared region masks may be saved")
                save_nodes.append(node_id)
            if node_id in roles and kind != ("SaveImage" if roles[node_id] in MASK_ROLES else "PreviewAny"):
                raise invalid("invalid region output class")
        if len(load_nodes) != 1 or len(save_nodes) != 2:
            raise invalid("one source and two masks required")
        if (
            sum(node["class_type"] == "CheckpointLoaderSimple" for node in graph.values()) != 1
            or sum(node["class_type"] == "CLIPLoader" for node in graph.values()) != 1
        ):
            raise invalid("exact segmenter and verifier loaders required")

        try:
            native_graph, native_roles = _canonical_detector(graph, roles, worker_id)
        except (UnicodeError, RecursionError) as exc:
            raise invalid("invalid detector parameter encoding or graph depth") from exc
        return cls(worker_id, source_name, source_sha256, native_graph, native_roles)

    @property
    def fingerprint(self) -> str:
        return digest(
            stable_json(
                {
                    "source_name": self.source_name,
                    "source_sha256": self.source_sha256,
                    "graph": self.graph,
                    "roles": self.roles,
                }
            )
        )

    @property
    def protection_requested(self) -> bool:
        """Attribute intent also binds automatic face/hair protection, even with blank optional text."""
        protect = self.graph[str(_PROTECT_POSITION)]["inputs"]["value"]
        attribute = self.graph[str(_ATTRIBUTE_POSITION)]["inputs"]["value"]
        return bool(protect.strip()) or attribute
