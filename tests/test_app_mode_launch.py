"""Exercise the packaged launcher through its real process entry point."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parents[1]
FEATURE = "COMFYUI_APP_MODE_ENABLED"
DEFAULT_ARGUMENTS = ["--listen", "--port", "7860", "--enable-manager"]


@pytest.fixture
def packaged_runtime(tmp_path: Path) -> tuple[Path, Path]:
    package = tmp_path / "package"
    package.mkdir()
    shutil.copyfile(REPO / "images/app-mode/launch.py", package / "launch.py")
    shutil.copyfile(REPO / "images/app-mode/extra_model_paths.yaml", package / "extra_model_paths.yaml")
    (package / "site").mkdir()
    (package / "site/index.html").write_text("<html></html>", encoding="utf-8")
    core = tmp_path / "core"
    core.mkdir()
    (core / "main.py").write_text(
        "import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8",
    )
    return package, core


def run_launcher(
    runtime: tuple[Path, Path], setting: str | None, *arguments: str,
) -> subprocess.CompletedProcess[str]:
    package, core = runtime
    environment = os.environ.copy()
    environment.pop(FEATURE, None)
    if setting is not None:
        environment[FEATURE] = setting
    return subprocess.run(
        [sys.executable, "-u", str(package / "launch.py"), *arguments],
        cwd=core,
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def test_default_and_rollback_forward_the_same_stock_arguments(packaged_runtime: tuple[Path, Path]) -> None:
    package, _ = packaged_runtime
    cli = ("--gpu-only", "--output-directory", "my-outputs", "--front-end-version", "stock")
    default = run_launcher(packaged_runtime, None, *cli)
    activated = run_launcher(packaged_runtime, "true", "--gpu-only")
    rollback = run_launcher(packaged_runtime, "false", *cli)
    assert default.returncode == activated.returncode == rollback.returncode == 0
    assert json.loads(default.stdout) == json.loads(rollback.stdout) == [*DEFAULT_ARGUMENTS, *cli]
    assert json.loads(activated.stdout) == [
        *DEFAULT_ARGUMENTS, "--gpu-only", "--front-end-root", str(package / "site"),
        "--extra-model-paths-config", str(package / "extra_model_paths.yaml"),
    ]


def test_enabled_preserves_model_config_order_and_existing_arguments(packaged_runtime: tuple[Path, Path]) -> None:
    package, _ = packaged_runtime
    cli = (
        "--extra-model-paths-config", "first.yml", "second.yml",
        "--extra-model-paths-config=third.yml", "--user-directory", "my-profile",
        "--port", "7000", "--cpu",
    )
    result = run_launcher(packaged_runtime, "true", *cli)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        *DEFAULT_ARGUMENTS, *cli, "--front-end-root", str(package / "site"),
        "--extra-model-paths-config", str(package / "extra_model_paths.yaml"),
    ]


@pytest.mark.parametrize("setting", ["", "True", "false ", "1"])
def test_invalid_setting_fails_before_core(packaged_runtime: tuple[Path, Path], setting: str) -> None:
    result = run_launcher(packaged_runtime, setting)
    assert result.returncode != 0
    assert not result.stdout
    assert f"{FEATURE} must be exactly true or false" in result.stderr


@pytest.mark.parametrize("conflict", [
    ("--front-end-root", "other"),
    ("--front-end-root=other",),
    ("--front-end-r", "other"),
    ("--front-end-version", "stock"),
    ("--front-end-ve=stock",),
])
def test_frontend_overrides_fail_when_enabled(
    packaged_runtime: tuple[Path, Path], conflict: tuple[str, ...],
) -> None:
    result = run_launcher(packaged_runtime, "true", *conflict)
    assert result.returncode != 0
    assert not result.stdout
    assert "Remove the explicit frontend override" in result.stderr


@pytest.mark.parametrize("form", ["separate", "equals", "relative", "alias"])
def test_duplicate_packaged_config_fails_when_enabled(
    packaged_runtime: tuple[Path, Path], form: str,
) -> None:
    package, _ = packaged_runtime
    model_config = package / "extra_model_paths.yaml"
    alias = package / "same-config.yaml"
    if form == "alias":
        os.link(model_config, alias)
    arguments = {
        "separate": ["--extra-model-paths-config", "first.yml", str(model_config)],
        "equals": [f"--extra-model-paths-config={model_config}"],
        "relative": ["--extra-model-paths-conf", "../package/extra_model_paths.yaml"],
        "alias": ["--extra-model-paths-config", str(alias)],
    }[form]
    result = run_launcher(packaged_runtime, "true", *arguments)
    assert result.returncode != 0
    assert not result.stdout
    assert "already appends the packaged model-path configuration" in result.stderr


def test_missing_packaged_frontend_fails_closed_while_stock_still_starts(
    packaged_runtime: tuple[Path, Path],
) -> None:
    package, _ = packaged_runtime
    (package / "site/index.html").unlink()
    result = run_launcher(packaged_runtime, "true")
    assert result.returncode != 0
    assert not result.stdout
    assert "missing its frontend or model-path configuration" in result.stderr
    stock = run_launcher(packaged_runtime, "false")
    assert stock.returncode == 0
    assert json.loads(stock.stdout) == DEFAULT_ARGUMENTS


@pytest.mark.parametrize("arguments", [("--",), ("--gpu-only", "--", "--front-end-root", "other"), ("--", "--cpu")])
def test_argument_separator_fails_when_enabled(
    packaged_runtime: tuple[Path, Path], arguments: tuple[str, ...],
) -> None:
    # An argument after "--" is positional and would hide a frontend override from the checks.
    result = run_launcher(packaged_runtime, "true", *arguments)
    assert result.returncode != 0
    assert not result.stdout
    assert "requires options before any argument separator" in result.stderr


def test_argument_separator_passes_through_unchanged_when_disabled(packaged_runtime: tuple[Path, Path]) -> None:
    result = run_launcher(packaged_runtime, "false", "--cpu", "--", "positional")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [*DEFAULT_ARGUMENTS, "--cpu", "--", "positional"]
