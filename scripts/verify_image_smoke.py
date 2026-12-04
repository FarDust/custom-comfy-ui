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
ComfyUI commit, preserved model/custom_nodes paths, and live CPU HTTP startup with
an isolated custom node mounted at /data/config/comfy/custom_nodes.
As decided in docs/adr/comfyui_python312_cuda128_image_adr.md
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Final

import httpx
import typer
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from rich.console import Console

EXPECTED_COMFYUI_COMMIT: Final = "b0d9708974f50fce7d2448ac84e9260c87f7ade3"
EXPECTED_COMFYUI_VERSION: Final = "0.11.1"
EXPECTED_TORCH_PREFIX: Final = "2.10.0"
EXPECTED_CUDA: Final = "12.8"

SMOKE_NODE_SOURCE: Final = """\
from aiohttp import web
from server import PromptServer

@PromptServer.instance.routes.get("/smoke_custom_node/ping")
async def _smoke_ping(request):
    return web.json_response({"ok": True, "source": "mounted-custom-node"})

NODE_CLASS_MAPPINGS = {}
"""


class SmokeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="COMFYUI_SMOKE_")

    host_port: int = Field(default=18188, ge=1024, le=65535)
    startup_timeout_s: float = Field(default=90.0, gt=0)
    poll_interval_s: float = Field(default=1.0, gt=0)


class SystemInfo(BaseModel):
    python_version: str
    pytorch_version: str
    comfyui_version: str


class SystemStats(BaseModel):
    system: SystemInfo


app = typer.Typer(add_completion=False, pretty_exceptions_show_locals=False)
console = Console(stderr=True)


def _run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, text=True, capture_output=True, check=False)
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (rc={proc.returncode}): {' '.join(cmd)}\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
    return proc


def verify_static_runtime(image: str) -> dict[str, str]:
    """Run static interpreter, package, commit, and path assertions inside the image."""
    probe = (
        "import json, pathlib, subprocess, sys, torch, torchvision, torchaudio, aiohttp; "
        "assert sys.version_info >= (3, 12), sys.version; "
        f"assert torch.__version__.startswith('{EXPECTED_TORCH_PREFIX}'), torch.__version__; "
        f"assert torch.version.cuda == '{EXPECTED_CUDA}', torch.version.cuda; "
        "assert torchvision.__version__.startswith('0.25.0'), torchvision.__version__; "
        "assert torchaudio.__version__.startswith('2.10.0'), torchaudio.__version__; "
        "head = subprocess.check_output(['git', '-C', '/stable-diffusion', 'rev-parse', 'HEAD'], text=True).strip(); "
        f"assert head == '{EXPECTED_COMFYUI_COMMIT}', head; "
        "yaml_text = pathlib.Path('/stable-diffusion/extra_model_paths.yaml').read_text(encoding='utf-8'); "
        "assert 'base_path: /data' in yaml_text and 'custom_nodes: config/comfy/custom_nodes' in yaml_text; "
        "assert pathlib.Path('/stable-diffusion/custom_nodes').is_dir(); "
        "assert pathlib.Path('/usr/local/lib/libcuda.so').is_file(); "
        "print(json.dumps({'python': sys.version.split()[0], 'torch': torch.__version__, "
        "'cuda': torch.version.cuda, 'torchvision': torchvision.__version__, "
        "'torchaudio': torchaudio.__version__, 'aiohttp': aiohttp.__version__, 'comfyui_head': head}))"
    )
    proc = _run(["docker", "run", "--rm", "--entrypoint", "python", image, "-c", probe])
    return json.loads(proc.stdout.strip().splitlines()[-1])


def verify_cpu_http_startup(image: str, cfg: SmokeSettings) -> dict[str, object]:
    """Start the candidate in --cpu mode with a mounted custom node and verify HTTP endpoints."""
    with tempfile.TemporaryDirectory(prefix="comfyui-smoke-") as tmp:
        root = Path(tmp)
        custom_nodes = root / "data" / "config" / "comfy" / "custom_nodes" / "smoke_node"
        user_dir = root / "user"
        custom_nodes.mkdir(parents=True)
        user_dir.mkdir(parents=True)
        (custom_nodes / "__init__.py").write_text(SMOKE_NODE_SOURCE, encoding="utf-8", newline="\n")

        container = _run(
            [
                "docker",
                "run",
                "-d",
                "-p",
                f"127.0.0.1:{cfg.host_port}:8188",
                "-v",
                f"{root / 'data'}:/data",
                "-v",
                f"{user_dir}:/stable-diffusion/user",
                image,
                "--cpu",
                "--listen",
                "0.0.0.0",
                "--port",
                "8188",
            ]
        ).stdout.strip()

        base_url = f"http://127.0.0.1:{cfg.host_port}"
        try:
            deadline = time.monotonic() + cfg.startup_timeout_s
            last_error = "not started"
            with httpx.Client(timeout=5.0, trust_env=False) as client:
                while time.monotonic() < deadline:
                    state = _run(
                        ["docker", "inspect", "-f", "{{.State.Running}}", container],
                        check=False,
                    ).stdout.strip()
                    if state != "true":
                        logs = _run(["docker", "logs", container], check=False)
                        raise RuntimeError(
                            f"Candidate container exited before readiness:\n{logs.stdout}\n{logs.stderr}"
                        )
                    try:
                        resp = client.get(f"{base_url}/system_stats")
                        if resp.status_code == 200:
                            stats = SystemStats.model_validate(resp.json())
                            ping = client.get(f"{base_url}/smoke_custom_node/ping")
                            if ping.status_code != 200:
                                raise RuntimeError(
                                    f"Mounted custom node route failed: status={ping.status_code} body={ping.text}"
                                )
                            ping_body = ping.json()
                            if ping_body.get("ok") is not True:
                                raise RuntimeError(f"Unexpected custom node payload: {ping_body}")
                            if not stats.system.python_version.startswith("3.12"):
                                raise RuntimeError(
                                    f"Expected Python 3.12 in /system_stats, got {stats.system.python_version}"
                                )
                            if not stats.system.pytorch_version.startswith(EXPECTED_TORCH_PREFIX):
                                raise RuntimeError(
                                    f"Expected PyTorch {EXPECTED_TORCH_PREFIX} in /system_stats, got {stats.system.pytorch_version}"
                                )
                            if stats.system.comfyui_version != EXPECTED_COMFYUI_VERSION:
                                raise RuntimeError(
                                    f"Expected ComfyUI {EXPECTED_COMFYUI_VERSION}, got {stats.system.comfyui_version}"
                                )
                            return {
                                "system_stats": stats.model_dump(),
                                "mounted_custom_node_ping": ping_body,
                            }
                        last_error = f"HTTP {resp.status_code}"
                    except httpx.HTTPError as exc:
                        last_error = f"{type(exc).__name__}: {exc}"
                    time.sleep(cfg.poll_interval_s)
            logs = _run(["docker", "logs", container], check=False)
            raise RuntimeError(
                f"Timed out after {cfg.startup_timeout_s}s waiting for /system_stats ({last_error})\n"
                f"Container logs:\n{logs.stdout}\n{logs.stderr}"
            )
        finally:
            _run(["docker", "rm", "-f", container], check=False)


@app.command()
def main(image: str = typer.Argument(..., help="Local Docker image tag to verify")) -> None:
    cfg = SmokeSettings()
    console.print(f"[bold]Verifying static runtime contract for[/bold] {image}")
    static_info = verify_static_runtime(image)
    console.print(f"[green]Static runtime verified:[/green] {static_info}")
    console.print(f"[bold]Verifying CPU HTTP startup and /data custom_nodes mount on port {cfg.host_port}[/bold]")
    http_info = verify_cpu_http_startup(image, cfg)
    console.print("[green]CPU HTTP startup and custom_nodes route verified.[/green]")
    print(json.dumps({"image": image, "static": static_info, "http": http_info}, indent=2))


if __name__ == "__main__":
    app()
