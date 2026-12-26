"""Private worker graph contract. Never accepts arbitrary Comfy graph execution."""

from __future__ import annotations

import hashlib
import json
import math
import re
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
            if str(UUID(worker_id)) != worker_id or not _SHA.fullmatch(source_sha256):
                raise ValueError("identity")
            if (
                not source_name.startswith("inpainter-launcher/")
                or not _FILE.fullmatch(source_name.split("/", 1)[1])
                or ".." in source_name
            ):
                raise ValueError("source path")
            graph, roles = json.loads(graph_json), json.loads(roles_json)
        except (ValueError, TypeError, IndexError) as exc:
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

        def dependencies(node_id: str) -> set[str]:
            selected: set[str] = set()
            stack = [node_id]
            while stack:
                current = stack.pop()
                if current in selected:
                    continue
                selected.add(current)
                stack.extend(value[0] for value in graph[current]["inputs"].values() if isinstance(value, list))
            return {graph[current]["class_type"] for current in selected}

        for node_id, role in roles.items():
            required = (
                {"SAM3_Detect", "TextGenerateV2"}
                if role == "mask"
                else {"SAM3_Detect"}
                if role == "protected"
                else {"TextGenerateV2"}
                if role in {"status", "verdict"}
                else set()
            )
            if not required <= dependencies(node_id):
                raise invalid("region output lost its required native detection dependencies")
        for node_id in load_nodes:
            graph[node_id]["inputs"]["image"] = f"{WORKER_FOLDER}/{worker_id}.png"
        for node_id in save_nodes:
            graph[node_id]["inputs"]["filename_prefix"] = f"{WORKER_FOLDER}/{worker_id}-{roles[node_id]}"
        # Remove now-unused parent filename-prefix nodes. They contain a different timestamp on app recovery;
        # the native worker identity is stable and its output path was rewritten above.
        reachable: set[str] = set()

        def visit(node_id: str) -> None:
            if node_id in reachable:
                return
            reachable.add(node_id)
            for value in graph[node_id]["inputs"].values():
                if isinstance(value, list):
                    visit(value[0])

        for node_id, node in graph.items():
            if node["class_type"] in {"PreviewAny", "SaveImage"}:
                visit(node_id)
        graph = {node_id: node for node_id, node in graph.items() if node_id in reachable}
        return cls(worker_id, source_name, source_sha256, graph, roles)

    @property
    def fingerprint(self) -> str:
        return digest(stable_json({"source_sha256": self.source_sha256, "graph": self.graph, "roles": self.roles}))
