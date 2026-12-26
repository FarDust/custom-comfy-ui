# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "httpx>=0.28",
#   "pydantic>=2.9",
#   "pydantic-settings>=2.6",
#   "rich>=13.9",
#   "typer>=0.15",
# ]
# ///
"""Verify a built ComfyUI candidate image without GPU, models, or registry push.

Checks interpreter floor (>=3.12), pinned PyTorch CUDA 12.8 wheel family, pinned
ComfyUI commit, preserved model/custom_nodes paths, and live CPU HTTP startup on
the default entrypoint port (7860) with an isolated custom node mounted at
/data/config/comfy/custom_nodes.
The mounted node imports the ComfyUI-Manager dependencies that the base runtime
does not guarantee, so their absence also fails startup verification.
Verify Manager frontend compatibility, native nodes and a pinned mounted WanVideoWrapper without model weights.
As decided in docs/adr/comfyui_python312_cuda128_image_adr.md
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import time
import uuid
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Annotated, Final, Literal
from zipfile import BadZipFile, ZipFile

import httpx
import typer
from pydantic import BaseModel, Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from rich.console import Console

EXPECTED_COMFYUI_COMMIT: Final = "96489a738aa2b10cf8505d63348543d5d9e0595a"
EXPECTED_COMFYUI_VERSION: Final = "0.48.0"
EXPECTED_MANAGER_VERSION: Final = "V4.6"
LEGACY_MANAGER_PING_PATH: Final = "/smoke_legacy_manager/ping"
WAN_REGISTRY_VERSION: Final = "1.4.7"
WAN_ARCHIVE_SHA256: Final = "50ccbf1d3cc63367c65193603b66b42d8ea74496834a2f9d8fdbbd333ef27fa6"
WAN_ARCHIVE_BYTES: Final = 19_114_232
WAN_ARCHIVE_URL: Final = (
    f"https://cdn.comfy.org/kijai/ComfyUI-WanVideoWrapper/{WAN_REGISTRY_VERSION}/node.zip"
)
WAN_REQUIRED_NODE_IDS: Final = (
    "WanVideoDecode", "WanVideoSampler", "WanVideoModelLoader", "WanVideoImageResizeToClosest", "WanVideoTeaCache",
)
EXPECTED_TORCH_PREFIX: Final = "2.10.0+cu128"
EXPECTED_TORCHVISION_PREFIX: Final = "0.25.0+cu128"
EXPECTED_TORCHAUDIO_PREFIX: Final = "2.10.0+cu128"
EXPECTED_CUDA: Final = "12.8"
EXPECTED_UV_VERSION: Final = "0.12.5"
CONTAINER_DEFAULT_PORT: Final = 7860
HAYDEN_NODE_NAME: Final = "comfyui-model-manager"
HAYDEN_WEB_ASSET: Final = "index-lW3bMtiI.js"
HAYDEN_BUNDLE_PROJECT: Final = Path(__file__).resolve().parents[1] / "tools" / "hayden-bundle"
GALLERY_ASSET_LIST: Final = "/api/output-gallery/assets"
GALLERY_SCRIPT_PATH: Final = "/extensions/comfy_output_gallery/scoped-output-gallery.js"
FUN_CONTROL_NODE_ID: Final = "ZImageFunControlnet"
FUN_CONTROL_INPUT_TYPES: Final = {"image": "IMAGE", "inpaint_image": "IMAGE", "mask": "MASK"}
REQUIRED_NATIVE_NODE_INPUTS: Final = {
    "LoadDA3Model": ("model_name", "weight_dtype"),
    "DA3Inference": ("da3_model", "image", "resolution"),
    "DA3Render": ("da3_geometry",),
    "TextEncodeQwenImage21": ("clip", "prompt", "negative_prompt"),
    "QwenImage21Cache": ("model", "device", "dtype"),
    "TextGenerateV2": ("clip", "prompt", "max_length"),
    "SaveImageAdvanced": ("images", "filename_prefix", "format"),
    "ModelPatchLoader": ("name",),
    FUN_CONTROL_NODE_ID: ("model", "model_patch", "vae", "strength"),
}
PRIVATE_REGION_WORKER_INPUTS: Final = {
    "FarDustPrivateAutomaticRegion": ("graph_json", "roles_json", "source_name", "source_sha256", "worker_id"),
}

SMOKE_NODE_SOURCE: Final = """\
import chardet
import git
import github
import nio
import toml
from aiohttp import web
from server import PromptServer

@PromptServer.instance.routes.get("/smoke_custom_node/ping")
async def _smoke_ping(request):
    return web.json_response({"ok": True, "source": "mounted-custom-node"})

NODE_CLASS_MAPPINGS = {}
"""


class SmokeSettings(BaseSettings):
    verify_app_mode_dark: bool = False
    model_config = SettingsConfigDict(env_prefix="COMFYUI_SMOKE_")

    startup_timeout_s: float = Field(default=90.0, gt=0)
    poll_interval_s: float = Field(default=1.0, gt=0)
    command_timeout_s: float = Field(default=120.0, gt=0)


class SystemInfo(BaseModel):
    python_version: str
    pytorch_version: str
    comfyui_version: str


class SystemStats(BaseModel):
    system: SystemInfo


class NativeNodeInputs(BaseModel):
    required: dict[str, object]
    optional: dict[str, list[object]] = Field(default_factory=dict)


class NativeNodeInfo(BaseModel):
    name: str
    input: NativeNodeInputs


SystemStats.model_rebuild()


app = typer.Typer(add_completion=False, pretty_exceptions_show_locals=False)
console = Console(stderr=True)


def parse_python_version_tuple(version_str: str) -> tuple[int, int]:
    match = re.match(r"^\s*(\d+)\.(\d+)", version_str)
    if not match:
        raise ValueError(f"Unparseable python_version: {version_str!r}")
    return int(match.group(1)), int(match.group(2))


def parse_published_host_port(docker_port_output: str) -> int:
    for line in docker_port_output.splitlines():
        line = line.strip()
        if not line:
            continue
        match = re.search(r":(\d+)$", line)
        if match:
            return int(match.group(1))
    raise RuntimeError(f"Unable to parse host port from `docker port` output: {docker_port_output!r}")


def _run(cmd: list[str], *, check: bool = True, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, text=True, capture_output=True, check=False, timeout=timeout)
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (rc={proc.returncode}): {' '.join(cmd)}\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
    return proc


def verify_static_runtime(image: str, timeout: float = 120.0) -> dict[str, str]:
    """Run static interpreter, package, commit, and path assertions inside the image."""
    probe = (
        "import json, pathlib, subprocess, sys, torch, torchvision, torchaudio, aiohttp; "
        "assert sys.version_info >= (3, 12), sys.version; "
        f"assert torch.__version__ == '{EXPECTED_TORCH_PREFIX}', torch.__version__; "
        f"assert torch.version.cuda == '{EXPECTED_CUDA}', torch.version.cuda; "
        f"assert torchvision.__version__ == '{EXPECTED_TORCHVISION_PREFIX}', torchvision.__version__; "
        f"assert torchaudio.__version__ == '{EXPECTED_TORCHAUDIO_PREFIX}', torchaudio.__version__; "
        "head = subprocess.check_output(['git', '-C', '/stable-diffusion', 'rev-parse', 'HEAD'], text=True).strip(); "
        f"assert head == '{EXPECTED_COMFYUI_COMMIT}', head; "
        "yaml_text = pathlib.Path('/stable-diffusion/extra_model_paths.yaml').read_text(encoding='utf-8'); "
        "assert 'base_path: /data' in yaml_text and 'custom_nodes: config/comfy/custom_nodes' in yaml_text; "
        "assert pathlib.Path('/stable-diffusion/custom_nodes').is_dir(); "
        "assert not pathlib.Path('/stable-diffusion/custom_nodes/comfyui-model-manager').exists(); "
        "from importlib.metadata import version; assert version('markdownify') == '1.2.4'; "
        "assert pathlib.Path('/usr/local/lib/libcuda.so').is_file(); "
        "uv_cli = subprocess.check_output(['uv', '--version'], text=True).split()[1]; "
        "uv_module = subprocess.check_output([sys.executable, '-m', 'uv', '--version'], text=True).split()[1]; "
        f"assert uv_cli == uv_module == '{EXPECTED_UV_VERSION}', (uv_cli, uv_module); "
        "print(json.dumps({'python': sys.version.split()[0], 'torch': torch.__version__, "
        "'cuda': torch.version.cuda, 'torchvision': torchvision.__version__, "
        "'torchaudio': torchaudio.__version__, 'aiohttp': aiohttp.__version__, 'uv': uv_module, "
        "'comfyui_head': head}))"
    )
    proc = _run(["docker", "run", "--rm", "--entrypoint", "python", image, "-c", probe], timeout=timeout)
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _container_logs(container: str, timeout: float) -> str:
    logs = _run(["docker", "logs", container], check=False, timeout=timeout)
    return f"stdout:\n{logs.stdout}\nstderr:\n{logs.stderr}"


def verify_native_node_schemas(client: httpx.Client, base_url: str) -> list[str]:
    """Confirm the live API has the core schemas used by both native workflows."""
    return verify_registered_node_schemas(client, base_url, REQUIRED_NATIVE_NODE_INPUTS)


def verify_registered_node_schemas(
    client: httpx.Client, base_url: str, node_inputs: dict[str, tuple[str, ...]]
) -> list[str]:
    for node_id, required_inputs in node_inputs.items():
        try:
            response = client.get(f"{base_url}/object_info/{node_id}")
        except httpx.RequestError as error:
            raise RuntimeError(f"Node {node_id} schema request failed ({type(error).__name__}): {error}") from error
        if response.status_code != 200:
            raise RuntimeError(f"Node {node_id} schema returned HTTP {response.status_code}")
        try:
            raw = response.json()
        except ValueError as error:
            raise RuntimeError(f"Node {node_id} schema returned invalid JSON") from error
        if not isinstance(raw, dict) or node_id not in raw:
            raise RuntimeError(f"Required node {node_id} was not registered")
        try:
            schema = NativeNodeInfo.model_validate(raw[node_id])
        except ValidationError as error:
            raise RuntimeError(f"Node {node_id} schema is invalid") from error
        missing_inputs = sorted(set(required_inputs) - schema.input.required.keys())
        if schema.name != node_id or missing_inputs:
            raise RuntimeError(f"Node {node_id} schema name or required inputs mismatch: {missing_inputs}")
        if node_id == FUN_CONTROL_NODE_ID:
            for socket, expected_type in FUN_CONTROL_INPUT_TYPES.items():
                socket_schema = schema.input.optional.get(socket)
                if not socket_schema or socket_schema[0] != expected_type:
                    raise RuntimeError(f"Node {node_id} requires optional socket {socket} of type {expected_type}")
    return list(node_inputs)


class ManagerFeatures(BaseModel):
    supports_csrf_post: bool = Field(strict=True)


class ExtensionFeatures(BaseModel):
    manager: ManagerFeatures


class ServerFeatures(BaseModel):
    extension: ExtensionFeatures


def verify_manager_api(client: httpx.Client, base_url: str) -> str:
    version = client.get(f"{base_url}/api/v2/manager/version")
    if version.status_code != 200 or version.text.strip() != EXPECTED_MANAGER_VERSION:
        raise RuntimeError(
            f"Expected Manager {EXPECTED_MANAGER_VERSION} on /api/v2/manager/version, "
            f"got HTTP {version.status_code}: {version.text}"
        )

    features = client.get(f"{base_url}/api/features")
    if features.status_code != 200:
        raise RuntimeError(f"Manager frontend capability check returned HTTP {features.status_code}")
    try:
        supports_post = ServerFeatures.model_validate_json(features.content).extension.manager.supports_csrf_post
    except ValidationError as error:
        raise RuntimeError("Missing or malformed Manager frontend capability supports_csrf_post") from error
    if not supports_post:
        raise RuntimeError("Manager frontend capability supports_csrf_post is disabled")

    legacy = client.get(f"{base_url}{LEGACY_MANAGER_PING_PATH}")
    if legacy.status_code != 404:
        raise RuntimeError(f"Mounted legacy Manager fixture must be skipped, got HTTP {legacy.status_code}")
    return version.text.strip()


class HaydenTaskList(BaseModel):
    success: Literal[True]
    data: list[dict[str, object]]


def prepare_hayden_fixture(destination: Path, timeout: float) -> None:
    _run(
        ["uv", "run", "--project", str(HAYDEN_BUNDLE_PROJECT), "--locked", "hayden-bundle", str(destination)],
        timeout=timeout,
    )
    # The tested addon lives on the existing read-only /data smoke mount.
    (destination / "downloads").mkdir()


def verify_hayden_api(client: httpx.Client, base_url: str) -> None:
    tasks = client.get(f"{base_url}/model-manager/download/task")
    if tasks.status_code != 200:
        raise RuntimeError(f"Mounted Hayden task route returned HTTP {tasks.status_code}")
    try:
        initial_tasks = HaydenTaskList.model_validate_json(tasks.content)
    except ValidationError as error:
        raise RuntimeError("Mounted Hayden task route returned malformed JSON") from error
    if initial_tasks.data:
        raise RuntimeError("Mounted Hayden smoke fixture unexpectedly contains persisted tasks")
    asset = client.get(f"{base_url}/extensions/{HAYDEN_NODE_NAME}/{HAYDEN_WEB_ASSET}")
    if asset.status_code != 200 or "javascript" not in asset.headers.get("content-type", ""):
        raise RuntimeError(f"Mounted Hayden frontend asset unavailable: HTTP {asset.status_code}")


def verify_gallery_default_dark(client: httpx.Client, base_url: str) -> None:
    assets = client.get(f"{base_url}{GALLERY_ASSET_LIST}")
    if assets.status_code != 404:
        raise RuntimeError(f"Default image must hide the gallery endpoint, got HTTP {assets.status_code}")
    extensions = client.get(f"{base_url}/extensions")
    if extensions.status_code != 200:
        raise RuntimeError(f"ComfyUI extension listing failed with HTTP {extensions.status_code}")
    script_paths = extensions.json()
    if not isinstance(script_paths, list) or GALLERY_SCRIPT_PATH in script_paths:
        raise RuntimeError("Default image must omit the gallery from the native extension listing")


def verify_app_mode_default_dark(client: httpx.Client, base_url: str) -> None:
    for node_id in ("FarDustOptionalReferenceImage", "FarDustProtectedMaskHasPixels"):
        response = client.get(f"{base_url}/object_info/{node_id}")
        if response.status_code != 200:
            raise RuntimeError(f"Default App Mode discovery check for {node_id} got HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError as error:
            raise RuntimeError(f"Default App Mode discovery check for {node_id} returned invalid JSON") from error
        if data != {}:
            raise RuntimeError(f"Default image must leave App Mode node {node_id} disabled")


def verify_gallery_packaging(image: str, timeout: float) -> dict[str, object]:
    probe = (
        Path(__file__).resolve().parents[1]
        / "tools" / "output-gallery" / "tests" / "stock_comfy_probe.py"
    )
    proc = _run(
        [
            "docker", "run", "--rm", "--network", "none", "--entrypoint", "python",
            "--mount", f"type=bind,src={probe},dst=/tmp/stock_comfy_probe.py,readonly",
            "--mount", "type=volume,dst=/gallery-smoke-catalog",
            image, "/tmp/stock_comfy_probe.py",
        ],
        timeout=timeout,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def prepare_wan_fixture(destination: Path) -> None:
    archive_bytes = bytearray()
    try:
        with httpx.stream("GET", WAN_ARCHIVE_URL, timeout=30.0, follow_redirects=True) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                if len(archive_bytes) + len(chunk) > WAN_ARCHIVE_BYTES:
                    raise RuntimeError("WanVideoWrapper Registry archive exceeded its expected size")
                archive_bytes.extend(chunk)
    except httpx.HTTPError as error:
        raise RuntimeError(
            f"WanVideoWrapper Registry download failed for version {WAN_REGISTRY_VERSION}: {error}"
        ) from error
    if len(archive_bytes) != WAN_ARCHIVE_BYTES or sha256(archive_bytes).hexdigest() != WAN_ARCHIVE_SHA256:
        raise RuntimeError("WanVideoWrapper Registry archive does not match the pinned digest")

    try:
        with ZipFile(BytesIO(archive_bytes)) as snapshot:
            if "__init__.py" not in snapshot.namelist():
                raise RuntimeError("WanVideoWrapper Registry archive lacks its entry point")
            snapshot.extractall(destination)
    except BadZipFile as error:
        raise RuntimeError("WanVideoWrapper Registry archive is not a valid ZIP") from error


def verify_cpu_http_startup(image: str, cfg: SmokeSettings) -> dict[str, object]:
    """Start the candidate on its default port (7860) in --cpu mode and verify HTTP endpoints."""
    with tempfile.TemporaryDirectory(prefix="comfyui-smoke-") as tmp:
        root = Path(tmp)
        custom_nodes = root / "data" / "config" / "comfy" / "custom_nodes" / "smoke_node"
        custom_nodes.mkdir(parents=True)
        (custom_nodes / "__init__.py").write_text(SMOKE_NODE_SOURCE, encoding="utf-8", newline="\n")

        legacy_manager = custom_nodes.with_name("comfyui-manager")
        legacy_manager.mkdir()
        (legacy_manager / "__init__.py").write_text(
            SMOKE_NODE_SOURCE.replace("/smoke_custom_node/ping", LEGACY_MANAGER_PING_PATH),
            encoding="utf-8",
            newline="\n",
        )

        prepare_hayden_fixture(custom_nodes.with_name(HAYDEN_NODE_NAME), cfg.command_timeout_s)
        prepare_wan_fixture(custom_nodes.with_name("ComfyUI-WanVideoWrapper"))

        container_name = f"comfyui-smoke-{uuid.uuid4().hex[:12]}"
        launched = False
        primary_error: Exception | None = None
        result: dict[str, object] | None = None
        try:
            launched = True
            _run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    container_name,
                    "-e",
                    "PYTHONDONTWRITEBYTECODE=1",
                    "-p",
                    f"127.0.0.1:0:{CONTAINER_DEFAULT_PORT}",
                    "-v",
                    f"{root / 'data'}:/data:ro",
                    "--tmpfs",
                    "/stable-diffusion/user",
                    image,
                    "--cpu",
                ],
                timeout=cfg.command_timeout_s,
            )
            port_proc = _run(
                ["docker", "port", container_name, f"{CONTAINER_DEFAULT_PORT}/tcp"],
                timeout=cfg.command_timeout_s,
            )
            host_port = parse_published_host_port(port_proc.stdout)
            base_url = f"http://127.0.0.1:{host_port}"

            deadline = time.monotonic() + cfg.startup_timeout_s
            last_error = "not started"
            with httpx.Client(timeout=5.0, trust_env=False) as client:
                while time.monotonic() < deadline:
                    state = _run(
                        ["docker", "inspect", "-f", "{{.State.Running}}", container_name],
                        check=False,
                        timeout=cfg.command_timeout_s,
                    ).stdout.strip()
                    if state != "true":
                        raise RuntimeError(
                            f"Candidate container exited before readiness:\n"
                            f"{_container_logs(container_name, cfg.command_timeout_s)}"
                        )
                    try:
                        resp = client.get(f"{base_url}/system_stats")
                        if resp.status_code == 200:
                            stats = SystemStats.model_validate(resp.json())
                            ping = client.get(f"{base_url}/smoke_custom_node/ping")
                            if ping.status_code != 200:
                                raise RuntimeError(
                                    f"Mounted custom node route failed: status={ping.status_code} "
                                    f"body={ping.text}\n{_container_logs(container_name, cfg.command_timeout_s)}"
                                )
                            ping_body = ping.json()
                            if ping_body.get("ok") is not True:
                                raise RuntimeError(
                                    f"Unexpected custom node payload: {ping_body}\n"
                                    f"{_container_logs(container_name, cfg.command_timeout_s)}"
                                )
                            if parse_python_version_tuple(stats.system.python_version) < (3, 12):
                                raise RuntimeError(
                                    f"Expected Python >=3.12 in /system_stats, got {stats.system.python_version}"
                                )
                            if stats.system.pytorch_version != EXPECTED_TORCH_PREFIX:
                                raise RuntimeError(
                                    f"Expected PyTorch {EXPECTED_TORCH_PREFIX} in /system_stats, "
                                    f"got {stats.system.pytorch_version}"
                                )
                            if stats.system.comfyui_version != EXPECTED_COMFYUI_VERSION:
                                raise RuntimeError(
                                    f"Expected ComfyUI {EXPECTED_COMFYUI_VERSION}, got {stats.system.comfyui_version}"
                                )
                            try:
                                manager_version = verify_manager_api(client, base_url)
                                native_nodes = verify_native_node_schemas(client, base_url)
                                verify_hayden_api(client, base_url)
                                verify_gallery_default_dark(client, base_url)
                                if cfg.verify_app_mode_dark:
                                    verify_app_mode_default_dark(client, base_url)
                                    native_nodes.extend(verify_registered_node_schemas(client, base_url, PRIVATE_REGION_WORKER_INPUTS))
                                wan_nodes = verify_registered_node_schemas(
                                    client, base_url, dict.fromkeys(WAN_REQUIRED_NODE_IDS, ())
                                )
                            except RuntimeError as error:
                                try:
                                    logs = _container_logs(container_name, cfg.command_timeout_s)
                                except (OSError, subprocess.SubprocessError) as log_error:
                                    logs = f"Container logs unavailable ({type(log_error).__name__}): {log_error}"
                                raise RuntimeError(f"{error}\n{logs}") from error
                            result = {
                                "host_port": host_port,
                                "container_port": CONTAINER_DEFAULT_PORT,
                                "system_stats": stats.model_dump(),
                                "mounted_custom_node_ping": ping_body,
                                "native_nodes": native_nodes,
                                "manager_version": manager_version,
                                "hayden_frontend_asset": HAYDEN_WEB_ASSET,
                                "wan_nodes": wan_nodes,
                            }
                            break
                        last_error = f"HTTP {resp.status_code}"
                    except httpx.HTTPError as exc:
                        last_error = f"{type(exc).__name__}: {exc}"
                    time.sleep(cfg.poll_interval_s)
            if result is None:
                raise RuntimeError(
                    f"Timed out after {cfg.startup_timeout_s}s waiting for /system_stats ({last_error})\n"
                    f"{_container_logs(container_name, cfg.command_timeout_s)}"
                )
        except Exception as exc:
            primary_error = exc
        finally:
            if launched:
                try:
                    rm_proc = _run(
                        ["docker", "rm", "-f", container_name],
                        check=False,
                        timeout=cfg.command_timeout_s,
                    )
                    if rm_proc.returncode != 0:
                        # Ignore "No such container" only when launch itself failed before container creation.
                        not_found = "no such container" in rm_proc.stderr.lower()
                        if not (primary_error is not None and not_found):
                            cleanup_msg = (
                                f"Container cleanup failed (rc={rm_proc.returncode}): "
                                f"stdout={rm_proc.stdout!r} stderr={rm_proc.stderr!r}"
                            )
                            if primary_error is None:
                                primary_error = RuntimeError(cleanup_msg)
                            else:
                                primary_error = RuntimeError(f"{primary_error}\n{cleanup_msg}")
                except Exception as cleanup_exc:
                    cleanup_msg = f"Container cleanup raised {type(cleanup_exc).__name__}: {cleanup_exc}"
                    if primary_error is None:
                        primary_error = RuntimeError(cleanup_msg)
                    else:
                        primary_error = RuntimeError(f"{primary_error}\n{cleanup_msg}")

        if primary_error is not None:
            raise primary_error
        assert result is not None
        return result


@app.command()
def main(
    image: str = typer.Argument(..., help="Local Docker image tag to verify"),
    qualify_protected_mask: Annotated[bool, typer.Option("--qualify-protected-mask")] = False,
    verify_app_mode_dark: Annotated[bool, typer.Option("--verify-app-mode-dark")] = False,
) -> None:
    cfg = SmokeSettings(verify_app_mode_dark=verify_app_mode_dark)
    console.print(f"[bold]Verifying static runtime contract for[/bold] {image}")
    static_info = verify_static_runtime(image, timeout=cfg.command_timeout_s)
    console.print(f"[green]Static runtime verified:[/green] {static_info}")
    console.print(
        f"[bold]Verifying CPU HTTP startup on default port {CONTAINER_DEFAULT_PORT} and /data custom_nodes mount[/bold]"
    )
    http_info = verify_cpu_http_startup(image, cfg)
    console.print("[green]CPU HTTP startup and custom_nodes route verified.[/green]")
    gallery_info = verify_gallery_packaging(image, cfg.command_timeout_s)
    console.print("[green]Opt-in gallery extension and authenticated route boundary verified.[/green]")
    result = {"image": image, "static": static_info, "http": http_info, "gallery": gallery_info}
    if qualify_protected_mask:
        probe = Path(__file__).with_name("verify_protected_mask_hosted.py")
        qualification = _run([
            "uv", "run", "--script", str(probe), "--candidate-image", image,
            "--expected-core", EXPECTED_COMFYUI_VERSION, "--expected-manager", EXPECTED_MANAGER_VERSION,
        ], timeout=240)
        result["protected_mask"] = json.loads(qualification.stdout)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    app()
