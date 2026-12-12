"""Exercise the deployed CPU candidate using only disposable image input."""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import time
import unittest
import zlib
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from uuid import UUID


BASE_URL = "http://127.0.0.1:7860"
SITE = Path("/opt/comfy-app-mode/site")
NODE = "FarDustOptionalReferenceImage"
NO_REFERENCE = "No reference"
HTTP = build_opener(ProxyHandler({}))


def request(path: str, data: dict | None = None) -> bytes:
    body = None if data is None else json.dumps(data).encode()
    headers = {} if body is None else {"Content-Type": "application/json"}
    with HTTP.open(Request(BASE_URL + path, body, headers), timeout=5) as response:
        return response.read()


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


@unittest.skipUnless(os.environ.get("COMFYUI_APP_MODE_CANDIDATE_CPU") == "1", "isolated CPU image only")
class AppModeCandidateTests(unittest.TestCase):
    def test_served_site_matches_packaged_assets(self):
        html = request("/")
        self.assertEqual(hashlib.sha256(html).digest(), hashlib.sha256((SITE / "index.html").read_bytes()).digest())
        match = re.search(r'(?:src|href)="(?:\.|/)?/?(assets/[^"]+\.js)"', html.decode())
        self.assertIsNotNone(match, "published HTML must reference a bundled JS asset")
        assert match is not None
        relative = urlsplit(match[1]).path
        asset = SITE / relative
        self.assertEqual(hashlib.sha256(request("/" + relative)).digest(), hashlib.sha256(asset.read_bytes()).digest())

    def test_core_registration_exports_the_optional_picker_and_consumer(self):
        schema = json.loads(request(f"/object_info/{NODE}"))[NODE]
        self.assertEqual(schema["python_module"], "custom_nodes.fardust_optional_reference_image")
        kind, combo = schema["input"]["required"]["image"]
        self.assertEqual(kind, "COMBO")
        self.assertIs(combo["image_upload"], True)
        self.assertEqual(combo["default"], NO_REFERENCE)
        self.assertEqual(combo["image_upload_empty_value"], NO_REFERENCE)
        self.assertEqual(combo["options"][0], NO_REFERENCE)
        self.assertEqual(schema["output"], ["IMAGE", "BOOLEAN"])
        consumer = json.loads(request("/object_info/ReferenceMultiLatent"))["ReferenceMultiLatent"]
        self.assertEqual(consumer["input"]["required"]["positive"][0], "CONDITIONING")
        self.assertEqual(consumer["input"]["optional"]["images"][1]["template"]["prefix"], "image")
        self.assertEqual(consumer["output"], ["CONDITIONING", "CONDITIONING", "LATENT"])

    def test_native_queue_distinguishes_absence_from_black_and_invalid_references(self):
        input_dir = Path("/tmp/comfy-input")
        input_dir.mkdir(parents=True, exist_ok=True)
        png = b"\x89PNG\r\n\x1a\n" + b"".join((
            png_chunk(b"IHDR", struct.pack(">2I5B", 1, 1, 8, 2, 0, 0, 0)),
            png_chunk(b"IDAT", zlib.compress(b"\0\0\0\0")),
            png_chunk(b"IEND", b""),
        ))
        (input_dir / "cpu-synthetic-black.png").write_bytes(png)
        (input_dir / "cpu-synthetic-corrupt.png").write_bytes(b"invalid image fixture bytes")
        try:
            self.check_prompt({"image": NO_REFERENCE}, False)
            self.check_prompt({"image": "cpu-synthetic-black.png"}, True)
            self.check_prompt({"image": "cpu-synthetic-corrupt.png"}, None)
            for args in ({}, {"image": "nonexistent-reference.png"}):
                with self.subTest(args=args):
                    with self.assertRaises(HTTPError) as rejection:
                        self.check_prompt(args, False)
                    with rejection.exception as error:
                        self.assertEqual(error.code, 400)
                        self.assertIn("1258", json.load(error)["node_errors"])
        finally:
            (input_dir / "cpu-synthetic-black.png").unlink()
            (input_dir / "cpu-synthetic-corrupt.png").unlink()

    def check_prompt(self, args: dict, expected: bool | None) -> None:
        prompt = {
            "1258": {"class_type": NODE, "inputs": args},
            "1": {"class_type": "PreviewAny", "inputs": {"source": ["1258", 1]}},
        }
        if expected:
            prompt["2"] = {
                "class_type": "SaveImage",
                "inputs": {"images": ["1258", 0], "filename_prefix": "cpu-synthetic"}
            }
        receipt = json.loads(request("/prompt", {"prompt": prompt}))
        prompt_id = str(UUID(receipt["prompt_id"]))
        self.assertEqual(receipt["node_errors"], {})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            history = json.loads(request(f"/history/{prompt_id}"))
            if prompt_id in history:
                result = history[prompt_id]
                if expected is None:
                    self.assertEqual(result["status"]["status_str"], "error")
                    self.assertNotIn("1", result["outputs"])
                    [failure] = [
                        message for kind, message in result["status"]["messages"]
                        if kind == "execution_error"
                    ]
                    self.assertEqual(failure["node_id"], "1258")
                    self.assertEqual(failure["node_type"], NODE)
                    return
                self.assertEqual(result["status"]["status_str"], "success")
                self.assertIs(result["status"]["completed"], True)
                self.assertEqual(result["outputs"]["1"]["text"], [str(expected)])
                if expected:
                    self.assertEqual(len(result["outputs"]["2"]["images"]), 1)
                return
            time.sleep(0.15)
        self.fail("The native reference prompt did not reach terminal history")


if __name__ == "__main__":
    unittest.main(verbosity=2)
