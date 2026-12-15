"""Exercise hosted probe failures without invoking a Docker daemon."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


ACTION = Path(__file__).parents[1] / ".github/actions/app-mode-docker-probe/action.yml"

DOCKER_FIXTURE = r'''
fixture_id=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
id() { printf '1000\n'; }
jq() { cat >/dev/null; }
timeout() {
  local limit="$2"
  [[ "$1" == --kill-after=1 && "$3" == docker ]] || return 95
  shift 2
  printf '%s:%s\n' "$limit" "$2" >>"$COMMANDS"
  "$@"
}
docker() {
  case "$1" in
    version) printf '29.4.2/d329809\n';;
    pull) :;;
    image)
      if [[ "$CASE" == image-timeout ]]; then
        printf 'context canceled ::error::fixture-private\n' >&2
        return 124
      fi
      printf '[]\n';;
    create)
      [[ "$2" == --name && "$3" == comfy-app-probe-*-* ]] || return 96
      if [[ "$CASE" != create-timeout-missing && "$CASE" != image-timeout ]]; then
        printf '%s\n' "$3" >"$CONTAINER"
      fi
      if [[ "$CASE" == create-timeout-* ]]; then
        printf 'partial response ::error::fixture-private\n'
        printf 'context canceled ::error::fixture-private\n' >&2
        return 124
      fi
      printf '%s\n' "$fixture_id";;
    inspect)
      if [[ "$2" == --format ]]; then
        if [[ "$3" == *StartedAt* ]]; then printf 'true 0 false\n'; fi
      elif [[ "$CASE" == inspect-timeout ]]; then
        printf 'context canceled ::error::fixture-private\n' >&2
        return 124
      else
        printf '[]\n'
      fi;;
    start) :;;
    wait) printf '0\n';;
    ps)
      if [[ "$CASE" == create-timeout-unreachable ]]; then return 124; fi
      [[ -f "$CONTAINER" ]] || return 0
      local name label='123-1'
      read -r name <"$CONTAINER"
      if [[ "$CASE" == create-timeout-foreign ]]; then label='456-1'; fi
      if [[ "$3" == --no-trunc ]]; then
        [[ "$5" == "name=^/$name$" || "$5" == "id=$fixture_id" ]] || return 97
        printf '%s %s %s\n' "$fixture_id" "$name" "$label"
        if [[ "$CASE" == create-timeout-ambiguous ]]; then
          printf '%s %s %s\n' "$fixture_id" "$name" "$label"
        fi
      else
        [[ "$4" == "id=$fixture_id" ]] || return 98
        printf '%s\n' "$fixture_id"
      fi;;
    rm)
      [[ "$2" == --force && "$3" == "$fixture_id" ]] || return 99
      rm -- "$CONTAINER";;
    *) return 94;;
  esac
}
'''


@pytest.mark.parametrize(
    ("case", "phase", "cleanup"),
    [
        ("success", None, "retired"),
        ("create-timeout-owned", "create", "retired"),
        ("create-timeout-missing", "create", "not-observed"),
        ("create-timeout-foreign", "create", "unverified"),
        ("create-timeout-ambiguous", "create", "unverified"),
        ("create-timeout-unreachable", "create", "unverified"),
        ("inspect-timeout", "container-inspect", "retired"),
        ("image-timeout", "image-inspect", None),
    ],
)
def test_probe_pre_receipt_keeps_exit_and_only_retires_owned_fixture(tmp_path, case, phase, cleanup):
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = yaml.safe_load(ACTION.read_text(encoding="utf-8"))["runs"]["steps"][0]["run"]
    script = tmp_path / "probe.sh"
    script.write_text(DOCKER_FIXTURE + source, encoding="utf-8", newline="\n")
    commands = tmp_path / "commands"
    container = tmp_path / "container"
    result = subprocess.run(
        [bash, "--noprofile", "--norc", script.as_posix()],
        env={
            **os.environ,
            "RUNNER_TEMP": tmp_path.as_posix(),
            "GITHUB_RUN_ID": "123",
            "GITHUB_RUN_ATTEMPT": "1",
            "CASE": case,
            "COMMANDS": commands.as_posix(),
            "CONTAINER": container.as_posix(),
        },
        capture_output=True,
        check=False,
        text=True,
        timeout=8,
    )
    calls = commands.read_text(encoding="utf-8").splitlines()
    assert "fixture-private" not in result.stdout + result.stderr
    assert result.returncode == (124 if phase else 0), result.stderr
    if phase:
        mode = "both" if phase == "image-inspect" else "detached"
        assert f"mode={mode} phase={phase} exit=124 stderr_layers=timeout" in result.stderr
        assert ("8:image" if phase == "image-inspect" else "12:create") in calls
        assert ("8:inspect" in calls) == (phase == "container-inspect")
        assert "12:start" not in calls
        assert "Docker startup probe:" not in result.stdout
    else:
        assert calls.count("12:create") == calls.count("12:start") == 2
        assert "mode=detached start_exit=0" in result.stdout
        assert "mode=attached start_exit=0" in result.stdout
    if cleanup:
        assert f"Docker startup cleanup: outcome={cleanup}" in result.stderr
    else:
        assert "Docker startup cleanup:" not in result.stderr
    assert ("3:rm" in calls) == (cleanup == "retired")
    assert container.exists() == (cleanup == "unverified")
