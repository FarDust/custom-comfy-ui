"""Registry egress guard: metadata reads never pull layers.

A `docker pull` transfers every layer of the image and is billed as registry
egress. Workflows that only need the manifest or config read it with
`scripts/image_revision.py`. As decided in docs/adr/comfyui_python312_cuda128_image_adr.md
"""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from workflow_pull_scan import ci_steps, script_pulls, step_pulls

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


def test_missing_label_has_its_own_named_error() -> None:
    with pytest.raises(image_revision.MissingRevisionLabelError):
        image_revision.read_revision(REF, run=runner(json.dumps(config(None))))
    with pytest.raises(image_revision.ImageMetadataError) as caught:
        image_revision.read_revision(REF, run=runner("", 1, "denied"))
    assert not isinstance(caught.value, image_revision.MissingRevisionLabelError)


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


# ---- the scanner itself: every pull spelling must be caught (mutation tests) ----------------

@pytest.mark.parametrize(
    "script",
    [
        "docker pull img",
        "docker image pull img",
        "echo start && docker pull img",
        "if docker pull img; then echo ok; fi",
        "sudo docker pull img",
        "timeout 240 docker pull --platform linux/amd64 img",
        "probe_command 150 docker pull img",
        "FOO=1 docker pull img",
        "docker --config /tmp/c pull img",
        "docker compose pull",
        "docker compose -f stack.yml pull svc",
        "docker-compose pull",
        "docker compose up -d",
        "docker \\\n  pull img",
        "x=$(docker pull img)",
        "x=`docker pull img`",
        "true || docker pull img",
        "cat f | docker pull img",
        "docker run --rm img",
        "docker create img",
        "docker run --pull=always img",
        "docker build --pull .",
        "docker buildx build --pull -t t .",
        "echo \"it's\" ; docker pull img",
        "docker pull 'unbalanced",
        "podman pull img",
    ],
)
def test_scanner_detects_every_pull_variant(script: str) -> None:
    assert script_pulls(script), script


@pytest.mark.parametrize(
    "script",
    [
        "echo 'docker pull img'",
        "# docker pull img",
        "jq -e '.body | contains(\"docker pull \" + $x)' f",
        "docker create --pull=never img",
        "docker run --pull never img",
        "docker buildx imagetools inspect img --format '{{json .Image}}'",
        "docker image inspect x",
        "docker tag a b && docker push b",
        "docker buildx build --load -t t .",
        "docker compose config",
        "printf '%s\\n' docker pull",
    ],
)
def test_scanner_ignores_text_and_metadata_commands(script: str) -> None:
    assert script_pulls(script) == [], script


def test_build_push_action_pull_true_is_a_pull() -> None:
    assert step_pulls({"uses": "docker/build-push-action@abc", "with": {"pull": True}}) == ["build-push-action pull: true"]
    assert step_pulls({"uses": "docker/build-push-action@abc", "with": {"pull": "true"}}) == ["build-push-action pull: true"]
    assert step_pulls({"uses": "docker/build-push-action@abc", "with": {"push": False}}) == []


def test_a_mutated_workflow_file_fails_the_declaration_check(tmp_path: Path) -> None:
    mutated = tmp_path / "mutated.yml"
    mutated.write_text(
        yaml.safe_dump({"jobs": {"j": {"steps": [{"name": "Read label", "run": "set -e\nfoo && sudo docker pull img\n"}]}}}),
        encoding="utf-8",
    )
    assert [step_pulls(step) for step in ci_steps(mutated)] == [["pull"]]


# ---- the repository's CI files ---------------------------------------------------------------

# Pulls that need the image content (the pulled image is run or used as a build base).
# Each entry names the reason; a pull whose result is only inspected is not allowed.
PULL_ALLOWLIST = {
    ("app-mode-r4-candidate.yml", "Assemble the local-only image from the signed carrier"): "builds the candidate FROM the carrier",
    ("app-mode-docker-probe/action.yml", "Qualify Docker startup with the exact pinned toolchain"):
        "runs the pinned toolchain to verify the builder can start the preparation container",
    ("app-mode-prepare/action.yml", "Prepare the approved public runner and toolchain"):
        "runs the pinned toolchain and builds the release candidate FROM the stock carrier",
    ("app-mode-prepare/action.yml", "Load the verified stock carrier and measure capacity"):
        "loads the stock carrier last, after the frontend build, so earlier failures transfer no layers",
}
# Scripts that pull inside Python (a workflow step only calls them), with the reason.
SCRIPT_PULL_ALLOWLIST = {
    "verify_protected_mask_hosted.py": "runs the pinned base image to verify the mounted predicate; called by protected-mask-cpu.yml",
}
CI_FILES = sorted([*WORKFLOWS.glob("*.yml"), *(REPO_ROOT / ".github" / "actions").glob("*/action.yml")])


def ci_file_key(path: Path) -> str:
    if path.name == "action.yml":
        return f"{path.parent.name}/{path.name}"
    return path.name


def test_reusable_publish_resumes_only_the_verified_manifest_without_pulling_layers() -> None:
    workflow = yaml.safe_load((WORKFLOWS / "reusable-build.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["publish"]["steps"]
    assert all(step_pulls(step) == [] for step in steps)
    assert all(not step.get("uses", "").startswith("actions/checkout@") for step in steps)
    run = next(step["run"] for step in steps if step["name"] == "Publish the already qualified OCI manifest and delta")
    assert "expected=\"$(jq -er '.manifest_digest' \"$verified\")\"" in run
    assert "oras manifest fetch --output" in run
    assert "oras blob fetch --descriptor" in run
    assert run.index('elif [[ "$existing" != "$expected" ]]') < run.index("oras blob push")
    assert 'oras manifest fetch --descriptor "$BASE_NAME:$tag"' in run


@pytest.mark.parametrize("path", CI_FILES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_workflow_pulls_are_declared_with_the_reason_the_layers_are_needed(path: Path) -> None:
    for step in ci_steps(path):
        if step_pulls(step):
            key = (ci_file_key(path), step.get("name", "<unnamed>"))
            assert key in PULL_ALLOWLIST, (
                f"{path.name}: step {key[1]!r} pulls an image ({step_pulls(step)}); read metadata with "
                "scripts/image_revision.py or declare why the layers are needed in PULL_ALLOWLIST"
            )


def test_every_allowlisted_pull_still_exists() -> None:
    present = {(ci_file_key(p), s.get("name", "<unnamed>")) for p in CI_FILES for s in ci_steps(p) if step_pulls(s)}
    assert set(PULL_ALLOWLIST) <= present, f"stale allowlist entries: {set(PULL_ALLOWLIST) - present}"


def _pulls_in_python(path: Path) -> bool:
    """True when the script builds an argv list that contains the literal "pull"."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, (ast.List, ast.Tuple)) and len(node.elts) > 1:
            if any(isinstance(e, ast.Constant) and e.value == "pull" for e in node.elts):
                return True
    return False


@pytest.mark.parametrize("script", sorted((REPO_ROOT / "scripts").glob("*.py")), ids=lambda p: p.name)
def test_python_scripts_pull_only_when_declared(script: Path) -> None:
    if _pulls_in_python(script):
        assert script.name in SCRIPT_PULL_ALLOWLIST, f"{script.name} builds a docker pull argv; declare why in SCRIPT_PULL_ALLOWLIST"


def test_script_allowlist_entries_still_pull() -> None:
    for name in SCRIPT_PULL_ALLOWLIST:
        assert _pulls_in_python(REPO_ROOT / "scripts" / name), name
