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
EXPECTED_UV_IMAGE = (
    "ghcr.io/astral-sh/uv:0.12.5@"
    "sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1"
)
EXPECTED_COMFYUI_COMMIT = "b0d9708974f50fce7d2448ac84e9260c87f7ade3"


@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda p: p.relative_to(REPO_ROOT).as_posix())
def test_dockerfile_pins_python312_cuda128_base_and_comfyui_commit(dockerfile: Path) -> None:
    text = dockerfile.read_text(encoding="utf-8")
    assert EXPECTED_BASE in text
    assert EXPECTED_UV_IMAGE in text
    assert f"ARG COMFYUI_COMMIT={EXPECTED_COMFYUI_COMMIT}" in text
    assert "ARG COMFYUI_TAG=v0.11.1" in text
    assert "git checkout master" not in text
    assert "libgl1-mesa-glx" not in text, "Ubuntu 24.04 base requires libgl1, not libgl1-mesa-glx"
    assert "libgl1" in text
    assert "--break-system-packages" in text
    assert "/usr/local/lib/libcuda.so" in text
    assert "COPY config/constraints-cu128.txt /tmp/constraints-cu128.txt" in text
    assert "https://download.pytorch.org/whl/cu128" in text
    assert "COPY config/extra_model_paths.yaml ${ROOT}/extra_model_paths.yaml" in text
    assert 'ENTRYPOINT ["python", "-u", "main.py", "--listen", "--port", "7860"]' in text
    assert "sys.version_info >= (3, 12)" in text
    assert "torch.__version__ == '2.10.0+cu128'" in text
    assert "torchvision.__version__ == '0.25.0+cu128'" in text
    assert "torchaudio.__version__ == '2.10.0+cu128'" in text


def test_cuda_dockerfile_preserves_system_comfy_cli_and_model_manager() -> None:
    text = (REPO_ROOT / "images" / "comfyui-cuda12.8-cudnn9-runtime" / "Dockerfile").read_text(encoding="utf-8")
    assert "uv pip install --system --break-system-packages" in text
    assert "comfy-cli" in text
    assert "comfy --skip-prompt node registry-install comfyui-model-manager" in text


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


def test_dockerignore_and_gitignore_exclude_google_auth_credentials() -> None:
    dockerignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "gha-creds-*.json" in dockerignore
    assert ".git" in dockerignore
    assert "gha-creds-*.json" in gitignore


def test_pr_workflow_grants_no_oidc_token_and_separates_publish() -> None:
    deploy = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "deploy-to-gcp.yml").read_text(encoding="utf-8"))
    assert deploy["permissions"] == {"contents": "read"}
    assert "id-token" not in deploy["permissions"]

    pr_job = deploy["jobs"]["build-pr-images"]
    assert pr_job["if"] == "${{ github.event_name == 'pull_request' }}"
    assert pr_job["permissions"] == {"contents": "read"}
    assert "contract-tests" in pr_job["needs"]

    branch_job = deploy["jobs"]["publish-branch-images"]
    assert branch_job["if"] == "${{ github.event_name != 'pull_request' }}"
    assert branch_job["permissions"] == {"contents": "read", "id-token": "write"}
    assert branch_job["with"]["publish_floating_tags"] is False
    assert branch_job["with"]["checkout_ref"] == "${{ github.sha }}"


def test_reusable_publish_smokes_before_auth_and_has_no_overwrite_bypass() -> None:
    reusable = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "reusable-build.yml").read_text(encoding="utf-8"))
    assert "concurrency" not in reusable, "concurrency must be on job level, not workflow_call top level"
    job = reusable["jobs"]["build-and-push"]
    assert job["concurrency"]["cancel-in-progress"] is False

    wc = reusable[True]["workflow_call"]
    assert "allow_overwrite" not in wc["inputs"]
    assert wc["inputs"]["publish_floating_tags"]["default"] is False
    assert wc["secrets"]["WIF_PROVIDER"]["required"] is True
    assert wc["secrets"]["GCP_SA_EMAIL"]["required"] is True

    step_names = [s["name"] for s in job["steps"]]
    smoke_idx = step_names.index("Verify candidate image runtime and CPU HTTP startup before push")
    auth_idx = step_names.index("Google Auth")
    immut_idx = step_names.index("Fail closed if immutable release tags already exist")
    push_idx = step_names.index("Build and push Docker image")
    digest_idx = step_names.index("Verify pushed image digest")
    assert smoke_idx < auth_idx < immut_idx < push_idx < digest_idx


def test_release_workflow_pins_verified_commit_and_agent_key() -> None:
    rel = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "semantic-release.yml").read_text(encoding="utf-8"))
    push_on = rel[True]["push"]
    assert "branches" not in push_on
    assert push_on["tags"] == ["v[0-9]+.[0-9]+.[0-9]+"]
    assert rel["concurrency"]["cancel-in-progress"] is False
    assert (REPO_ROOT / "docs" / "agent-signing-public.asc").is_file()

    # Downstream jobs must all pin the exact verified commit_sha.
    expected_ref = "${{ needs.validate-release-tag.outputs.commit_sha }}"
    for job_name in ("contract-tests", "discover-dockerfiles", "publish-github-release"):
        checkout = rel["jobs"][job_name]["steps"][0]
        assert checkout["with"]["ref"] == expected_ref, f"{job_name} must checkout verified commit_sha"

    build_job = rel["jobs"]["build-images"]
    assert build_job["with"]["checkout_ref"] == expected_ref
    assert build_job["with"]["publish_floating_tags"] == "${{ needs.validate-release-tag.outputs.is_latest == 'true' }}"
    assert set(build_job["needs"]) == {"validate-release-tag", "contract-tests", "discover-dockerfiles"}


def test_no_unquoted_expression_injection_in_run_blocks() -> None:
    expr_re = re.compile(r"\$\{\{\s*(inputs|steps|github|matrix)\.")
    for name in ("deploy-to-gcp.yml", "reusable-build.yml", "semantic-release.yml"):
        wf = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
        for job_name, job in wf["jobs"].items():
            for step in job.get("steps", []):
                run = step.get("run", "")
                assert not expr_re.search(run), f"{name}:{job_name}:{step.get('name')} interpolates expression in run:"


def test_workflow_actions_in_modified_workflows_are_sha_pinned() -> None:
    sha_pattern = re.compile(r"^[^@]+@[0-9a-f]{40}$")
    for name in ("deploy-to-gcp.yml", "reusable-build.yml", "semantic-release.yml"):
        wf = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
        for job in wf["jobs"].values():
            for step in job.get("steps", []):
                uses = step.get("uses")
                if uses and not uses.startswith("./"):
                    assert sha_pattern.match(uses), f"{name}: action {uses!r} must be pinned to a 40-char SHA"


@pytest.mark.parametrize("rel_path", ("scripts/verify_image_smoke.py", "scripts/release_verify.py"))
def test_python_scripts_parse_and_meet_floor_and_ceiling(rel_path: str) -> None:
    script = REPO_ROOT / rel_path
    source = script.read_text(encoding="utf-8")
    ast.parse(source)
    assert len(source.splitlines()) <= 1000
    assert 'requires-python = ">=3.12"' in source
