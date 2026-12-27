"""Contract tests for the root npm lockfile and for registry credentials in pull-request jobs."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
PUBLISH_ONLY = "${{ github.event_name != 'pull_request' }}"


def test_root_npm_lock_matches_the_declared_dependencies() -> None:
    declared = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    locked = json.loads((REPO_ROOT / "package-lock.json").read_text(encoding="utf-8"))["packages"][""]
    assert locked["devDependencies"] == declared["devDependencies"]


def pull_request_jobs() -> dict[str, dict]:
    """Return every job that a pull request can start, keyed by workflow file and job name."""
    jobs = {}
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        # BaseLoader keeps the "on" key as text; safe_load reads it as the boolean True.
        workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        if not {"pull_request", "pull_request_target"} & set(workflow["on"]):
            continue
        for name, job in workflow["jobs"].items():
            if job.get("if") != PUBLISH_ONLY:
                jobs[f"{path.name}:{name}"] = job
    return jobs


def test_pull_request_jobs_use_no_registry_credentials() -> None:
    # Dependabot and fork pull requests receive no Actions secrets, so Google Auth fails there;
    # as decided in docs/adr/comfyui_python312_cuda128_image_adr.md
    jobs = pull_request_jobs()
    assert {"deploy-to-gcp.yml:build-pr-images", "protected-mask-cpu.yml:cpu-base-smoke"} <= jobs.keys()
    for name, job in jobs.items():
        definition = yaml.safe_dump(job)
        for credential in ("google-github-actions/auth", "secrets.", "reusable-build.yml", "id-token"):
            assert credential not in definition, f"{name} runs on pull requests and uses {credential}"
