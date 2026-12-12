"""Portable checks for the App Mode qualification trust boundaries."""

import re
from pathlib import Path

import yaml

ACTIONS = Path(__file__).resolve().parents[1] / ".github" / "actions"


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
    assert 'docker start --attach "$fixture" >/dev/null 2>&1' in build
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
