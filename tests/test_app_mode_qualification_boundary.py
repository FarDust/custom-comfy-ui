"""Portable checks for the App Mode qualification trust boundaries."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ACTIONS = Path(os.path.abspath(__file__)).parents[1] / ".github" / "actions"


def action_steps(name: str) -> list[dict]:
    action = yaml.safe_load((ACTIONS / name / "action.yml").read_text(encoding="utf-8"))
    return action["runs"]["steps"]


def run_step(action: str, name: str) -> str:
    return next(step["run"] for step in action_steps(action) if step["name"] == name)


def test_prepare_capacity_is_measured_after_both_exact_images() -> None:
    toolchain = run_step(
        "app-mode-prepare", "Prepare the approved public runner and toolchain"
    )
    assert re.search(r"mcr\.microsoft\.com/playwright@sha256:[a-f0-9]{64}", toolchain)
    assert toolchain.index(
        'docker pull --platform linux/amd64 "$stock"'
    ) < toolchain.index("df -B1")
    assert toolchain.index(
        'docker pull --platform linux/amd64 "$toolchain"'
    ) < toolchain.index("df -B1")
    assert "root_free >=" in toolchain and "work_free >=" in toolchain


def test_frontend_only_executes_in_scoped_guest_with_isolated_outputs() -> None:
    build = run_step(
        "app-mode-prepare",
        "Fetch only lock-bound packages and build in isolated containers",
    )
    assert (
        "--pull=never" in build
        and "--read-only" in build
        and '--user "$(id -u):$(id -g)"' in build
    )
    assert "--cap-drop ALL" in build and "--security-opt no-new-privileges" in build
    assert 'run_sandbox fetch bridge "$work/fetch-output"' in build
    fetch, offline = build.split("run_sandbox build none", 1)
    assert "--ignore-scripts --ignore-pnpmfile" in fetch
    assert (
        "pnpm install --offline --frozen-lockfile" in offline
        and "vitest run" in offline
    )
    assert "type=bind,source=$work/frontend.tar,target=/source.tar,readonly" in offline
    assert "type=bind,source=$writable,target=/output" in build
    assert (
        'length == 1 and .[0].Source == $path and .[0].Destination == "/output"'
        in build
    )
    assert 'run_sandbox startup-probe bridge "$work/fetch-output"' in fetch
    assert '[[ "$phase" != startup-probe ]] || deadline=30' in fetch
    assert fetch.index("run_sandbox startup-probe bridge") < fetch.index("run_sandbox fetch bridge")
    assert 'docker start --attach "$fixture" 2>&1 >/dev/null' in build
    assert "docker inspect --format '{{.State.Error}}'" in build
    assert not any(
        phrase in build
        for phrase in (
            "$GITHUB_WORKSPACE",
            "$GITHUB_OUTPUT",
            "$GITHUB_ENV",
            "docker.sock",
            "sudo",
            "nsenter",
        )
    )


def test_browser_deps_are_separate_from_frontend_and_join_exact_candidate() -> None:
    prepare = run_step(
        "app-mode-prepare", "Prepare the approved public runner and toolchain"
    )
    browser = run_step(
        "app-mode-qualify",
        "Exercise packaged App Mode with Chromium and a synthetic image",
    )
    assert prepare.count("browser_pkg ") == 3
    assert "openssl dgst -sha512 -binary" in prepare
    assert (
        '--network "container:$fixture"' in browser
        and "$image none true $(cat" in browser
    )
    assert (
        browser.count(
            'test "$(docker inspect --format "$format" "$fixture")" = "$record"'
        )
        == 2
    )
    assert "source=$work/browser,target=/harness,readonly" in browser
    assert "--read-only" in browser and '--user "$uid:$gid"' in browser
    assert 'docker start --attach "$browser" >/dev/null 2>&1' in browser
    assert "settle_browser_exit EXIT" in browser
    assert not any(
        phrase in browser
        for phrase in (
            "$GITHUB_WORKSPACE",
            "docker.sock",
            "sudo",
            "nsenter",
            "build-output",
            "fetch-output",
            "playwright install",
        )
    )


def test_candidate_cannot_supply_a_host_stdout_command_or_writable_bind() -> None:
    cpu = run_step(
        "app-mode-qualify", "Verify genuine Core CPU schemas and native queue"
    )
    assert "--network=none --read-only" in cpu
    assert "source=$data,target=/data,readonly" in cpu
    assert "source=$harness,target=/qa,readonly" in cpu
    assert "python -I /qa/protected-mask-native.py >/dev/null 2>&1" in cpu
    assert "python -I /qa/app-mode-native.py >/dev/null 2>&1" in cpu
    assert "$GITHUB_WORKSPACE" not in cpu


@pytest.mark.parametrize(
    ("phase", "state", "expected_stage", "guest_text", "expected_category"),
    [
        ("fetch", "false 61 false", "node-version", "GLIBC_2.41 not found", "toolchain"),
        ("fetch", "false 64 false", "pnpm-fetch", "ERR_PNPM_FETCH_403", "registry-denied"),
        ("build", "false 137 true", "container-start-or-exit", "no supported marker", "unclassified"),
        ("fetch", "not an inspect receipt", "container-start-or-exit", "unexpected argument", "cli-argument"),
    ],
)
def test_sandbox_failure_reports_only_typed_docker_state_and_fixed_categories(
    phase, state, expected_stage, guest_text, expected_category,
) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    function = source[source.index("report_sandbox_failure() {"):source.index("run_sandbox() {")]
    program = (
        function
        + 'timeout() { printf "%s\\n" "$GUEST_TEXT" "::error::untrusted-workflow-command" "fixture-sensitive"; }\n'
        + 'fixture=owned; report_sandbox_failure "$1" 1 "$2" mount oci-launch\n'
    )
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", program, "sandbox-diagnostic-test", phase, state],
        env={**os.environ, "GUEST_TEXT": guest_text},
        capture_output=True, check=True, text=True, timeout=8,
    )
    assert result.stdout == ""
    assert f"phase={phase} stage={expected_stage} " in result.stderr
    assert f"diagnostic={expected_category} daemon_error=mount attach_stderr=oci-launch\n" in result.stderr
    assert "::" not in result.stderr and "fixture-sensitive" not in result.stderr and guest_text not in result.stderr


@pytest.mark.parametrize(
    ("raw", "category"),
    [
        ("", "none"),
        ("failed to create shim task: OCI runtime create failed: error mounting path", "mount"),
        ("Failed to set up container networking: iptables: permission denied", "network-setup"),
        ("OCI runtime create failed: unable to apply cgroup configuration", "cgroup"),
        ("OCI runtime create failed: executable file not found", "entrypoint"),
        ("::error::untrusted-workflow-command /private/path", "unclassified"),
        ("x" * 16_384 + "\nOCI runtime create failed: error mounting private input", "unclassified"),
    ],
)
def test_start_error_classifier_emits_only_enum_for_a_bounded_sample(raw, category) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    functions = source[source.index("classify_start_error() {"):source.index("report_sandbox_failure() {")]
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", functions + "bounded_start_error"],
        input=raw,
        capture_output=True,
        check=True,
        text=True,
        timeout=8,
    )
    assert result.stdout == f"{category}\n"
    assert result.stderr == ""
