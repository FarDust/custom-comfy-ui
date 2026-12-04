"""Contract tests for the Python >=3.12 CUDA 12.8 ComfyUI Dockerfiles and CI workflows."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCKERFILES = (
    REPO_ROOT / "images" / "Dockerfile",
    REPO_ROOT / "images" / "comfyui-cuda12.8-cudnn9-runtime" / "Dockerfile",
)
EXPECTED_BASE = (
    "FROM pytorch/pytorch:2.10.0-cuda12.8-cudnn9-runtime@"
    "sha256:b85566342b86d13a67712e9315d40cdc2dad7f8d86df1aff3831f80835edbcca"
)
EXPECTED_COMFYUI_COMMIT = "b0d9708974f50fce7d2448ac84e9260c87f7ade3"


@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda p: p.relative_to(REPO_ROOT).as_posix())
def test_dockerfile_pins_python312_cuda128_base_and_comfyui_commit(dockerfile: Path) -> None:
    text = dockerfile.read_text(encoding="utf-8")
    assert EXPECTED_BASE in text
    assert f"ARG COMFYUI_COMMIT={EXPECTED_COMFYUI_COMMIT}" in text
    assert "ARG COMFYUI_TAG=v0.11.1" in text
    assert "git checkout master" not in text
    assert "libgl1-mesa-glx" not in text, "Ubuntu 24.04 base requires libgl1, not libgl1-mesa-glx"
    assert "libgl1" in text
    assert "ghcr.io/astral-sh/uv:0.12.5" in text
    assert "--break-system-packages" in text
    assert "/usr/local/lib/libcuda.so" in text
    assert "COPY config/constraints-cu128.txt /tmp/constraints-cu128.txt" in text
    assert "https://download.pytorch.org/whl/cu128" in text
    assert "COPY config/extra_model_paths.yaml ${ROOT}/extra_model_paths.yaml" in text
    assert 'ENTRYPOINT ["python", "-u", "main.py", "--listen", "--port", "7860"]' in text
    assert "sys.version_info >= (3, 12)" in text


def test_constraints_pin_official_cu128_wheel_family() -> None:
    lines = [
        line.strip()
        for line in (REPO_ROOT / "config" / "constraints-cu128.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert lines == [
        "torch==2.10.0+cu128",
        "torchvision==0.25.0+cu128",
        "torchaudio==2.10.0+cu128",
    ]


def test_extra_model_paths_preserves_data_custom_nodes_mount() -> None:
    data = yaml.safe_load((REPO_ROOT / "config" / "extra_model_paths.yaml").read_text(encoding="utf-8"))
    assert data["a111"]["base_path"] == "/data"
    assert data["a111"]["custom_nodes"] == "config/comfy/custom_nodes"


def test_ci_separates_pr_build_validation_from_authenticated_push() -> None:
    deploy = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "deploy-to-gcp.yml").read_text(encoding="utf-8"))
    reusable = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "reusable-build.yml").read_text(encoding="utf-8"))

    # Pull requests build and smoke-test without pushing; branch pushes keep publish.
    build_job = deploy["jobs"]["build-images"]
    assert build_job["with"]["push"] == "${{ github.event_name != 'pull_request' }}"
    assert "contract-tests" in build_job["needs"]
    assert deploy["concurrency"]["cancel-in-progress"] is True

    # Reusable workflow defaults push=true and fails closed on immutable tag overwrite.
    wc = reusable[True]["workflow_call"]
    assert wc["inputs"]["push"]["default"] is True
    assert wc["inputs"]["allow_overwrite"]["default"] is False
    assert wc["inputs"]["publish_floating_tags"]["default"] is False
    assert wc["secrets"]["WIF_PROVIDER"]["required"] is False
    assert wc["secrets"]["GCP_SA_EMAIL"]["required"] is False
    assert build_job["with"]["allow_overwrite"] is False
    assert build_job["with"]["publish_floating_tags"] is False

    steps = {step["name"]: step for step in reusable["jobs"]["build-and-push"]["steps"]}
    assert steps["Google Auth"]["if"] == "${{ inputs.push }}"
    assert steps["Configure Docker for Artifact Registry"]["if"] == "${{ inputs.push }}"
    assert steps["Fail closed if immutable release tags already exist"]["if"] == "${{ inputs.push && !inputs.allow_overwrite }}"
    assert steps["Build and push Docker image"]["if"] == "${{ inputs.push }}"
    assert steps["Build and push Docker image"]["id"] == "build"
    assert steps["Verify pushed image digest"]["if"] == "${{ inputs.push }}"
    assert steps["Build candidate Docker image without pushing"]["if"] == "${{ !inputs.push }}"
    assert steps["Verify candidate image runtime and CPU HTTP startup"]["if"] == "${{ !inputs.push }}"
    assert steps["Verify publish credentials when push is enabled"]["if"] == "${{ inputs.push }}"


def test_release_workflow_requires_signed_annotated_semver_tag_and_preserves_immutability() -> None:
    rel = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "semantic-release.yml").read_text(encoding="utf-8"))
    push_on = rel[True]["push"]
    assert "branches" not in push_on, "main pushes must not auto-create unsigned tags or overwrite existing tags"
    assert push_on["tags"] == ["v[0-9]+.[0-9]+.[0-9]+"]
    assert rel["concurrency"]["cancel-in-progress"] is False

    validate_steps = rel["jobs"]["validate-release-tag"]["steps"]
    verify_run = next(s["run"] for s in validate_steps if s["name"] == "Verify signed annotated SemVer tag on main")
    assert 'git cat-file -t "refs/tags/${TAG}"' in verify_run
    assert "-----BEGIN PGP SIGNATURE-----" in verify_run
    assert 'git merge-base --is-ancestor "$commit_sha" origin/main' in verify_run
    assert ".verification.verified" in verify_run
    assert 'releases/tags/${TAG}' in verify_run

    build_job = rel["jobs"]["build-images"]
    assert build_job["with"]["push"] is True
    assert build_job["with"]["allow_overwrite"] is False
    assert build_job["with"]["publish_floating_tags"] is True
    assert set(build_job["needs"]) == {"validate-release-tag", "contract-tests", "discover-dockerfiles"}

    publish_steps = rel["jobs"]["publish-github-release"]["steps"]
    pub_run = next(s["run"] for s in publish_steps if s["name"] == "Publish GitHub Release with verified image digests")
    assert "--verify-tag" in pub_run
    assert "full_image_by_digest" in pub_run
    assert "EXPECTED_IMAGE_COUNT" in pub_run


def test_workflow_actions_in_modified_workflows_are_sha_pinned() -> None:
    sha_pattern = re.compile(r"^[^@]+@[0-9a-f]{40}$")
    for name in ("deploy-to-gcp.yml", "reusable-build.yml", "semantic-release.yml"):
        wf = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
        for job in wf["jobs"].values():
            for step in job.get("steps", []):
                uses = step.get("uses")
                if uses and not uses.startswith("./"):
                    assert sha_pattern.match(uses), f"{name}: action {uses!r} must be pinned to a 40-char SHA"


def test_smoke_verification_script_parses_and_stays_under_ceiling() -> None:
    script = REPO_ROOT / "scripts" / "verify_image_smoke.py"
    source = script.read_text(encoding="utf-8")
    ast.parse(source)
    assert len(source.splitlines()) <= 1000
    assert 'requires-python = ">=3.12"' in source
