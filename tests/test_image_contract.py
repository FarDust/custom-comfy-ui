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
EXPECTED_COMFYUI_COMMIT = "96489a738aa2b10cf8505d63348543d5d9e0595a"


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_private_worker_is_packaged_after_signed_stock_stage(dockerfile: Path) -> None:
    stock, overlay = dockerfile.read_text(encoding="utf-8").split(
        "# The named local build context replaces this empty stage in canonical CI.", 1
    )
    copy = "COPY --from=app-mode-packet /nodes/private_region_worker/ ${ROOT}/custom_nodes/fardust_private_region_worker/"
    app_mode, standard = overlay.split("FROM stock AS standard", 1)
    assert copy not in stock
    assert app_mode.count(copy) == 1
    assert copy not in standard
    assert 'sha256sum --strict -c SHA256SUMS' in app_mode
    prepare = (REPO_ROOT / '.github/actions/app-mode-prepare/action.yml').read_text(encoding='utf-8')
    assert 'git archive --format=tar HEAD:tools/private-region-worker/src/comfy_private_region_worker' in prepare


@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda p: p.relative_to(REPO_ROOT).as_posix())
def test_dockerfile_pins_python312_cuda128_base_and_comfyui_commit(dockerfile: Path) -> None:
    text = dockerfile.read_text(encoding="utf-8")
    assert EXPECTED_BASE in text
    assert EXPECTED_UV_IMAGE in text
    assert f"ARG COMFYUI_COMMIT={EXPECTED_COMFYUI_COMMIT}" in text
    assert "ARG COMFYUI_TAG=v0.48.0" in text
    assert "git checkout master" not in text
    assert "libgl1-mesa-glx" not in text, "Ubuntu 24.04 base requires libgl1, not libgl1-mesa-glx"
    assert "libgl1" in text
    assert "PIP_BREAK_SYSTEM_PACKAGES=1" in text
    assert "--break-system-packages" in text
    assert "/usr/local/lib/libcuda.so" in text
    assert "COPY config/constraints-cu128.txt config/requirements-mounted-manager.txt /tmp/" in text
    assert '-r "${ROOT}/manager_requirements.txt"' in text
    assert "-r /tmp/requirements-mounted-manager.txt" in text
    assert "markdownify==1.2.4" in text
    assert "node registry-install comfyui-model-manager" not in text
    assert "COPY config/requirements-wan-video-wrapper.txt /tmp/" in text
    assert "-r /tmp/requirements-wan-video-wrapper.txt" in text
    assert "https://download.pytorch.org/whl/cu128" in text
    assert "COPY config/extra_model_paths.yaml ${ROOT}/extra_model_paths.yaml" in text
    assert 'ENTRYPOINT ["python", "-u", "main.py", "--listen", "--port", "7860", "--enable-manager"]' in text
    assert "--enable-manager-legacy-ui" not in text
    assert "sys.version_info >= (3, 12)" in text
    assert "torch.__version__ == '2.10.0+cu128'" in text
    assert "torchvision.__version__ == '0.25.0+cu128'" in text
    assert "torchaudio.__version__ == '2.10.0+cu128'" in text
    assert "version('comfyui-manager') == '4.6'" in text
    assert "version('comfyui-frontend-package') == '1.61.13'" in text
    assert "version('comfy-aimdo') == '0.6.2'" in text
    assert "version('comfy-kitchen') == '0.2.43'" in text


@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda p: p.relative_to(REPO_ROOT).as_posix())
def test_both_images_verify_the_cache_patch_after_upstream_revision(dockerfile: Path) -> None:
    text = dockerfile.read_text(encoding="utf-8")
    steps = (
        'test "$(git -C "${ROOT}" rev-parse HEAD)" = "${COMFYUI_COMMIT}"',
        "sha256sum -c /tmp/comfy-cache-patch/before.sha256",
        "git apply --check /tmp/comfy-cache-patch/cache-signature-fragments.patch",
        "git apply /tmp/comfy-cache-patch/cache-signature-fragments.patch",
        "sha256sum -c /tmp/comfy-cache-patch/after.sha256",
        'PYTHONPATH="${ROOT}" python /tmp/comfy-cache-patch/verify_cache_signature.py --cpu',
    )
    positions = [text.index(step) for step in steps]
    assert positions == sorted(positions)

    patch_dir = REPO_ROOT / "images" / "patches" / "comfyui-v0.48.0"
    manifests = [
        dict(
            (filename, digest)
            for digest, filename in (
                line.split() for line in (patch_dir / name).read_text(encoding="utf-8").splitlines()
            )
        )
        for name in ("before.sha256", "after.sha256")
    ]
    before, after = manifests
    expected_files = {"comfy_execution/caching.py", "server.py"}
    assert before.keys() == after.keys() == expected_files
    for filename in expected_files:
        assert re.fullmatch(r"[0-9a-f]{64}", before[filename])
        assert re.fullmatch(r"[0-9a-f]{64}", after[filename])
        assert before[filename] != after[filename]
    for name in (
        "cache-signature-fragments.patch",
        "origin-middleware-dns.patch",
        "verify_cache_signature.py",
        "verify_origin_middleware.py",
    ):
        assert (patch_dir / name).is_file()
    origin_patch = "/tmp/comfy-cache-patch/origin-middleware-dns.patch"
    for command in ("git apply --check", "git apply"):
        assert f"{command} /tmp/comfy-cache-patch/cache-signature-fragments.patch {origin_patch}" in text
    origin_verify = 'python /tmp/comfy-cache-patch/verify_origin_middleware.py "${ROOT}/server.py"'
    assert text.index(origin_verify) > positions[-1]


def test_cuda_dockerfile_preserves_system_comfy_cli() -> None:
    text = (REPO_ROOT / "images" / "comfyui-cuda12.8-cudnn9-runtime" / "Dockerfile").read_text(encoding="utf-8")
    assert "uv pip install --system --break-system-packages" in text
    assert "comfy-cli" in text
    assert "comfy --skip-prompt tracking disable" in text


def test_constraints_pin_official_cu128_wheel_family_and_uv() -> None:
    lines = [
        line.strip()
        for line in (REPO_ROOT / "config" / "constraints-cu128.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert lines == [
        "torch==2.10.0+cu128",
        "torchvision==0.25.0+cu128",
        "torchaudio==2.10.0+cu128",
        "uv==0.12.5",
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
    assert pr_job["if"] == (
        "${{ always() && github.event_name == 'pull_request' && "
        "needs.contract-tests.result == 'success' && needs.discover-dockerfiles.result == 'success' }}"
    )
    assert pr_job["permissions"] == {"contents": "read"}
    assert "contract-tests" in pr_job["needs"]
    pr_build_step = next(s for s in pr_job["steps"] if s["name"] == "Build candidate Docker image without pushing")
    assert "scope=${{ steps.image-name.outputs.name }}" in pr_build_step["with"]["cache-from"]
    assert "scope=${{ steps.image-name.outputs.name }}" in pr_build_step["with"]["cache-to"]
    assert pr_build_step["with"]["labels"].splitlines() == [
        "org.opencontainers.image.revision=${{ github.sha }}",
        "io.fardust.comfyui.pr-head=${{ github.event.pull_request.head.sha }}",
        "io.fardust.comfyui.pr-dockerfile=${{ matrix.dockerfile }}",
    ]
    pr_smoke_step = next(s for s in pr_job["steps"] if s["name"] == "Verify candidate image runtime and CPU HTTP startup")
    assert pr_smoke_step["env"]["LOCAL_TAG"] == "${{ steps.image-name.outputs.local_tag }}"
    assert pr_smoke_step["env"]["COMFYUI_PR_HEAD"] == "${{ github.event.pull_request.head.sha }}"
    assert pr_smoke_step["env"]["COMFYUI_PR_DOCKERFILE"] == "${{ matrix.dockerfile }}"
    assert '"$LOCAL_TAG" --qualify-protected-mask' in pr_smoke_step["run"]

    branch_job = deploy["jobs"]["publish-branch-images"]
    assert branch_job["if"] == "${{ github.event_name != 'pull_request' }}"
    assert branch_job["permissions"] == {"contents": "read", "actions": "read", "id-token": "write"}
    assert branch_job["with"]["checkout_ref"] == "${{ github.sha }}"


def test_reusable_publish_smokes_before_auth_and_pushes_verified_image() -> None:
    reusable = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "reusable-build.yml").read_text(encoding="utf-8"))
    assert "concurrency" not in reusable, "concurrency must be on job level, not workflow_call top level"
    job = reusable["jobs"]["qualify"]
    verifier = reusable["jobs"]["verify-packet"]
    publisher = reusable["jobs"]["publish"]
    assert publisher["concurrency"]["cancel-in-progress"] is False
    assert job["permissions"] == {"contents": "read"}
    assert verifier["permissions"] == {"contents": "read", "actions": "read"}
    assert verifier["needs"] == "qualify"
    assert publisher["permissions"] == {"actions": "read", "id-token": "write"}
    assert publisher["needs"] == "verify-packet"

    wc = reusable[True]["workflow_call"]
    assert "allow_overwrite" not in wc["inputs"]
    assert "publish_floating_tags" not in wc["inputs"]
    assert wc["secrets"]["WIF_PROVIDER"]["required"] is True
    assert wc["secrets"]["GCP_SA_EMAIL"]["required"] is True

    step_names = [s["name"] for s in job["steps"]]
    build_idx = step_names.index("Build one exact overlay for runtime qualification and OCI export")
    smoke_idx = step_names.index("Verify candidate image runtime and CPU HTTP startup before push")
    assert build_idx < smoke_idx < step_names.index("Seal the qualified OCI delta without inherited layers")
    trusted_steps = [step["name"] for step in publisher["steps"]]
    assert "Verify the OCI data and seal the publication approval" in [step["name"] for step in verifier["steps"]]
    assert trusted_steps.index("Validate the independent same-run publication approval") < trusted_steps.index("Google Auth")
    assert trusted_steps.index("Match artifact bytes to the independently approved file hashes") < trusted_steps.index("Google Auth")
    assert {
        step["uses"].split("@", 1)[0] for step in publisher["steps"] if "uses" in step
    } == {"actions/download-artifact", "google-github-actions/auth", "actions/upload-artifact"}
    assert all("uv " not in step.get("run", "") for step in publisher["steps"])
    assert "Prepare the reviewed App Mode frontend" not in trusted_steps
    assert "Qualify the built App Mode image" not in trusted_steps

    # Ensure build-push-action is invoked only once (smoke-tested local image is pushed directly).
    buildx_steps = [s for s in job["steps"] if "docker/build-push-action" in s.get("uses", "")]
    assert len(buildx_steps) == 1
    assert buildx_steps[0]["with"]["push"] is False
    outputs = buildx_steps[0]["with"]["outputs"].splitlines()
    assert outputs[0] == "type=docker"
    assert outputs[1].startswith("type=oci,")


def test_release_workflow_pins_verified_commit_and_serializes_promotion() -> None:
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
    assert set(build_job["needs"]) == {"validate-release-tag", "contract-tests", "discover-dockerfiles"}

    pub_job = rel["jobs"]["publish-github-release"]
    assert pub_job["concurrency"] == {"group": "release-promote", "cancel-in-progress": False}
    assert pub_job["permissions"] == {"contents": "write"}
    pub_steps = {s["name"]: s for s in pub_job["steps"]}
    assert "check-promotion" in pub_steps["Re-verify remote tag identity and live latest eligibility"]["run"]
    assert "git ls-remote origin" in pub_steps["Publish GitHub Release with verified image digests"]["run"]

    promo_job = rel["jobs"]["promote-floating-aliases"]
    assert promo_job["needs"] == ["validate-release-tag", "publish-github-release"]
    assert promo_job["concurrency"] == {"group": "release-alias-promote", "cancel-in-progress": False}
    promo_steps = {s["name"]: s for s in promo_job["steps"]}
    promo_run = promo_steps["Promote floating Artifact Registry aliases via OCI imagetools"]["run"]
    assert "docker buildx imagetools create" in promo_run
    assert "--prefer-index=false" in promo_run
    assert "docker buildx imagetools inspect" in promo_run
    assert "gcloud artifacts docker tags add" not in promo_run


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


@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda p: p.relative_to(REPO_ROOT).as_posix())
def test_dockerfile_packages_gallery_with_both_dependency_locks(dockerfile: Path) -> None:
    text = dockerfile.read_text(encoding="utf-8")
    assert re.search(r"FROM node:24\.23\.0-bookworm-slim@sha256:[0-9a-f]{64} AS output-gallery-web", text)
    steps = (
        "COPY tools/output-gallery/frontend/package.json tools/output-gallery/frontend/package-lock.json ./",
        "npm ci --no-audit --no-fund",
        "COPY tools/output-gallery/frontend/src ./src",
        "RUN npm run build",
        "FROM scratch AS output-gallery-assets",
    )
    assert [text.index(step) for step in steps] == sorted(text.index(step) for step in steps)
    assert "source=tools/output-gallery,target=/tmp/output-gallery" in text
    assert "uv export --project /tmp/output-gallery --locked --no-dev --no-emit-project" in text
    assert "-c /tmp/output-gallery-constraints.txt" in text
    assert "trimesh /tmp/output-gallery" in text
    assert "COPY tools/output-gallery/comfy_extension/__init__.py ${ROOT}/custom_nodes/comfy_output_gallery/__init__.py" in text
    assert "COPY --from=output-gallery-assets / ${ROOT}/custom_nodes/comfy_output_gallery/web/" in text
    assert "ENV COMFY_OUTPUT_GALLERY_ENABLED=false" in text


@pytest.mark.parametrize("workflow", ["deploy-to-gcp.yml", "semantic-release.yml"])
def test_existing_image_contract_jobs_run_the_gallery_suite(workflow: str) -> None:
    steps = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / workflow).read_text(
        encoding="utf-8"
    ))["jobs"]["contract-tests"]["steps"]
    gallery_step = next(step for step in steps if step["name"] == "Run output gallery tests")
    assert gallery_step["working-directory"] == "tools/output-gallery"
    assert gallery_step["run"] == "uv run --locked --python 3.12 pytest -q tests"
