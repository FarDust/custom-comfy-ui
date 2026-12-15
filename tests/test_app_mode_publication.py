"""Exercise the privileged approval and file hashes with synthetic data only."""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
BASH = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
COMMIT = "b" * 40
CARRIER = "sha256:6f9fa404ff73b03f77c24bc3d6d5a50a44f466e00cfbb9c7f6943d7fd9606843"
DESTINATION = "us-central1-docker.pkg.dev/landing-fardust/public-docker/comfyui"
pytestmark = pytest.mark.skipif(not BASH or not shutil.which("jq"), reason="Bash and jq workflow tools required")


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


@pytest.fixture
def publish_fixture(tmp_path: Path):
    workflow = yaml.safe_load((ROOT / ".github/workflows/reusable-build.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["publish"]["steps"]
    approval_step = next(step["run"] for step in steps if step.get("id") == "approval")
    custody_step = next(step["run"] for step in steps if "approved file hashes" in step["name"])

    packet = tmp_path / "app-mode-oci-delta"
    packet.mkdir()
    manifest = b'{"kind":"manifest"}'
    receipt = b'{"kind":"qualification"}'
    (packet / "manifest.json").write_bytes(manifest)
    (packet / "receipt.json").write_bytes(receipt)
    blobs = []
    for content, media_type in (
        (b"config", "application/vnd.oci.image.config.v1+json"),
        (b"layer", "application/vnd.oci.image.layer.v1.tar+gzip"),
    ):
        hashed = digest(content)
        (packet / hashed.removeprefix("sha256:")).write_bytes(content)
        blobs.append({"digest": hashed, "size": len(content), "mediaType": media_type})
    artifact_digest = digest(b"GitHub ZIP wrapper")
    approval = {
        "base": DESTINATION, "artifact_id": 172, "artifact_digest": artifact_digest,
        "receipt_digest": digest(receipt), "manifest_digest": digest(manifest), "carrier_manifest": CARRIER,
        "cpu": True, "chromium": True, "rollback_dark": True, "blobs": blobs,
        "scope": {
            "variant": "comfyui", "commit": COMMIT, "version": "1.9.0", "tag": "v1.9.0",
            "run_id": 81, "attempt": 1, "image_config": blobs[0]["digest"],
            "frontend_manifest": "c" * 64, "byte_limit": 67108864,
        },
    }
    api = tmp_path / "api.json"
    api.write_text(json.dumps({
        "name": "app-mode-oci-comfyui-1", "id": 172, "digest": artifact_digest,
        "expired": False, "size_in_bytes": 222,
        "workflow_run": {"id": 81, "head_sha": COMMIT, "repository_id": 881, "head_repository_id": 881},
    }), encoding="utf-8")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    gh = fake_bin / "gh"
    gh.write_text(
        '#!/bin/sh\nset -eu\n'
        'test "$1" = api\ntest "$2" = repos/FarDust/custom-comfy-ui/actions/artifacts/172\n'
        'cat "$ARTIFACT_API_FIXTURE"\n',
        encoding="utf-8", newline="\n",
    )
    gh.chmod(0o755)
    outputs = tmp_path / "github-output"
    env = {
        **os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
        "GITHUB_SHA": COMMIT, "GITHUB_RUN_ID": "81", "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_REPOSITORY": "FarDust/custom-comfy-ui", "GITHUB_REPOSITORY_ID": "881",
        "RUNNER_TEMP": tmp_path.as_posix(), "GITHUB_WORKSPACE": tmp_path.as_posix(),
        "GITHUB_OUTPUT": outputs.as_posix(), "RAW_VERSION": "1.9.0", "RAW_TAG": "v1.9.0",
        "DOCKERFILE": "images/Dockerfile", "ARTIFACT_ID": "172", "ARTIFACT_API_FIXTURE": api.as_posix(),
    }
    return approval_step, custody_step, approval, env, packet, api, outputs


def run_shell(command: str, approval: dict, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    assert BASH
    encoded = json.dumps(approval, separators=(",", ":"))
    return subprocess.run(
        [BASH, "--noprofile", "--norc", "-c", command],
        env={**env, "APPROVAL": encoded, "APPROVAL_DIGEST": digest((encoded + "\n").encode())},
        capture_output=True, text=True, timeout=12, check=False,
    )


def test_privileged_job_accepts_only_the_same_verified_bytes(publish_fixture) -> None:
    approval_step, custody_step, approval, env, _, _, outputs = publish_fixture
    route = run_shell(approval_step, approval, env)
    assert route.returncode == 0, route.stderr
    assert f"base_name={DESTINATION}" in outputs.read_text(encoding="utf-8")
    exact = run_shell(custody_step, approval, env)
    assert exact.returncode == 0, exact.stderr


@pytest.mark.parametrize("conflict", ["variant", "status", "tag", "artifact", "commit", "remote run"])
def test_privileged_job_rejects_bad_approval(publish_fixture, conflict: str) -> None:
    approval_step, _, approval, env, _, api, outputs = publish_fixture
    match conflict:
        case "variant":
            approval["scope"]["variant"] = "comfyui-cuda12.8-cudnn9-runtime"
        case "status":
            approval["rollback_dark"] = False
        case "tag":
            approval["scope"]["tag"] = "v9.9.9"
        case "artifact":
            approval["artifact_id"] = 173
        case "commit":
            approval["scope"]["commit"] = "a" * 40
        case "remote run":
            raw = json.loads(api.read_text(encoding="utf-8"))
            raw["workflow_run"]["id"] = 80
            api.write_text(json.dumps(raw), encoding="utf-8")
    rejected = run_shell(approval_step, approval, env)
    assert rejected.returncode != 0
    assert not outputs.exists()


@pytest.mark.parametrize("filename", ["manifest.json", "receipt.json", "blob", "unexpected"])
def test_privileged_job_rejects_changed_artifact_bytes(publish_fixture, filename: str) -> None:
    approval_step, custody_step, approval, env, packet, _, _ = publish_fixture
    original = run_shell(approval_step, approval, env)
    assert original.returncode == 0, original.stderr
    if filename == "blob":
        filename = approval["blobs"][0]["digest"].removeprefix("sha256:")
    execution_marker = packet.parent / "candidate-was-executed"
    (packet / filename).write_bytes(f"#!/bin/sh\nprintf vulnerable > '{execution_marker.as_posix()}'\n".encode())
    assert run_shell(custody_step, approval, env).returncode != 0
    assert not execution_marker.exists()
