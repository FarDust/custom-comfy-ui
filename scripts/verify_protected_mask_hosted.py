# /// script
# requires-python = ">=3.12"
# dependencies = ["pydantic>=2.9", "pydantic-settings>=2.6", "rich>=13.9", "typer>=0.15"]
# ///
"""Qualify the protected-mask module on a throwaway hosted CPU container."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID, uuid4

import typer
from pydantic import BaseModel, ConfigDict, SecretStr, StrictBool
from pydantic_settings import BaseSettings
from rich.console import Console

REPO = Path(__file__).resolve().parents[1]
GIB = 1024**3
DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")
GITHUB_API = "https://api.github.com/repos/FarDust/custom-comfy-ui"
TAG = "v1.6.0"
TAG_OBJECT = "3e6f8bc66284b3460f65d155bbd23f9c7de1f352"
REVISION = "1a6242adb58fac6ab93b67ca1c3a4d81fc4c58e7"
DIGEST = "sha256:f125d597c7b21bdcc10180a141ded80b03b0d25f842b2255a2aa087f1cd794eb"
CONFIG = "sha256:c1e57f781c55393a5284ad363b4647cf2af5fb8f8a9cbcc56ec8938ad8596263"
RELEASE_ID = 470561603
REF_PATH = f"git/ref/tags/{TAG}"
TAG_PATH = f"git/tags/{TAG_OBJECT}"
RELEASE_PATH = f"releases/{RELEASE_ID}"
METADATA_PATHS = frozenset((REF_PATH, TAG_PATH, RELEASE_PATH))
REF_PATTERN = re.compile(
    rf"docker pull (?P<reference>[a-z0-9-]+-docker\.pkg\.dev/"
    rf"[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*/comfyui-cuda12\.8-cudnn9-runtime@{DIGEST})"
)
PROXY_VARIABLES = (
    "HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "ftp_proxy", "all_proxy", "no_proxy",
)
OWNER = "org.fardust.comfy.protected-mask-qualification"
CONTAINER_ID = re.compile(r"[a-f0-9]{64}")
CANDIDATE_TAGS = {
    "images/Dockerfile": "local-validate-comfyui:candidate",
    "images/comfyui-cuda12.8-cudnn9-runtime/Dockerfile": "local-validate-comfyui-cuda12.8-cudnn9-runtime:candidate",
}
HOSTED_BASE_CORE = "0.47.0"
HOSTED_BASE_MANAGER = "V4.5"
diagnostics = Console(stderr=True)
app = typer.Typer(pretty_exceptions_enable=False)


class HostedSettings(BaseSettings):
    runner_environment: Literal["github-hosted"]
    runner_os: Literal["Linux"]
    runner_arch: Literal["X64"]
    docker_config: Path


class GitIdentity(BaseModel):
    type: Literal["commit", "tag"]
    sha: str


class TagReference(BaseModel):
    object: GitIdentity


class Signature(BaseModel):
    verified: Literal[True]


class SignedTag(BaseModel):
    tag: str
    object: GitIdentity
    verification: Signature


class PublishedRelease(BaseModel):
    id: int
    tag_name: str
    draft: Literal[False]
    prerelease: Literal[False]
    body: str


class QueueCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case: Literal["empty", "pixel", "fractional"]
    prompt_id: UUID
    status: Literal["success", "error"]
    value: StrictBool | None
    error: Literal["ProtectedMaskInputError"] | None


class CpuQueue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: Literal["cpu"]
    mounted_node: Literal["FarDustProtectedMaskHasPixels"]
    loader_module: Literal["custom_nodes.fardust_protected_mask"]
    comfy_version: str
    torch_version: Literal["2.10.0+cu128"]
    manager_version: str
    manager_csrf_post: StrictBool
    cases: tuple[QueueCase, QueueCase, QueueCase]


@dataclass
class ContainerScope:
    owner: str
    name: str
    create_attempted: bool = False
    container_id: str | None = None

    @property
    def label(self) -> str:
        return f"{OWNER}={self.owner}"

    def record_creation(self, container_id: str) -> None:
        if not CONTAINER_ID.fullmatch(container_id):
            raise RuntimeError("Docker create did not return a full container ID")
        self.container_id = container_id


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def metadata_token() -> SecretStr:
    if "GITHUB_TOKEN" in os.environ:
        raise RuntimeError("GitHub metadata token must arrive on standard input only")
    raw = sys.stdin.buffer.read(16 * 1024 + 1)
    if not raw or len(raw) > 16 * 1024 or not re.fullmatch(rb"[!-~]+", raw):
        raise RuntimeError("Hosted GitHub metadata token is missing or malformed")
    return SecretStr(raw.decode("ascii"))


def public_json(path: str, token: SecretStr) -> bytes:
    if path not in METADATA_PATHS:
        raise RuntimeError("GitHub metadata path is outside the pinned allowlist")
    opener = build_opener(ProxyHandler({}), NoRedirect())
    url = f"{GITHUB_API}/{path}"
    request = Request(
        url, method="GET",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token.get_secret_value()}",
        },
    )
    try:
        with opener.open(request, timeout=10) as response:
            data = response.read(128 * 1024 + 1)
    except HTTPError as error:
        if error.code in (401, 403):
            raise RuntimeError(f"GitHub release metadata access was refused (HTTP {error.code})") from None
        if 300 <= error.code < 400:
            raise RuntimeError(f"GitHub release metadata redirected (HTTP {error.code})") from None
        raise RuntimeError(f"GitHub release metadata request failed (HTTP {error.code})") from None
    if len(data) > 128 * 1024:
        raise RuntimeError("Public release metadata exceeded its size bound")
    return data


def resolve_release_image(token: SecretStr) -> str:
    reference = TagReference.model_validate_json(public_json(REF_PATH, token))
    if (reference.object.type, reference.object.sha) != ("tag", TAG_OBJECT):
        raise RuntimeError("Public release tag no longer resolves to its pinned signed object")
    signed = SignedTag.model_validate_json(public_json(TAG_PATH, token))
    if (signed.tag, signed.object.type, signed.object.sha) != (TAG, "commit", REVISION):
        raise RuntimeError("Signed release source revision does not match the pinned base")
    release = PublishedRelease.model_validate_json(public_json(RELEASE_PATH, token))
    if (release.id, release.tag_name) != (RELEASE_ID, TAG):
        raise RuntimeError("Public release identity does not match the pinned base")
    matches = [
        match["reference"] for line in release.body.splitlines()
        if (match := REF_PATTERN.fullmatch(line))
    ]
    if len(matches) != 1:
        raise RuntimeError("Public release metadata does not publish one matching image reference")
    return matches[0]


def docker(*args: str, timeout: int = 20) -> str:
    output = subprocess.run([*DOCKER, *args], capture_output=True, text=True, timeout=timeout, check=True)
    return output.stdout.strip()


def require_storage(root: Path, floor_gib: int) -> int:
    free = shutil.disk_usage(root).free
    if free < floor_gib * GIB:
        raise RuntimeError(f"Docker storage at {root} has {free / GIB:.2f} GiB free; need {floor_gib} GiB")
    return free


def require_host_memory() -> None:
    meminfo = Path("/proc/meminfo").read_text()
    available = re.search(r"^MemAvailable:\s+(\d+) kB$", meminfo, re.MULTILINE)
    if available is None or int(available[1]) * 1024 < 5 * GIB:
        raise RuntimeError("Hosted runner must have 5 GiB available before starting the 4 GiB fixture")


def pull_image(reference: str, root: Path) -> None:
    require_storage(root, 45)
    with tempfile.TemporaryFile() as output:
        with subprocess.Popen(
            [*DOCKER, "pull", "--platform", "linux/amd64", reference],
            stdout=output, stderr=subprocess.STDOUT,
        ) as process:
            try:
                for _ in range(90):
                    try:
                        if process.wait(timeout=2):
                            raise RuntimeError("Exact anonymous image import failed")
                        break
                    except subprocess.TimeoutExpired:
                        require_storage(root, 20)
                else:
                    raise RuntimeError("Exact anonymous image import exceeded 180 seconds")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=10)
    require_storage(root, 20)


def check_loaded_image(reference: str) -> int | None:
    try:
        [image] = json.loads(docker("image", "inspect", reference))
    except subprocess.CalledProcessError as error:
        if re.search(r"no such (image|object)", error.stderr or "", re.IGNORECASE):
            return None
        raise
    if (
        image["Id"] != CONFIG
        or (image["Os"], image["Architecture"]) != ("linux", "amd64")
        or reference not in image["RepoDigests"]
        or image["Config"]["Labels"]["org.opencontainers.image.revision"] != REVISION
    ):
        raise RuntimeError("Loaded base image identity, platform or revision is wrong")
    return logical_image_size(image)


def logical_image_size(image: dict) -> int:
    if type(image["Size"]) is not int or image["Size"] <= 0:
        raise RuntimeError("Docker did not provide a valid logical image size")
    return image["Size"]


def check_candidate_image(reference: str, revision: str, pr_head: str, dockerfile: str) -> tuple[str, int]:
    if CANDIDATE_TAGS.get(dockerfile) != reference:
        raise RuntimeError("Expected the local image tag for the selected pull-request Dockerfile")
    if not re.fullmatch(r"[a-f0-9]{40}", revision) or not re.fullmatch(r"[a-f0-9]{40}", pr_head):
        raise RuntimeError("Expected the exact checkout revision and pull-request head")
    [image] = json.loads(docker("image", "inspect", reference))
    image_id = image["Id"]
    labels = image["Config"]["Labels"]
    if (
        not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id)
        or (image["Os"], image["Architecture"]) != ("linux", "amd64")
        or labels["org.opencontainers.image.revision"] != revision
        or labels["io.fardust.comfyui.pr-head"] != pr_head
        or labels["io.fardust.comfyui.pr-dockerfile"] != dockerfile
    ):
        raise RuntimeError("Loaded candidate image identity, platform or pull-request matrix provenance is wrong")
    return image_id, logical_image_size(image)


def inspect_scoped_container(identifier: str, scope: ContainerScope) -> str | None:
    format_string = '{{.Id}} {{.Name}} {{ index .Config.Labels "' + OWNER + '" }}'
    try:
        output = docker("container", "inspect", "--format", format_string, identifier)
    except subprocess.CalledProcessError as error:
        if re.search(r"no such (container|object)", error.stderr or "", re.IGNORECASE):
            return None
        raise
    container_id, name, owner = output.split()
    if not CONTAINER_ID.fullmatch(container_id) or name != f"/{scope.name}" or owner != scope.owner:
        raise RuntimeError("Disposable container ownership could not be verified")
    return container_id


def list_scope(scope: ContainerScope) -> str | None:
    answer = docker("container", "ls", "-aq", "--no-trunc", "--filter", f"label={scope.label}")
    if answer and not CONTAINER_ID.fullmatch(answer):
        raise RuntimeError("Disposable container scope is ambiguous")
    return answer or None


def cleanup_container(scope: ContainerScope) -> None:
    scoped = list_scope(scope)
    if scope.container_id is None:
        # A cancelled create can outlive the client's response. Never reissue it.
        for attempt in range(3):
            named = inspect_scoped_container(scope.name, scope)
            if named is not None and named == scoped:
                scope.record_creation(named)
                break
            if attempt < 2:
                time.sleep(1)
                scoped = list_scope(scope)
        if scope.container_id is None:
            raise RuntimeError("Docker create outcome is unknown; verify the named scope at runner teardown")
    expected = scope.container_id
    if scoped is not None and scoped != expected:
        raise RuntimeError("Disposable scope label points to a different container ID")
    named = inspect_scoped_container(expected, scope)
    if named != scoped:
        raise RuntimeError("Disposable container ID and scope label disagree")
    if named is not None:
        if named != expected:
            raise RuntimeError("Disposable container ID changed during cleanup")
        docker("container", "rm", "--force", expected)
    if inspect_scoped_container(expected, scope) is not None or list_scope(scope) is not None:
        raise RuntimeError("Owned CPU fixture ID and scope label must both be absent after cleanup")


@contextmanager
def owned_container():
    owner = uuid4().hex
    scope = ContainerScope(owner, f"comfy-mask-{owner}")
    try:
        yield scope
    finally:
        if scope.create_attempted:
            cleanup_container(scope)


def verify_queue_receipt(
    raw: str, expected_core: str = HOSTED_BASE_CORE, expected_manager: str = HOSTED_BASE_MANAGER,
) -> CpuQueue:
    receipt = CpuQueue.model_validate_json(raw)
    if (receipt.comfy_version, receipt.manager_version) != (expected_core, expected_manager):
        raise RuntimeError("Native CPU receipt did not verify the expected ComfyUI and Manager versions")
    if not receipt.manager_csrf_post:
        raise RuntimeError("Native CPU receipt did not verify Manager CSRF POST")
    if len({case.prompt_id for case in receipt.cases}) != 3:
        raise RuntimeError("Native CPU receipt must have three distinct prompt IDs")
    expected = (
        ("empty", "success", False, None),
        ("pixel", "success", True, None),
        ("fractional", "error", None, "ProtectedMaskInputError"),
    )
    observed = tuple((case.case, case.status, case.value, case.error) for case in receipt.cases)
    if observed != expected:
        raise RuntimeError("Native CPU receipt had the wrong terminal mask outcomes")
    return receipt


def run_fixture(image_id: str, expected_core: str, expected_manager: str) -> CpuQueue:
    with tempfile.TemporaryDirectory(prefix="protected-mask-cpu-") as temporary, owned_container() as scope:
        data = Path(temporary) / "data"
        node = data / "config/comfy/custom_nodes/fardust_protected_mask"
        node.mkdir(parents=True)
        shutil.copyfile(REPO / "tools/protected-mask-node/comfy_extension/__init__.py", node / "__init__.py")
        probe = REPO / "scripts/verify_protected_mask_queue.py"
        proxy_options = [argument for key in PROXY_VARIABLES for argument in ("--env", f"{key}=")]
        scope.create_attempted = True
        container = docker(
            "container", "create", "--name", scope.name, "--label", scope.label, "--pull=never",
            "--network", "none", "--read-only", "--memory", "4g", "--memory-swap", "4g",
            "--cpus", "1", "--pids-limit", "256", "--env", "NVIDIA_VISIBLE_DEVICES=void",
            "--env", "CUDA_VISIBLE_DEVICES=", "--env", "PYTHONDONTWRITEBYTECODE=1",
            "--env", "COMFYUI_PROTECTED_MASK_TEST_DEVICE=cpu", *proxy_options,
            "--env", f"COMFYUI_PROTECTED_MASK_CORE={expected_core}",
            "--env", f"COMFYUI_PROTECTED_MASK_MANAGER={expected_manager}",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m",
            "--tmpfs", "/stable-diffusion/user:rw,nosuid,nodev,size=32m",
            "--mount", f"type=bind,src={data},dst=/data,readonly",
            "--mount", f"type=bind,src={probe},dst=/verify-mask-queue.py,readonly",
            image_id, "--cpu", "--disable-metadata", "--input-directory", "/tmp/comfy-input",
            "--output-directory", "/tmp/comfy-output", "--temp-directory", "/tmp/comfy-temp",
            "--disable-all-custom-nodes", "--whitelist-custom-nodes", "fardust_protected_mask",
        )
        scope.record_creation(container)
        isolation = docker("inspect", "--format", "{{.Image}} {{.HostConfig.NetworkMode}} {{.HostConfig.ReadonlyRootfs}}", container)
        if isolation != f"{image_id} none true":
            raise RuntimeError("Fixture container image or isolation was not verified")
        docker("container", "start", container)
        try:
            raw = docker("exec", container, "python", "-I", "/verify-mask-queue.py", timeout=185)
            return verify_queue_receipt(raw, expected_core, expected_manager)
        except subprocess.CalledProcessError as error:
            diagnostics.print((error.stderr or "").strip(), markup=False)
            raise RuntimeError("Native CPU predicate queue failed") from error


def docker_storage() -> Path:
    configured_root = Path(docker("info", "--format", "{{.DockerRootDir}}"))
    if not configured_root.is_absolute():
        raise RuntimeError("Docker storage root was not an absolute path")
    root = configured_root.resolve(strict=True)
    if not root.is_dir():
        raise RuntimeError("Docker storage root unavailable")
    return root


def qualify_released_base() -> dict:
    reference = resolve_release_image(metadata_token())
    root = docker_storage()
    image_bytes = check_loaded_image(reference)
    if image_bytes is None:
        pull_image(reference, root)
        image_bytes = check_loaded_image(reference)
    if image_bytes is None:
        raise RuntimeError("Pinned image is absent after the bounded import")
    require_storage(root, 20)
    require_host_memory()
    result = run_fixture(CONFIG, HOSTED_BASE_CORE, HOSTED_BASE_MANAGER).model_dump(mode="json")
    result.update(image_digest=DIGEST, config_digest=CONFIG, logical_image_bytes=image_bytes)
    return result


def qualify_candidate(reference: str, expected_core: str, expected_manager: str) -> dict:
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        raise RuntimeError("Loaded candidate qualification requires the ordinary pull-request matrix")
    revision = os.environ["GITHUB_SHA"]
    pr_head = os.environ["COMFYUI_PR_HEAD"]
    dockerfile = os.environ["COMFYUI_PR_DOCKERFILE"]
    image_id, image_bytes = check_candidate_image(reference, revision, pr_head, dockerfile)
    root = docker_storage()
    free_bytes = require_storage(root, 20)
    require_host_memory()
    result = run_fixture(image_id, expected_core, expected_manager).model_dump(mode="json")
    result.update(
        candidate_checkout_revision=revision, candidate_pr_head=pr_head, candidate_dockerfile=dockerfile,
        config_digest=image_id, logical_image_bytes=image_bytes,
        docker_root_dir=str(root), docker_free_bytes=free_bytes, docker_minimum_free_bytes=20 * GIB,
    )
    return result


@app.command()
def main(
    candidate_image: Annotated[str | None, typer.Option()] = None,
    expected_core: Annotated[str | None, typer.Option()] = None,
    expected_manager: Annotated[str | None, typer.Option()] = None,
) -> None:
    settings = HostedSettings()
    if settings.docker_config.is_symlink() or any(settings.docker_config.iterdir()):
        raise RuntimeError("Hosted Docker configuration must be a fresh directory")
    if candidate_image is None:
        if expected_core is not None or expected_manager is not None:
            raise RuntimeError("Explicit versions require a local candidate image")
        result = qualify_released_base()
    else:
        if not expected_core or not re.fullmatch(r"\d+\.\d+\.\d+", expected_core):
            raise RuntimeError("Expected a pinned candidate Core version")
        if not expected_manager or not re.fullmatch(r"V\d+\.\d+(?:\.\d+)?", expected_manager):
            raise RuntimeError("Expected a pinned candidate Manager version")
        result = qualify_candidate(candidate_image, expected_core, expected_manager)
    typer.echo(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    app()
