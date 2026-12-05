"""Opt-in ComfyUI gallery packaging smoke, executed inside the candidate image."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from hashlib import sha256
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from PIL import features

ROOT = Path("/stable-diffusion")
EXTENSION = "comfy_output_gallery"
JS_NAME = "scoped-output-gallery.js"
CSS_NAME = "scoped-output-gallery.css"
GALLERY = "/api/output-gallery/assets"


def request(base: str, route: str) -> tuple[int, bytes]:
    try:
        with urlopen(f"{base}{route}", timeout=2) as reply:
            return reply.status, reply.read()
    except HTTPError as error:
        return error.code, error.read()


def verify_http(base: str) -> dict[str, object]:
    endpoint_status, _ = request(base, GALLERY)
    if endpoint_status != 401:
        raise RuntimeError(
            f"Enabled gallery must challenge anonymous access, got HTTP {endpoint_status}"
        )
    extensions_status, extension_body = request(base, "/extensions")
    js_path = f"/extensions/{EXTENSION}/{JS_NAME}"
    if extensions_status != 200 or js_path not in json.loads(extension_body):
        raise RuntimeError(
            "Native extension discovery did not announce the packaged gallery JavaScript"
        )
    digests = {}
    for filename in (JS_NAME, CSS_NAME):
        route = f"/extensions/{EXTENSION}/{filename}"
        status, content = request(base, route)
        expected = (ROOT / "custom_nodes" / EXTENSION / "web" / filename).read_bytes()
        if status != 200 or not expected or content != expected:
            raise RuntimeError(
                f"Native route {route} failed packaged-asset byte verification"
            )
        digests[filename] = sha256(content).hexdigest()
    return {"anonymous_status": endpoint_status, "packaged_web_sha256": digests}


def main() -> None:
    if not features.check("webp"):
        raise RuntimeError("Packaged Pillow cannot generate gallery WebP thumbnails")

    with tempfile.TemporaryDirectory(prefix="stock-output-gallery-") as tmp:
        workspace = Path(tmp)
        output = workspace / "output"
        user = workspace / "user"
        output.mkdir()
        user.mkdir()
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]

        if os.environ["COMFY_OUTPUT_GALLERY_ENABLED"] != "false":
            raise RuntimeError("The packaged gallery feature must default to false")
        gallery_env = {
            **os.environ,
            "COMFY_OUTPUT_GALLERY_ENABLED": "true",
            "COMFY_OUTPUT_GALLERY_OUTPUT_ROOT": str(output),
            "COMFY_OUTPUT_GALLERY_DATABASE_PATH": str(user / "gallery.sqlite"),
            "COMFY_OUTPUT_GALLERY_ISSUER": "https://keycloak.example.invalid/realms/staging",
            "COMFY_OUTPUT_GALLERY_JWKS_URI": (
                "https://keycloak.example.invalid/realms/staging/protocol/openid-connect/certs"
            ),
            "COMFY_OUTPUT_GALLERY_AUDIENCE": "comfy-gallery-smoke",
            "COMFY_OUTPUT_GALLERY_ROLE": "view-outputs",
        }
        command = [
            sys.executable,
            "-u",
            str(ROOT / "main.py"),
            "--cpu",
            "--offline",
            "--disable-api-nodes",
            "--disable-all-custom-nodes",
            "--whitelist-custom-nodes",
            EXTENSION,
            "--disable-assets",
            "--listen",
            "127.0.0.1",
            "--port",
            str(port),
            "--output-directory",
            str(output),
            "--user-directory",
            str(user),
            "--front-end-root",
            str(workspace),
        ]
        local = f"http://127.0.0.1:{port}"
        log_file = workspace / "startup.log"
        with log_file.open("wb") as log:
            process = subprocess.Popen(
                command, cwd=ROOT, env=gallery_env, stdout=log, stderr=subprocess.STDOUT
            )
        try:
            deadline = time.monotonic() + 35
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(
                        "Stock ComfyUI exited before the gallery became ready"
                    )
                try:
                    status, _ = request(local, "/system_stats")
                except (TimeoutError, URLError):
                    time.sleep(0.25)
                    continue
                if status == 200:
                    if not (user / "gallery.sqlite").is_file():
                        raise RuntimeError(
                            "The gallery catalog did not initialize inside the isolated user directory"
                        )
                    print(json.dumps(verify_http(local)))
                    return
                time.sleep(0.25)
            raise RuntimeError(
                "Timed out waiting for stock ComfyUI and the gallery API"
            )
        except RuntimeError as error:
            excerpt = log_file.read_text(encoding="utf-8", errors="replace")[-3500:]
            raise RuntimeError(f"{error}\n{excerpt}") from error
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)


if __name__ == "__main__":
    main()
