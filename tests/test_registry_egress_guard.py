"""Registry egress guard: metadata reads never pull layers.

A `docker pull` transfers every layer of the image and is billed as registry
egress. Workflows that only need the manifest or config read it with
`scripts/image_revision.py`. As decided in docs/adr/comfyui_python312_cuda128_image_adr.md
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
DIGEST = "sha256:" + "a" * 64
REF = f"registry.example/project/repo/image@{DIGEST}"
REVISION = "d" * 40


def load_module() -> ModuleType:
    name = "image_revision_under_test"
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / "image_revision.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


image_revision = load_module()


def config(revision: str | None = REVISION) -> dict:
    labels = {} if revision is None else {image_revision.REVISION_LABEL: revision}
    return {"architecture": "amd64", "os": "linux", "config": {"Labels": labels}, "rootfs": {"type": "layers"}}


def runner(stdout: str = "", returncode: int = 0, stderr: str = "", calls: list | None = None):
    def run(command, **kwargs):
        if calls is not None:
            calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    return run


def test_reads_revision_from_single_image_config() -> None:
    calls: list = []
    assert image_revision.read_revision(REF, run=runner(json.dumps(config()), calls=calls)) == REVISION
    command, kwargs = calls[0]
    assert command[:4] == ["docker", "buildx", "imagetools", "inspect"]
    assert "pull" not in command and "run" not in command
    assert command[-2:] == ["--format", "{{json .Image}}"]
    assert kwargs["timeout"] > 0 and kwargs["check"] is False


def test_reads_revision_from_the_requested_platform_of_an_index() -> None:
    document = {"linux/arm64": config("e" * 40), "linux/amd64": config()}
    assert image_revision.read_revision(REF, run=runner(json.dumps(document))) == REVISION
    assert image_revision.read_revision(REF, platform="linux/arm64", run=runner(json.dumps(document))) == "e" * 40


@pytest.mark.parametrize(
    "stdout, returncode, message",
    [
        (json.dumps(config(None)), 0, "no org.opencontainers.image.revision label"),
        (json.dumps(config("")), 0, "no org.opencontainers.image.revision label"),
        (json.dumps({"linux/arm64": config()}), 0, "no linux/amd64 config"),
        ("{}", 0, "no image config"),
        ("not json", 0, "is not JSON"),
        ("", 1, "exit 1"),
    ],
)
def test_unreadable_or_unlabelled_metadata_fails_explicitly(stdout: str, returncode: int, message: str) -> None:
    with pytest.raises(image_revision.ImageMetadataError, match=message):
        image_revision.read_revision(REF, run=runner(stdout, returncode, "denied"))


def test_timeout_is_an_explicit_failure() -> None:
    def run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    with pytest.raises(image_revision.ImageMetadataError, match="timed out"):
        image_revision.read_revision(REF, run=run)


@pytest.mark.parametrize("reference", ["registry.example/p/r/image:latest", f"image@{DIGEST[:-1]}", ""])
def test_reference_must_be_pinned_by_digest_and_never_reaches_the_registry(reference: str) -> None:
    calls: list = []
    with pytest.raises(image_revision.ImageMetadataError, match="pinned by sha256 digest"):
        image_revision.read_revision(reference, run=runner("{}", calls=calls))
    assert calls == []


def workflow_run_steps(path: Path):
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    for job_name, job in document["jobs"].items():
        for step in job.get("steps", []):
            if "run" in step:
                yield job_name, step.get("name", "<unnamed>"), step["run"]


# Pulls that need the image content (the pulled image is run or used as a build base).
# Each entry names the reason; a pull whose result is only inspected is not allowed.
PULL_ALLOWLIST = {
    ("app-mode-r4-candidate.yml", "Assemble the local-only image from the signed carrier"): "builds the candidate FROM the carrier",
}
# A pull in command position: start of a line, optionally behind `timeout N`, `probe_command N`.
# Comments and quoted text (a jq filter that mentions the command) do not count.
PULL = re.compile(r"^\s*(?:(?:timeout|probe_command)\s+\d+\s+)?docker\s+(?:image\s+)?pull\b", re.MULTILINE)


def test_reusable_publish_reads_the_label_without_pulling_layers() -> None:
    steps = {name: run for _, name, run in workflow_run_steps(WORKFLOWS / "reusable-build.yml")}
    push = steps["Push smoke-verified immutable image or resume verified commit digest"]
    assert not PULL.search(push)
    assert "docker pull" not in re.sub(r"(?m)^\s*#.*$", "", push)
    assert "scripts/image_revision.py" in push
    assert 'scripts/image_revision.py "${BASE_NAME}@${existing_digest}"' in push
    names = [n for _, n, _ in workflow_run_steps(WORKFLOWS / "reusable-build.yml")]
    assert names.index("Verify candidate image runtime and CPU HTTP startup before push") < names.index(
        "Push smoke-verified immutable image or resume verified commit digest"
    ), "uv is installed before the push step that runs the metadata reader"


@pytest.mark.parametrize("workflow", sorted(WORKFLOWS.glob("*.yml")), ids=lambda p: p.name)
def test_workflow_pulls_are_declared_with_the_reason_the_layers_are_needed(workflow: Path) -> None:
    for _, step_name, run in workflow_run_steps(workflow):
        if PULL.search(run):
            assert (workflow.name, step_name) in PULL_ALLOWLIST, (
                f"{workflow.name}: step {step_name!r} pulls an image; read metadata with "
                "scripts/image_revision.py or declare why the layers are needed in PULL_ALLOWLIST"
            )
