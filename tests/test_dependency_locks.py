"""Contract tests for the root npm lockfile and for credentials in pull-request jobs."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DEPLOY_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "deploy-to-gcp.yml"
PUBLISH_ONLY = "${{ github.event_name != 'pull_request' }}"


def test_root_npm_lock_matches_the_declared_dependencies() -> None:
    declared = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    locked = json.loads((REPO_ROOT / "package-lock.json").read_text(encoding="utf-8"))["packages"][""]
    assert locked["devDependencies"] == declared["devDependencies"]


def test_jobs_that_run_on_pull_requests_use_no_registry_credentials() -> None:
    # Dependabot and fork pull requests receive no Actions secrets, so Google Auth fails there;
    # as decided in docs/adr/comfyui_python312_cuda128_image_adr.md
    jobs = yaml.safe_load(DEPLOY_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    pull_request_jobs = {name: job for name, job in jobs.items() if job.get("if") != PUBLISH_ONLY}
    assert "build-pr-images" in pull_request_jobs
    for name, job in pull_request_jobs.items():
        definition = yaml.safe_dump(job)
        for credential in ("google-github-actions/auth", "secrets.", "reusable-build.yml", "id-token"):
            assert credential not in definition, f"{name} runs on pull requests and uses {credential}"
