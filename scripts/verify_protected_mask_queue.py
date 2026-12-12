# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Probe the exact CPU or CUDA loader through its isolated ComfyUI queue."""

from __future__ import annotations

import json
import os
import time
from http.client import RemoteDisconnected
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import UUID

BASE_URL = "http://127.0.0.1:7860"
NODE_ID = "FarDustProtectedMaskHasPixels"
HTTP = build_opener(ProxyHandler({}))


def request_bytes(path: str, body: dict | None = None) -> bytes:
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {} if data is None else {"Content-Type": "application/json"}
    with HTTP.open(Request(BASE_URL + path, data=data, headers=headers), timeout=5) as response:
        return response.read()


def request(path: str, body: dict | None = None) -> dict:
    return json.loads(request_bytes(path, body))


def until_ready() -> dict:
    deadline = time.monotonic() + 90
    while True:
        try:
            return request("/system_stats")
        except (URLError, RemoteDisconnected):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)


def verify_schema() -> str:
    schema = request(f"/object_info/{NODE_ID}")[NODE_ID]
    required = schema["input"]["required"]
    if set(required) != {"mask"} or required["mask"][0] != "MASK":
        raise RuntimeError("Mounted extension does not expose its exact required MASK input")
    if schema["output"] != ["BOOLEAN"] or schema["output_name"] != ["has_pixels"]:
        raise RuntimeError("Mounted extension does not expose its exact BOOLEAN output")
    if schema["python_module"] != "custom_nodes.fardust_protected_mask":
        raise RuntimeError("Predicate did not load from the expected mounted package")
    return schema["python_module"]


def verify_manager(expected_version: str = "V4.5") -> str:
    version = request_bytes("/api/v2/manager/version").decode("utf-8").strip()
    if version != expected_version:
        raise RuntimeError(f"Disposable Manager did not expose the expected {expected_version} API")
    csrf = request("/api/features")["extension"]["manager"]["supports_csrf_post"]
    if csrf is not True:
        raise RuntimeError("Disposable Manager did not expose a true CSRF POST capability")
    return version


def graph(variant: str) -> dict:
    mask_value = 0.25 if variant == "fractional" else 0.0
    prompt = {
        "1": {"class_type": "SolidMask", "inputs": {"value": mask_value, "height": 2, "width": 2}},
        "4": {"class_type": NODE_ID, "inputs": {"mask": ["1", 0]}},
        "5": {"class_type": "PreviewAny", "inputs": {"source": ["4", 0]}},
    }
    if variant == "pixel":
        prompt["2"] = {"class_type": "SolidMask", "inputs": {"value": 1.0, "height": 1, "width": 1}}
        prompt["3"] = {
            "class_type": "MaskComposite",
            "inputs": {"destination": ["1", 0], "source": ["2", 0], "x": 1, "y": 1, "operation": "add"},
        }
        prompt["4"]["inputs"]["mask"] = ["3", 0]
    return prompt


def run_case(variant: str, expected_value: bool | None) -> dict:
    admission = request("/prompt", {"prompt": graph(variant)})
    prompt_id = str(UUID(admission["prompt_id"]))
    if admission["node_errors"]:
        raise RuntimeError(f"{variant} had admission node errors")
    deadline = time.monotonic() + 25
    while not (history := request(f"/history/{prompt_id}")):
        if time.monotonic() >= deadline:
            raise RuntimeError(f"{variant} timed out before terminal history")
        time.sleep(0.15)
    result = history[prompt_id]
    status = result["status"]
    if expected_value is not None:
        if status["status_str"] != "success" or status["completed"] is not True:
            raise RuntimeError(f"{variant} did not complete successfully")
        if result["outputs"]["5"]["text"] != [str(expected_value)]:
            raise RuntimeError(f"{variant} produced the wrong Boolean")
    else:
        if status["status_str"] != "error" or status["completed"] is not False or "5" in result["outputs"]:
            raise RuntimeError("Fractional mask did not lock out the output node")
        failures = [event for label, event in status["messages"] if label == "execution_error"]
        [error] = failures
        if error["node_id"] != "4" or error["node_type"] != NODE_ID:
            raise RuntimeError("Fractional mask failed at the wrong node")
        if not error["exception_type"].endswith(".ProtectedMaskInputError"):
            raise RuntimeError("Fractional mask failed without the node's typed error")
    return {
        "case": variant, "prompt_id": prompt_id, "status": status["status_str"],
        "value": expected_value,
        "error": "ProtectedMaskInputError" if expected_value is None else None,
    }


def main() -> None:
    device = os.environ["COMFYUI_PROTECTED_MASK_TEST_DEVICE"]
    if device not in ("cpu", "cuda"):
        raise RuntimeError("COMFYUI_PROTECTED_MASK_TEST_DEVICE must be cpu or cuda")
    stats = until_ready()
    if stats["devices"][0]["type"] != device:
        raise RuntimeError("ComfyUI did not start on the requested device")
    system = stats["system"]
    expected_core = os.environ.get("COMFYUI_PROTECTED_MASK_CORE", "0.47.0")
    expected_manager = os.environ.get("COMFYUI_PROTECTED_MASK_MANAGER", "V4.5")
    if system["comfyui_version"] != expected_core or system["pytorch_version"] != "2.10.0+cu128":
        raise RuntimeError("Native loader uses an unexpected ComfyUI or PyTorch version")
    flags = set(system["argv"])
    if "--enable-manager" not in flags or "--disable-all-custom-nodes" not in flags:
        raise RuntimeError("Native loader lacks its Manager and node allowlist settings")
    if device == "cuda" and "--gpu-only" not in flags:
        raise RuntimeError("CUDA fixture does not exercise the deployment device policy")
    queue = request("/queue")
    if queue["queue_running"] or queue["queue_pending"]:
        raise RuntimeError("Disposable queue is not empty")
    loader_module = verify_schema()
    manager_version = verify_manager(expected_manager)
    cases = [run_case("empty", False), run_case("pixel", True), run_case("fractional", None)]
    queue = request("/queue")
    if queue["queue_running"] or queue["queue_pending"]:
        raise RuntimeError("Disposable queue did not return to idle")
    print(json.dumps({
        "device": device, "mounted_node": NODE_ID, "loader_module": loader_module,
        "comfy_version": system["comfyui_version"], "torch_version": system["pytorch_version"],
        "manager_version": manager_version, "manager_csrf_post": True, "cases": cases,
    }))


if __name__ == "__main__":
    main()
