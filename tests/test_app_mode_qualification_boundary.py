"""Portable checks for the App Mode qualification trust boundaries."""

import gzip
import hashlib
import json
import os
import re
import shlex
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
    steps = action_steps("app-mode-docker-probe")
    probe = steps[0]
    assert probe["name"] == "Qualify Docker startup with the exact pinned toolchain"
    commands = probe["run"]
    assert re.search(r"mcr\.microsoft\.com/playwright@sha256:[a-f0-9]{64}", commands)
    assert 'probe_command 150 docker pull --platform linux/amd64 "$toolchain"' in commands
    assert 'timeout 240 docker pull --platform linux/amd64 "$toolchain"' in toolchain
    # The billed carrier pull is the last step of the action, after every cheaper check
    # and the frontend build, and capacity is still measured after both exact images.
    assert 'docker pull --platform linux/amd64 "$stock"' not in toolchain and "df -B1" not in toolchain
    names = [step["name"] for step in action_steps("app-mode-prepare")]
    carrier_step = "Load the verified stock carrier and measure capacity"
    assert names[-1] == carrier_step
    assert names.index("Assemble and fingerprint the verified packet") < names.index(carrier_step)
    carrier = run_step("app-mode-prepare", carrier_step)
    assert carrier.index('docker pull --platform linux/amd64 "$stock"') < carrier.index("df -B1")
    floor = "45 * 1024 * 1024 * 1024"
    assert f"root_free >= {floor} && work_free >= {floor}" in carrier
    # The reference is checked before the billed pull, and the digest of both images after it.
    pull = carrier.index('docker pull --platform linux/amd64 "$stock"')
    reference = r'[[ "$stock" =~ ^us-central1-docker\.pkg\.dev/landing-fardust/public-docker/comfyui(-cuda12\.8-cudnn9-runtime)?@sha256:[0-9a-f]{64}$ ]]'
    assert carrier.index(reference) < pull
    assert reference in toolchain
    assert pull < carrier.index('for ref in "$stock" "$toolchain"; do') < carrier.index(
        "(.[0].RepoDigests | index($ref) != null)"
    ) < carrier.index("df -B1")
    assert commands.index("probe_start detached") < commands.index("probe_start attached")
    assert "$GITHUB_ENV" not in commands
    assert "deadline=$(( SECONDS + 210 ))" in commands
    assert "pnpm fetch" not in commands and "pnpm install" not in commands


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
        ("build", "false 66 false", "offline-install", "ERR_PNPM_NO_OFFLINE_TARBALL", "offline-tarball"),
        ("build", "false 66 false", "offline-install", "ERR_PNPM_NO_OFFLINE_META", "offline-metadata"),
        ("build", "false 66 false", "offline-install", "ERR_PNPM_UNEXPECTED_STORE", "unexpected-store"),
        ("build", "false 72 true", "frontend-typecheck", "ERR_PNPM_RECURSIVE_RUN_FIRST_FAIL", "lifecycle"),
        (
            "build", "false 72 false", "frontend-typecheck",
            "FATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory\nELIFECYCLE",
            "v8-heap-limit",
        ),
        ("build", "false 69 false", "metadata-handoff", "no supported marker", "unclassified"),
        ("build", "false 69 false", "metadata-handoff", "PNPM_PUBLIC_METADATA_BYTE_LIMIT", "metadata-capacity"),
        ("build", "false 66 false", "offline-install", "ERR_PNPM_RECURSIVE_RUN_FIRST_FAIL", "lifecycle"),
        ("build", "false 137 true", "container-start-or-exit", "no supported marker", "unclassified"),
        ("fetch", "not an inspect receipt", "container-start-or-exit", "unexpected argument", "cli-argument"),
    ],
)
def test_sandbox_failure_reports_only_typed_docker_state_and_fixed_categories(
    tmp_path, phase, state, expected_stage, guest_text, expected_category,
) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    function = source[source.index("stock_typecheck_rss() {"):source.index("run_sandbox() {")]
    program = (
        function
        + 'timeout() { printf "%s\\n" "$GUEST_TEXT" "::error::untrusted-workflow-command" "fixture-sensitive"; }\n'
        + 'fixture=owned; report_sandbox_failure "$1" 1 "$2" mount oci-launch 0\n'
    )
    script = tmp_path / "sandbox-diagnostic-test.sh"
    script.write_text(program, encoding="utf-8", newline="\n")
    result = subprocess.run(
        [bash, "--noprofile", "--norc", script.as_posix(), phase, state],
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
    functions = source[source.index("classify_start_error() {"):source.index("stock_typecheck_rss() {")]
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


def test_docker_only_probe_keeps_product_sandbox_controls() -> None:
    early = action_steps("app-mode-docker-probe")[0]["run"]
    production = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    for commands in (early, production):
        assert "--read-only --cgroupns private --no-healthcheck" in commands
        assert "--cap-drop ALL --security-opt no-new-privileges" in commands
        assert "--cpus 2 --memory 6g --memory-swap 6g --pids-limit 512" in commands
        assert "--log-driver local --log-opt max-size=2m --log-opt max-file=1 --log-opt compress=false" in commands
        assert "/tmp:rw,nosuid,nodev,size=512m" in commands
        assert "--entrypoint /bin/sh" in commands
    assert 'mkdir -p "$probe/toolchain/node/bin" "$probe/input" "$probe/output"' in early
    assert 'docker start "${args[@]}" "$fixture" 2>&1 >/dev/null' in early
    assert 'docker wait "$fixture" 2>/dev/null' in early
    assert "daemon_layers=%s stderr_layers=%s" in early


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", "none"),
        ("failed to create shim task: OCI runtime create failed: permission denied", "task,runtime,permission"),
        ("failed to initialize logging driver: no such file or directory", "logging,missing"),
        ("::error::sensitive", "unknown"),
        ("x" * 16_384 + "\nfailed to create shim task", "unknown"),
    ],
)
def test_startup_probe_records_fixed_layer_presence_without_raw_text(raw, expected) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = action_steps("app-mode-docker-probe")[0]["run"]
    function = source[source.index("startup_layers() {"):source.index("probe_start() {")]
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", function + "startup_layers"],
        input=raw, capture_output=True, check=True, text=True, timeout=8,
    )
    assert result.stdout == f"{expected}\n"
    assert result.stderr == ""


def test_pr_qualifies_both_runner_images_before_unchanged_native_gates() -> None:
    path = ACTIONS.parent / "workflows" / "deploy-to-gcp.yml"
    jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
    probe = jobs["app-mode-docker-probe"]
    assert "github.event_name == 'pull_request'" in probe["if"]
    assert probe["strategy"] == {
        "fail-fast": False,
        "matrix": {"runner": ["ubuntu-24.04", "ubuntu-26.04"]},
    }
    assert probe["runs-on"] == "${{ matrix.runner }}"
    assert probe["timeout-minutes"] == 4
    assert probe["permissions"] == {"contents": "read"}
    assert probe["steps"][0]["with"] == {
        "persist-credentials": False,
        "ref": "${{ github.sha }}",
    }
    assert probe["steps"][-1]["uses"] == "./.github/actions/app-mode-docker-probe"

    build = jobs["build-pr-images"]
    assert build["runs-on"] == "ubuntu-26.04"
    assert "always()" in build["if"]
    assert "app-mode-docker-probe" in build["needs"]
    gate, checkout = build["steps"][:2]
    assert gate["env"]["PROBE_RESULT"] == "${{ needs.app-mode-docker-probe.result }}"
    assert "exit 1" in gate["run"]
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert any(step.get("uses") == "./.github/actions/app-mode-qualify" for step in build["steps"])
    assert "app-mode-docker-probe" not in jobs["publish-branch-images"]["needs"]


@pytest.mark.parametrize(
    ("action", "name"),
    [
        ("app-mode-docker-probe", "Qualify Docker startup with the exact pinned toolchain"),
        ("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers"),
        ("app-mode-qualify", "Verify genuine Core CPU schemas and native queue"),
        ("app-mode-qualify", "Exercise packaged App Mode with Chromium and a synthetic image"),
    ],
)
def test_owned_container_rejects_invalid_or_unbounded_logger_settings(action, name) -> None:
    source = run_step(action, name)
    assert "--log-driver local --log-opt max-size=2m --log-opt max-file=1 --log-opt compress=false" in source
    checked = re.search(
        r'(\.\[0\]\.HostConfig\.LogConfig\.Type == "local" and\s*'
        r'\(\.\[0\]\.HostConfig\.LogConfig\.Config \|[^\n]+\)) and',
        source,
    )
    assert checked is not None
    jq = shutil.which("jq")
    if jq is None:
        pytest.skip("Docker inspection expression requires jq")
    expected = {"max-size": "2m", "max-file": "1", "compress": "false"}
    for logger, config, valid in (
        ("local", expected, True),
        ("local", {"max-size": "2m", "max-file": "1"}, False),
        ("local", {**expected, "compress": "true"}, False),
        ("local", {**expected, "max-size": "20m"}, False),
        ("local", {**expected, "max-file": "2"}, False),
        ("json-file", expected, False),
    ):
        inspect = [{"HostConfig": {"LogConfig": {"Type": logger, "Config": config}}}]
        result = subprocess.run(
            [jq, "-e", checked.group(1)],
            input=json.dumps(inspect),
            text=True,
            capture_output=True,
            timeout=8,
        )
        assert result.returncode == (0 if valid else 1), result.stderr


def test_offline_install_reuses_virtual_store_at_identical_paths_and_verified_ffmpeg() -> None:
    prepare = run_step("app-mode-prepare", "Prepare the approved public runner and toolchain")
    sandbox = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    fetch, build = sandbox.split("run_sandbox build none", 1)
    assert "ffmpeg-static/releases/download/b6.1.1/ffmpeg-linux-x64.gz" in prepare
    assert "--max-filesize 29354986" in prepare
    assert "bfe8a8fc511530457b528c48d77b5737527b504a3797a9bc4866aeca69c2dffa" in prepare
    assert "e7e7fb30477f717e6f55f9180a70386c62677ef8a4d4d1a5d948f4098aa3eb99" in prepare
    assert prepare.index('sha256sum --status -c -') < prepare.index('gzip -dc -- "$ffmpeg_archive"')
    assert prepare.index('gzip -dc -- "$ffmpeg_archive"') < prepare.index('chmod 0555 "$ffmpeg"')
    assert "curl " not in build and "gzip " not in build
    assert fetch.index('cd /output/frontend') < fetch.index('pnpm fetch --frozen-lockfile --ignore-scripts --ignore-pnpmfile')
    assert 'FFMPEG_BIN' not in fetch
    assert 'cp -a --parents store frontend/node_modules /output' in build
    assert 'test -f /fetch/frontend/node_modules/.modules.yaml' in build
    assert 'test ! -L /fetch/frontend/node_modules' in build
    before_install = build.split("pnpm install --offline --frozen-lockfile --no-trust-lockfile --store-dir /output/store", 1)[0]
    assert 'test "$(git hash-object pnpm-lock.yaml)" = "$FRONTEND_LOCK_BLOB"' in before_install
    assert 'test "$(git hash-object pnpm-workspace.yaml)" = "$FRONTEND_WORKSPACE_BLOB"' in before_install
    assert 'test -x "$FFMPEG_BIN"' in before_install
    assert '--env FFMPEG_BIN=/toolchain/ffmpeg/bin/ffmpeg' in build


@pytest.mark.parametrize("case", ["valid", "overflow", "large-overflow", "truncated", "short", "wrong-digest"])
def test_verified_asset_decompression_rejects_bad_gzip_or_output_bounds(tmp_path, case) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    prepare = run_step("app-mode-prepare", "Prepare the approved public runner and toolchain")
    begin = prepare.index("if ! timeout --kill-after=2 30 gzip")
    end = prepare.index('printf \'FRONTEND_FFMPEG_SHA=', begin)
    script = prepare[begin:end]

    expected = b"pinned fixture\n"
    decoded = {
        "valid": expected,
        "overflow": expected + b"!",
        "large-overflow": expected * 5000,
        "truncated": expected,
        "short": expected[:-1],
        "wrong-digest": b"!" + expected[1:],
    }[case]
    archive = gzip.compress(decoded)
    if case == "truncated":
        archive = archive[:-3]
    (tmp_path / "archive.gz").write_bytes(archive)
    program = (
        'set -euo pipefail\nffmpeg_archive=archive.gz\nffmpeg=asset\nffmpeg_bytes="$1"\nffmpeg_sha="$2"\n'
        'rm() { command stat -c %s "$ffmpeg" > observed-bytes; command rm "$@"; }\n'
    )
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", program + script, "asset-fixture",
         str(len(expected)), hashlib.sha256(expected).hexdigest()],
        capture_output=True,
        check=False,
        cwd=tmp_path,
        text=True,
        timeout=8,
    )
    if case == "valid":
        assert result.returncode == 0, result.stderr
        assert (tmp_path / "asset").read_bytes() == expected
    else:
        assert result.returncode == 1, result.stderr
        assert "Pinned FFmpeg decompression or raw verification failed" in result.stderr
        assert not (tmp_path / "asset").exists()
    assert not (tmp_path / "archive.gz").exists()
    bytes_written = int((tmp_path / "observed-bytes").read_text(encoding="utf-8"))
    assert bytes_written <= len(expected) + 1
    if case in {"overflow", "large-overflow"}:
        assert bytes_written == len(expected) + 1


@pytest.mark.parametrize(
    "case",
    ["public", "only-private", "later-invalid", "symlink", "file-cap", "byte-cap", "entry-cap", "copy-failure"],
)
def test_public_registry_metadata_handoff_is_scoped_and_bounded(tmp_path, case) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    program = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    start = program.index("copy_public_metadata() (")
    end = program.index("  mkdir /output/frontend", start)
    handoff = program[start:end]
    assert program.count("--cache-dir /output/pnpm-cache --registry=https://registry.npmjs.org/") == 3
    assert "copy_public_metadata /fetch /output 16384 805306368 32768 || exit 69" in program

    cache = tmp_path / "fetch" / "pnpm-cache"
    version = cache / "v12"
    target = tmp_path / "build"
    target.mkdir()
    paths = [version / kind / "https%3A+registry.npmjs.org"
             for kind in ("metadata", "metadata-full", "metadata-full-filtered")]
    for path in paths:
        path.mkdir(parents=True)
        if case != "only-private":
            (path / "package.jsonl").write_bytes(b"{}\n")
    for internal in (version / "metadata-private", version / "metadata" / "https%3A+other.example", cache / "dlx"):
        internal.mkdir(parents=True)
        (internal / "private.jsonl").write_bytes(b"private fixture\n")
    (cache / "lockfile-verified.jsonl").write_bytes(b"verdict fixture\n")

    file_limit, byte_limit, entry_limit = 10, 128, 12
    if case == "later-invalid":
        (paths[-1] / "script.sh").write_bytes(b"unexpected file\n")
    shell_env = dict(os.environ)
    if os.name == "nt":
        shell_env["MSYS"] = "winsymlinks:sys"
    if case == "symlink":
        link = subprocess.run(
            [bash, "--noprofile", "--norc", "-c", 'ln -s package.jsonl linked.jsonl && test -L linked.jsonl'],
            capture_output=True, check=False, cwd=paths[0], env=shell_env, text=True, timeout=8,
        )
        if link.returncode != 0:
            pytest.skip("Fixture shell cannot create a recognized symlink")
    if case == "file-cap":
        file_limit = 2
    if case == "byte-cap":
        byte_limit = 8
    if case == "entry-cap":
        entry_limit = 7
        (paths[-1] / "empty-a" / "empty-b").mkdir(parents=True)

    invocation = (
        'copy_receipt="$PWD/copy-receipt"; reject_copy="$4"\n'
        'cp() { printf "copy\\n" >> "$copy_receipt"; '
        'case "$reject_copy:$*" in copy-failure:*metadata-full/*) return 1;; esac; command cp "$@"; }\n'
        'copy_public_metadata "$PWD/fetch" "$PWD/build" "$1" "$2" "$3"'
    )
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", handoff + invocation, "metadata-fixture",
         str(file_limit), str(byte_limit), str(entry_limit), case],
        capture_output=True, check=False, cwd=tmp_path, env=shell_env, text=True, timeout=8,
    )
    kept = sorted(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file())
    expected = sorted((p / "package.jsonl").relative_to(tmp_path / "fetch").as_posix() for p in paths)
    if case == "public":
        assert result.returncode == 0, result.stderr
        assert kept == expected
        assert (tmp_path / "copy-receipt").read_text(encoding="utf-8").splitlines() == ["copy"] * 3
    else:
        assert result.returncode != 0, result.stderr
        assert list(target.iterdir()) == []
        receipt = tmp_path / "copy-receipt"
        if case == "byte-cap":
            assert result.stderr.splitlines().count("PNPM_PUBLIC_METADATA_BYTE_LIMIT") == 1
        if case == "copy-failure":
            assert receipt.read_text(encoding="utf-8").splitlines() == ["copy"] * 2
        else:
            assert not receipt.exists()
    assert result.stdout == ""


def test_frontend_memory_receipt_projects_only_bounded_numeric_fields(tmp_path) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    function = source[source.index("stock_typecheck_rss() {"):source.index("run_sandbox() {")]
    lines = "\n".join([
        "NCC_FRONTEND_MEMORY after-typecheck 150000 500000 0 110000 30000 4000",
        "NCC_FRONTEND_MEMORY after-typecheck 200000 600000 1 150000 40000 5000",
        "NCC_FRONTEND_MEMORY before-typecheck 100000 300000 0 70000 20000 1000",
        "NCC_FRONTEND_MEMORY after-bundle 1 123456789012345678901 1 1 1 0",
        "NCC_FRONTEND_MEMORY after-typecheck 9 9 9 9 invalid 1",
        "NCC_FRONTEND_MEMORY after-typecheck 9 9 9 9 9 9 ::error::untrusted",
        "NCC_FRONTEND_MEMORY unknown 4 4 4 4 4 4",
    ])
    script = tmp_path / "memory-receipt-test.sh"
    script.write_text(
        function
        + 'timeout() { printf "%s\\n" "$GUEST_TEXT"; }\n'
        + 'fixture=owned; report_sandbox_failure build 72 "false 72 true" none none 0',
        encoding="utf-8", newline="\n",
    )
    result = subprocess.run(
        [bash, "--noprofile", "--norc", script.as_posix()],
        env={**os.environ, "GUEST_TEXT": lines}, capture_output=True, text=True, check=True, timeout=8,
    )
    assert result.stdout == ""
    assert result.stderr.splitlines()[1:] == [
        "Advisory frontend compiler: selected=vue-tsc-stock observed=unknown stock_peak_sample_kib=0",
        "Advisory frontend Go: observed=unknown",
        "Advisory frontend Go scavenger: observed=unknown",
        "Advisory frontend V8: observed=unknown",
        "Advisory frontend stock phase: observed=unknown",
        "Advisory frontend memory: checkpoint=before-typecheck current_bytes=100000 "
        "cumulative_peak_bytes=300000 oom_kill_count=0 anon_bytes=70000 file_bytes=20000 shmem_bytes=1000",
        "Advisory frontend memory: checkpoint=after-typecheck current_bytes=200000 "
        "cumulative_peak_bytes=600000 oom_kill_count=1 anon_bytes=150000 file_bytes=40000 shmem_bytes=5000",
    ]


@pytest.mark.parametrize(
    ("stderr_lines", "stdout_lines", "sample", "logs_status", "observation", "rss", "stock_phase"),
    [
        ("", "", "0", 0, "unknown", 0, "unknown"),
        ("banner", "", "125531", 0, "stock-sampled", 125531, "unknown"),
        ("begin,banner", "", "125531", 0, "native-init-observed", 125531, "unknown"),
        ("begin,banner", "", "0", 1, "unknown", 0, "unknown"),
        ("banner,begin", "", "0", 0, "unknown", 0, "unknown"),
        ("begin,end,banner", "", "0", 0, "unknown", 0, "unknown"),
        ("begin,begin,banner", "", "malformed ::error::", 0, "unknown", 0, "unknown"),
        ("banner", "begin,end", "0", 0, "unknown", 0, "unknown"),
        ("begin,end", "banner", "0", 0, "unknown", 0, "unknown"),
        ("begin,ids,idf,end", "", "0", 0, "unknown", 0, "identity status=failed"),
        ("begin,ids,idc,ds,df,end", "", "90", 0, "stock-sampled", 90, "declarations status=failed"),
        ("begin,ids,idc,ds,dc,apps,appf,end", "", "90", 0, "stock-sampled", 90, "application status=failed"),
        ("begin,ids,idc,ds,dc,apps,appc,end", "", "0", 0, "unknown", 0, "application status=completed"),
        ("begin,ids,idc,end", "", "0", 0, "unknown", 0, "unknown"),
        ("begin,ids,idc,ds,dc,end", "", "0", 0, "unknown", 0, "unknown"),
        ("begin,ids,idc", "", "0", 0, "unknown", 0, "identity status=completed"),
        ("begin,ids,idc,ds", "", "0", 0, "unknown", 0, "declarations status=started"),
        ("begin,ids,idc,ds,dc", "", "0", 0, "unknown", 0, "declarations status=completed"),
        ("begin,ids,idc,ds,dc,apps", "", "0", 0, "unknown", 0, "application status=started"),
        ("begin,ids,idc,ds,dc,apps,end", "", "0", 0, "unknown", 0, "unknown"),
        ("begin,ids,idc,apps,appf,end", "", "0", 0, "unknown", 0, "unknown"),
        ("begin,ids,ids,idf,end", "", "0", 0, "unknown", 0, "unknown"),
        ("begin,ids,idc,ds,bad,end", "", "0", 0, "unknown", 0, "unknown"),
        ("begin,end", "ids,idf", "0", 0, "unknown", 0, "unknown"),
    ],
)
def test_typecheck_attribution_reports_only_validated_advisory_fields(
    stderr_lines, stdout_lines, sample, logs_status, observation, rss, stock_phase,
) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    function = source[source.index("stock_typecheck_rss() {"):source.index("report_sandbox_failure() {")]
    markers = {
        "begin": "NCC_FRONTEND_TYPECHECK_BEGIN",
        "end": "NCC_FRONTEND_TYPECHECK_END",
        "banner": "▎ TNB ACTIVE — `typescript` is the tsgo-backed fork",
        "bad": "NCC_FRONTEND_STOCK_PHASE declarations failed ::error::sensitive",
        **{
            f"{short}{state[0]}": f"NCC_FRONTEND_STOCK_PHASE {phase} {state}"
            for short, phase in (("id", "identity"), ("d", "declarations"), ("app", "application"))
            for state in ("started", "completed", "failed")
        },
    }
    stderr = "\n".join(markers[item] for item in stderr_lines.split(",") if item)
    stdout = "\n".join(markers[item] for item in stdout_lines.split(",") if item)
    program = (
        function
        + 'timeout() { printf "%s\\n" "$GUEST_STDOUT"; '
          'printf "%s\\n" "$GUEST_STDERR" "::error::sensitive" >&2; return "$LOGS_STATUS"; }\n'
        + 'fixture=owned; report_typecheck_attribution "$1"'
    )
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-euo", "pipefail", "-s", "--", sample], input=program,
        env={**os.environ, "GUEST_STDERR": stderr, "GUEST_STDOUT": stdout, "LOGS_STATUS": str(logs_status)},
        capture_output=True, check=True, encoding="utf-8", timeout=8,
    )
    assert result.stdout == ""
    assert result.stderr.splitlines() == [
        f"Advisory frontend compiler: selected=vue-tsc-stock observed={observation} stock_peak_sample_kib={rss}",
        "Advisory frontend Go: observed=unknown",
        "Advisory frontend Go scavenger: observed=unknown",
        "Advisory frontend V8: observed=unknown",
        f"Advisory frontend stock phase: observed={stock_phase}",
    ]


@pytest.mark.parametrize("mode", ["valid", "duplicate-observer", "torn", "stock-only", "foreign-pid"])
def test_runtime_footprint_projects_only_native_numeric_samples(mode) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    function = source[source.index("native_typecheck_marker() {"):source.index("report_typecheck_attribution() {")]
    observer = "NCC_FRONTEND_V8_OBSERVER 70"
    gc = "gc 12 @3.41s 2%: 0.1+1+0.5 ms clock, 0+3/2/5+1 ms cpu, 44->52->31 MB, 55 MB goal, 0 MB stacks"
    scav = "scav 0 KiB work (bg), 64 KiB work (eager), 65536 KiB now, 97% util"
    lines = [
        "NCC_FRONTEND_TYPECHECK_BEGIN",
        observer,
        "gc 1 @1s 2%: 0+0+0 ms clock, 0+0/0/0+0 ms cpu, 99->99->99 MB, 99 MB goal, 0 MB stacks",
    ]
    if mode != "stock-only":
        lines.append("▎ TNB ACTIVE — `typescript` is the tsgo-backed fork")
    if mode == "duplicate-observer":
        lines.append(observer)
    sample_pid = 71 if mode == "foreign-pid" else 70
    lines.extend([
        gc,
        scav,
        "NCC_FRONTEND_V8_USAGE 70 688 900 2 8 1300 1700 1200",
        f"NCC_FRONTEND_V8_USAGE {sample_pid} 600 901 3 9 1350 1800 1400",
        "::error::raw diagnostic must not be emitted",
    ])
    if mode == "torn":
        lines.extend(["gc 13 @4.0s", "scav 10 KiB", "NCC_FRONTEND_V8_USAGE 70 800"])
    lines.extend(["NCC_FRONTEND_TYPECHECK_END", gc, "NCC_FRONTEND_V8_USAGE 70 500 600 4 10 1400 1850 1550"])
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-eu", "-c", function + "native_typecheck_marker"],
        input="\n".join(lines) + "\n", capture_output=True, encoding="utf-8", check=True, timeout=8,
    )
    expected = [
        "native-init-observed" if mode != "stock-only" else "unknown",
        "Advisory frontend Go: observed=unknown",
        "Advisory frontend Go scavenger: observed=unknown",
        "Advisory frontend V8: observed=unknown",
        "Advisory frontend stock phase: observed=unknown",
    ]
    if mode not in {"torn", "stock-only"}:
        expected[1] = "Advisory frontend Go: observed=sampled gc_samples=1 live_peak_mib=31 goal_peak_mib=55"
        expected[2] = "Advisory frontend Go scavenger: observed=sampled samples=1 released_peak_kib=65536"
    if mode == "valid":
        expected[3] = (
            "Advisory frontend V8: observed=sampled samples=2 used_peak_bytes=688 allocated_peak_bytes=901 "
            "embedder_peak_bytes=3 backing_peak_bytes=9 sampled_anon_peak_bytes=1400 concurrent_rss_bytes=1350 "
            "concurrent_cgroup_bytes=1800 concurrent_v8_used_bytes=600"
        )
    assert result.stdout.splitlines() == expected and result.stderr == ""


@pytest.mark.parametrize(("mode", "rss"), [
    ("valid", 125531), ("explicit-packages", 134000), ("explicit-app", 145000),
    ("foreign-app", 0), ("failed", 0), ("unrelated", 0), ("malformed", 0),
])
def test_stock_sampler_scopes_rss_and_ignores_failed_queries(tmp_path, mode, rss) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    function = source[source.index("stock_typecheck_rss() {"):source.index("native_typecheck_marker() {")]
    package = "vue-tsc@3.3.11_typescript@6.0.3"
    stock = f"/output/frontend/node_modules/.pnpm/{package}/node_modules/vue-tsc/bin/vue-tsc.js"
    node = "/toolchain/node/bin/node"
    parent = 21 if mode in {"unrelated", "foreign-app"} else 20
    header = "PID PPID RSS COMMAND" if mode != "malformed" else "unexpected header"
    rows = [
        header,
        f"22 {parent} 125531 {node} {stock} -b /output/frontend/tsconfig.packages.json",
        f"20 19 31313 {node} --import /private/path /output/frontend/scripts/vue-tsc-native.ts --noEmit",
        "23 20 999999 unexpected ::error::untrusted",
    ]
    explicit = f"{node} --no-experimental-webstorage --max-old-space-size=4096"
    explicit_app = f"{node} --no-experimental-webstorage --max-old-space-size=5632"
    if mode == "explicit-packages":
        rows.append(f"24 19 134000 {explicit} /output/frontend/node_modules/vue-tsc/bin/vue-tsc.js "
                    "-b /output/frontend/tsconfig.packages.json")
    if mode in {"explicit-app", "foreign-app"}:
        root = "/output/frontend" if mode == "explicit-app" else "/foreign"
        rows.append(f"25 19 145000 {explicit_app} {root}/node_modules/vue-tsc/bin/vue-tsc.js "
                    "--noEmit --project /output/frontend/tsconfig.app-mode-declarations.json "
                    "--tsBuildInfoFile /output/app-mode-types.y0M15UzM/application.tsbuildinfo --pretty false")
    snapshot = "\n".join(rows)
    program = (
        function
        + 'timeout() { test "$*" = "--kill-after=1 1 docker top owned -ww -o pid,ppid,rss,args" || return 92; '
          'printf "%s\\n" "$SNAPSHOT"; test "$MODE" != "failed"; }\n'
        + 'sleep() { printf "done\\n" > "$STATUS"; }\n'
        + 'sample_stock_typecheck owned "$STATUS" 2'
    )
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-euo", "pipefail", "-c", program],
        env={**os.environ, "SNAPSHOT": snapshot, "MODE": mode, "STATUS": str(tmp_path / "status")},
        capture_output=True, check=True, text=True, timeout=8,
    )
    assert result.stdout == f"{rss}\n"
    assert result.stderr == ""


@pytest.mark.parametrize(("failure", "code", "last_checkpoint"), [
    ("none", 0, "after-bundle"),
    ("compiler-identity", 72, "after-typecheck"),
    ("typecheck:packages", 72, "after-typecheck"),
    ("typecheck:app", 72, "after-typecheck"),
    ("build:dist", 68, "after-bundle"),
])
@pytest.mark.parametrize("receipt_error", [
    "none", "return", "sigpipe", "anchor-return", "anchor-sigpipe", "phase-return", "phase-sigpipe",
])
def test_frontend_build_keeps_ordered_typecheck_and_bundle(
    tmp_path, failure, code, last_checkpoint, receipt_error,
) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    start = source.index("record_frontend_memory() (")
    end = source.index("\n' --env FFMPEG_BIN", start)
    cgroup = tmp_path / "cgroup"
    cgroup.mkdir()
    files = {
        "memory.current": "100\n",
        "memory.peak": "200\n",
        "memory.events": "oom_kill 1\n",
        "memory.stat": "anon 70\nfile 20\nshmem 5\n",
    }
    for name, content in files.items():
        (cgroup / name).write_text(content, encoding="utf-8", newline="\n")
    guest = source[start:end].replace("/sys/fs/cgroup", '"$FIXTURE_CGROUP"').replace("/toolchain/node/bin/node", "node")
    guest = guest.replace("/bin/sh /toolchain/app-mode-typecheck/", "declaration_gate_fixture /toolchain/app-mode-typecheck/")
    tools = (
        'node() { if test "$1" = -e; then '
        'test "$# $3" = "3 /output/frontend/node_modules/vue-tsc/bin/vue-tsc.js" || return 90; '
        'test "$FIXTURE_FAIL" != compiler-identity; return "$?"; fi; '
        'test "$1 $2" = "--no-experimental-webstorage --max-old-space-size=4096" || return 92; '
        'if test "$3 $4 $5" = "/toolchain/app-mode-typecheck/check-reference-outputs.cjs /output/frontend --allow-package-generated"; '
        'then : > "$FIXTURE_CONFIG_LOG.reference-audited"; return 0; fi; '
        'test "$3" = /output/frontend/node_modules/vue-tsc/bin/vue-tsc.js && '
        'test -f "$FIXTURE_CONFIG_LOG.reference-audited" || return 92; '
        'test "$# $4 $5" = "5 -b /output/frontend/tsconfig.packages.json" || return 93; '
        'record_fixture_phase typecheck:packages; }\n'
        'record_fixture_phase() { printf "%s\\n" "$1"; '
        'printf "%s=%s|%s|%s|%s|%s\\n" "$1" "--no-experimental-webstorage --max-old-space-size=4096" '
        '"$PNPM_CONFIG_NODE_OPTIONS" "$GODEBUG" '
        '"$GOGC" "$GOMEMLIMIT" >> "$FIXTURE_CONFIG_LOG"; test "$1" != "$FIXTURE_FAIL"; }\n'
        'declaration_gate_fixture() { '
        'test "$*" = "/toolchain/app-mode-typecheck/check-declarations.sh /output/frontend /output node" || return 94; '
        'record_fixture_phase typecheck:app; }\n'
        'pnpm() { test "$*" = "run build:dist" || return 96; '
        'printf "%s\\n" "$2"; '
        'printf "%s=%s|%s|%s|%s\\n" "$2" "$PNPM_CONFIG_NODE_OPTIONS" "$GODEBUG" "$GOGC" "$GOMEMLIMIT" '
        '>> "$FIXTURE_CONFIG_LOG"; '
        'test "$2" != "$FIXTURE_FAIL"; }\n'
    )
    config_marker = tmp_path / "config.log"
    config_marker.touch()
    write_marker = tmp_path / "receipt-write-error"
    emit = (
        'printf() { if { test "$#" -gt 2 && test "$1" = "%s\\n" '
        '&& { test "$FIXTURE_RECEIPT_ERROR" = return || test "$FIXTURE_RECEIPT_ERROR" = sigpipe; }; } '
        '|| { test "$#" -eq 2 && [[ "$2" == NCC_FRONTEND_TYPECHECK_* ]] '
        '&& [[ "$FIXTURE_RECEIPT_ERROR" == anchor-* ]]; } '
        '|| { [[ "$1" == NCC_FRONTEND_STOCK_PHASE* ]] && [[ "$FIXTURE_RECEIPT_ERROR" == phase-* ]]; }; '
        'then : > "$FIXTURE_WRITE_MARKER"; '
        'if [[ "$FIXTURE_RECEIPT_ERROR" == *sigpipe ]]; then kill -s PIPE "$BASHPID"; fi; '
        'return 1; fi; command printf "$@"; }\n'
    )
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-eu", "-c", emit + tools + guest],
        env={
            **os.environ,
            "FIXTURE_CGROUP": str(cgroup),
            "FIXTURE_FAIL": failure,
            "FIXTURE_RECEIPT_ERROR": receipt_error,
            "FIXTURE_WRITE_MARKER": str(write_marker),
            "FIXTURE_CONFIG_LOG": str(config_marker),
            "PNPM_CONFIG_NODE_OPTIONS": "fixture-bundle-setting",
            "GODEBUG": "asyncpreemptoff=1",
            "GOGC": "fixture-go-gc",
            "GOMEMLIMIT": "fixture-go-memory",
        },
        capture_output=True, text=True, check=False, timeout=8,
    )
    lines = result.stdout.splitlines()
    expected = []
    if failure != "compiler-identity":
        expected.append("typecheck:packages")
    if failure not in {"compiler-identity", "typecheck:packages"}:
        expected.append("typecheck:app")
    if failure in {"none", "build:dist"}:
        expected.append("build:dist")
    assert result.returncode == code, result.stderr
    anchors = [line for line in result.stderr.splitlines() if line.startswith("NCC_FRONTEND_TYPECHECK_")]
    assert anchors == ([] if receipt_error.startswith("anchor-") else [
        "NCC_FRONTEND_TYPECHECK_BEGIN", "NCC_FRONTEND_TYPECHECK_END",
    ])
    phases = [line for line in result.stderr.splitlines() if line.startswith("NCC_FRONTEND_STOCK_PHASE ")]
    expected_phases = []
    if not receipt_error.startswith("phase-"):
        for phase, failure_name in (("identity", "compiler-identity"), ("declarations", "typecheck:packages"),
                                    ("application", "typecheck:app")):
            expected_phases.append(f"NCC_FRONTEND_STOCK_PHASE {phase} started")
            failed = failure == failure_name
            expected_phases.append(f"NCC_FRONTEND_STOCK_PHASE {phase} {'failed' if failed else 'completed'}")
            if failed:
                break
    assert phases == expected_phases
    assert [line for line in lines if not line.startswith("NCC_FRONTEND_MEMORY ")] == expected
    config_log = config_marker.read_text(encoding="utf-8").splitlines()
    expected_config = [
        f"{phase}=--no-experimental-webstorage --max-old-space-size=4096"
        "|fixture-bundle-setting|asyncpreemptoff=1|fixture-go-gc|fixture-go-memory"
        for phase in expected if phase.startswith("typecheck:")
    ]
    if "build:dist" in expected:
        expected_config.append("build:dist=fixture-bundle-setting|asyncpreemptoff=1|fixture-go-gc|fixture-go-memory")
    assert config_log == expected_config
    assert lines[:len(expected)] == expected
    assert write_marker.is_file() == (receipt_error != "none")
    if receipt_error in {"return", "sigpipe"}:
        assert lines == expected
        return
    assert lines[len(expected)] == "NCC_FRONTEND_MEMORY before-typecheck 100 200 1 70 20 5"
    assert lines[-1] == f"NCC_FRONTEND_MEMORY {last_checkpoint} 100 200 1 70 20 5"


@pytest.mark.parametrize(("case", "code"), [
    ("locked", 0), ("wrong-vue", 1), ("wrong-peer", 1),
    ("missing-vue", 1), ("missing-peer", 1), ("missing-cli", 1),
    ("malformed-peer", 1),
])
def test_stock_typecheck_guard_reads_actual_cli_peer_metadata(tmp_path, case, code) -> None:
    node = os.environ.get("COMFYUI_TEST_NODE") or shutil.which("node")
    if node is None:
        pytest.skip("Node interpreter unavailable for compiler identity test")
    source = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    begin = source.index("if ! /toolchain/node/bin/node -e", source.index("stock_identity() {"))
    command = source[begin + len("if ! "):source.index("; then", begin)]
    pinned, evaluate, script, signed_cli = shlex.split(command)
    assert pinned == "/toolchain/node/bin/node" and evaluate == "-e"
    assert signed_cli == "/output/frontend/node_modules/vue-tsc/bin/vue-tsc.js"
    modules = tmp_path / "node_modules"
    vue = modules / "vue-tsc"
    compiler = vue / "node_modules" / "typescript"
    cli = vue / "bin" / "vue-tsc.js"
    entries = {
        vue / "package.json": json.dumps({"name": "vue-tsc", "version": "0.0.0" if case == "wrong-vue" else "3.3.11"}),
        compiler / "package.json": "invalid JSON" if case == "malformed-peer" else json.dumps(
            {"name": "typescript", "version": "0.0.0" if case == "wrong-peer" else "6.0.3"},
        ),
        # Top-level metadata is a decoy. The CLI resolves its nested peer here.
        modules / "typescript" / "package.json": '{"name":"typescript","version":"6.0.3"}',
        cli: 'throw new Error("compiler identity check must not run the Vue CLI")',
        compiler / "lib" / "tsc.js": 'throw new Error("compiler identity check must not run TypeScript")',
    }
    missing = {"missing-vue": vue / "package.json", "missing-peer": compiler / "package.json", "missing-cli": cli}
    for path, data in entries.items():
        if path != missing.get(case):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data, encoding="utf-8", newline="\n")
    checked = subprocess.run([node, "-e", script, str(cli)], check=False, capture_output=True, timeout=8)
    assert checked.returncode == code, checked.stderr
    assert checked.stdout == b""


@pytest.mark.parametrize("memory_stat", [
    "anon 1\nfile 2\n",
    "anon 1\nanon 9\nfile 2\nshmem 1\n",
    "anon 1\nfile 2 unexpected\nshmem 1\n",
])
def test_frontend_memory_probe_omits_unavailable_or_duplicate_counters(tmp_path, memory_stat) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    start = source.index("record_frontend_memory() (")
    end = source.index("before_typecheck=", start)
    for name, content in {
        "memory.current": "100\n",
        "memory.peak": "200\n",
        "memory.events": "oom_kill 1\n",
        "memory.stat": memory_stat,
    }.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-eu", "-c", source[start:end]
         + 'record_frontend_memory after-typecheck "$1"', "fixture", str(tmp_path)],
        capture_output=True, text=True, check=True, timeout=8,
    )
    assert result.stdout == ""
    assert result.stderr == ""


def test_app_mode_prepare_build_step_parses_as_bash() -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-n"], input=source, capture_output=True,
        check=False, text=True, timeout=8,
    )
    assert result.returncode == 0, result.stderr


def test_connected_verification_uses_only_signed_inputs_and_keeps_scripts_off() -> None:
    source = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    connected, offline = source.split("run_sandbox build none", 1)
    assert 'ls-tree -r --name-only "$FRONTEND_TREE" -- apps packages tools' in connected
    assert 'package.json "${manifests[@]}" | tar -xf -' in connected
    assert 'pnpm install --lockfile-only --frozen-lockfile --no-trust-lockfile --ignore-scripts --ignore-pnpmfile' in connected
    assert connected.index('rm -f -- /output/pnpm-cache/lockfile-verified.jsonl') < connected.index('pnpm install --lockfile-only')
    assert 'cmp -s pnpm-lock.yaml /input/pnpm-lock.yaml' in connected
    assert 'memo_bytes > 65536' in connected and 'verified_epoch < fetch_started_at' in connected
    assert '.policy.integrityRequired == true and .policy.tarballUrlBinding == true' in connected
    assert '--mount "type=bind,source=$seal,target=/proof,readonly"' in offline
    assert offline.index('accept_verification_seal /proof') < offline.index('pnpm install --offline')
    assert offline.index('sha256sum --status -c "$proof/workspace.sha256"') < offline.index('cd "$neutral"')
    assert offline.index('cd "$neutral"') < offline.index('version="$(pnpm --version)"')
    assert 'neutral="$(mktemp -d /tmp/pnpm-version.XXXXXXXX)"' in offline
    assert 'for directory in / /tmp "$neutral"; do' in offline
    assert "pnpm install --offline --frozen-lockfile --no-trust-lockfile" in offline
    assert "--ignore-scripts" not in offline


@pytest.mark.parametrize("case", ["valid", "stale-job", "changed-lock", "changed-workspace", "changed-manifest",
                                  "changed-policy", "wrong-version", "version-command-failed"])
def test_verification_seal_rejects_custody_drift_before_copy(tmp_path, case) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    start = source.index("accept_verification_seal() {")
    end = source.index("  accept_verification_seal /proof", start)
    helper = source[start:end]

    proof = tmp_path / "proof"
    proof.mkdir()
    package_manifest = b'{"name":"workspace-fixture"}\n'
    (tmp_path / "package.json").write_bytes(package_manifest)
    workspace_receipt = hashlib.sha256(package_manifest).hexdigest() + "  package.json\n"
    manifest_digest = hashlib.sha256(workspace_receipt.encode()).hexdigest()
    policy = b'{"minimumReleaseAge":1440,"integrityRequired":true}\n'
    policy_digest = hashlib.sha256(policy).hexdigest()
    owner, lock, workspace = "1234-1/build/comfy-app-mode.123abcDE", "a" * 40, "b" * 40
    payload = {
        "lockfile-verified.jsonl": b'{"synthetic":"memo fixture"}\n',
        "policy.json": policy,
        "workspace.sha256": workspace_receipt.encode(),
        "identity": ("\n".join([owner, "12.23.0", lock, workspace, manifest_digest, policy_digest]) + "\n").encode(),
    }
    for name, content in payload.items():
        (proof / name).write_bytes(content)
    checks = "".join(f"{hashlib.sha256(content).hexdigest()}  {name}\n" for name, content in payload.items())
    (proof / "SHA256SUMS").write_bytes(checks.encode())

    env = {
        **os.environ,
        "MEMO_OWNER": "1234-2/build/comfy-app-mode.123abcDE" if case == "stale-job" else owner,
        "FRONTEND_LOCK_BLOB": "c" * 40 if case == "changed-lock" else lock,
        "FRONTEND_WORKSPACE_BLOB": "d" * 40 if case == "changed-workspace" else workspace,
        "MANIFEST_DIGEST": manifest_digest,
        "POLICY_DIGEST": policy_digest,
        "FIXTURE_PNPM_VERSION": "12.22.0" if case == "wrong-version" else "12.23.0",
        "FIXTURE_PNPM_STATUS": "2" if case == "version-command-failed" else "0",
        "FIXTURE_PNPM_CWD": str(tmp_path / "identity-cwd"),
    }
    if case == "changed-manifest":
        (tmp_path / "package.json").write_bytes(b'{"name":"another-fixture"}\n')
    if case == "changed-policy":
        (proof / "policy.json").write_bytes(b'{"minimumReleaseAge":0}\n')
    launcher = (
        'pnpm() { test "$1" = --version && test ! -e package.json || return 97; '
        'case "$PWD" in */pnpm-version.*) ;; *) return 97 ;; esac; '
        'printf "%s\\n" "$PWD" > "$FIXTURE_PNPM_CWD"; '
        'printf "%s\\n" "$FIXTURE_PNPM_VERSION"; return "$FIXTURE_PNPM_STATUS"; }\n'
    )
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", launcher + helper
         + 'accept_verification_seal "$PWD/proof" && cp -- proof/lockfile-verified.jsonl accepted.jsonl'],
        capture_output=True, check=False, cwd=tmp_path, env=env, text=True, timeout=8,
    )
    assert result.returncode == (0 if case == "valid" else 1), result.stderr
    assert result.stdout == ""
    assert (tmp_path / "accepted.jsonl").is_file() == (case == "valid")
    if case in {"valid", "wrong-version", "version-command-failed"}:
        neutral_cwd = Path((tmp_path / "identity-cwd").read_text(encoding="utf-8").strip())
        assert neutral_cwd.parent == Path("/tmp")
        assert not neutral_cwd.exists()
    if case == "version-command-failed":
        assert result.stderr == "pnpm version identity command failed (exit 2)\n"


def test_application_typecheck_preserves_the_approved_memory_budget() -> None:
    # The fixed runner budget requires an independent cold build witness.
    commands = run_step("app-mode-prepare", "Fetch only lock-bound packages and build in isolated containers")
    assert commands.count("--max-old-space-size=4096") >= 2
    assert "--max-old-space-size=8192" not in commands
    # The application check needs more than 5 GiB of old space but must leave
    # headroom below the 6 GiB cgroup; see the ADR's typecheck memory budget.
    assert "old_space=5632" in (ACTIONS / "app-mode-prepare" / "check-declarations.sh").read_text(encoding="utf-8")
    assert "--memory 6g --memory-swap 6g" in commands
