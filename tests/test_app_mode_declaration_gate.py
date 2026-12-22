"""Contract tests for the production App Mode declaration gate."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
ACTION_ROOT = ROOT / ".github/actions/app-mode-prepare"
GATE = ACTION_ROOT / "check-declarations.sh"
ORDER = (
    "producer",
    "prepare",
    "closure-list",
    "closure-guard",
    "closure-check",
    "baseline-list",
    "consumer-list",
    "consumer-guard",
    "app-check",
    "consumer-guard",
)


def test_release_action_uses_the_declaration_patch_for_each_variant() -> None:
    action = yaml.safe_load((ACTION_ROOT / "action.yml").read_text(encoding="utf-8"))
    verify, prepare, offline, assembly, _carrier = action["runs"]["steps"]
    patch = ROOT / "tools/optional-reference-node/candidate/frontend-v1.61.13-declarations.patch"
    digest = hashlib.sha256(patch.read_bytes()).hexdigest()
    assert verify["env"]["FRONTEND_DECLARATION_PATCH_SHA"] == digest
    assert verify["run"].index('= "$FRONTEND_PRODUCT_TREE"') < verify["run"].index(patch.name)
    assert verify["run"].index(patch.name) < verify["run"].index('= "$FRONTEND_TREE"')
    assert GATE.name in prepare["run"]
    compat = ACTION_ROOT / "date-closure-compat.d.mts"
    assert compat.name in prepare["run"]
    assert "NonNullable<Parameters<typeof getDayOfWeek>[2]>" in compat.read_text(encoding="utf-8")
    guard = (ACTION_ROOT / "declaration-guard.cjs").read_text(encoding="utf-8")
    assert "skipLibCheck: false" in guard
    assert "path.relative(modules, dateEntry)" in guard
    assert "resolveDeclaration(dateSpecifier, shim) === dateEntry" in guard
    assert "strict-dependency-root-dropped" in guard
    assert "files: [...snapshot.map(([file]) => file), ...dependencies]" in guard
    declaration_phase = offline["run"].split("stock_package_declarations() {", 1)[1].split("typecheck_stock() {", 1)[0]
    assert declaration_phase.index("check-reference-outputs.cjs") < declaration_phase.index("-b /output/frontend/tsconfig.packages.json")
    assert "/output/frontend --allow-package-generated" in declaration_phase
    assert "stock_phase declarations stock_package_declarations" in offline["run"]
    assert "check-reference-outputs.cjs" not in GATE.read_text(encoding="utf-8")
    assert '--mount "type=bind,source=$work/toolchain,target=/toolchain,readonly"' in offline["run"]
    assert offline["run"].index("stock_phase application /bin/sh") < offline["run"].index("pnpm run build:dist")
    assert 'application_args:["--noEmit","--project","tsconfig.app-mode-declarations.json"]' in assembly["run"]
    assert 'application_node_args:["--no-experimental-webstorage","--max-old-space-size=5632"]' in assembly["run"]
    for name in ("reusable-build.yml", "deploy-to-gcp.yml"):
        workflow = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
        assert "uses: ./.github/actions/app-mode-prepare" in workflow


@pytest.mark.parametrize("fault", [None, "stale-producer", "producer", "closure-guard", "consumer-guard", "app-check"])
def test_production_gate_preserves_checks_and_stops_on_first_failure(tmp_path: Path, fault: str | None) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    gate = tmp_path / GATE.name
    shutil.copyfile(GATE, gate)
    (tmp_path / "frontend").mkdir()
    if fault == "stale-producer":
        (tmp_path / "frontend/packages/design-system/dist-app-mode-types").mkdir(parents=True)
    (tmp_path / "scratch").mkdir()
    fake_node = tmp_path / "node-fixture"
    fake_node.write_text(
        """#!/bin/sh
set -eu
test "$1 $2" = "--no-experimental-webstorage --max-old-space-size=5632"
shift 2
case "$1" in
  */declaration-guard.cjs)
    case "$2" in
      prepare) phase=prepare ;;
      closure) test -s "$5"; phase=closure-guard ;;
      consumer) test -s "$5"; test -s "$6"; phase=consumer-guard ;;
    esac ;;
  */vue-tsc.js)
    case "$2:$3:$4" in
      --project:*/design-system/tsconfig.build.json:--emitDeclarationOnly) phase=producer ;;
      --project:*/strict-closure.json:--listFilesOnly) phase=closure-list ;;
      --project:*/strict-closure.json:--noEmit) phase=closure-check ;;
      --project:*/tsconfig.json:--listFilesOnly) phase=baseline-list ;;
      --project:*/tsconfig.app-mode-declarations.json:--listFilesOnly) phase=consumer-list ;;
      --noEmit:--project:*/tsconfig.app-mode-declarations.json) phase=app-check ;;
      *) exit 95 ;;
    esac ;;
  *) exit 96 ;;
esac
printf '%s\n' "$phase" >> ./trace
printf '%s\n' fixture-output
test "$phase" != "$FAULT" || exit 42
""",
        encoding="utf-8",
        newline="\n",
    )
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-eu", "-c",
         "chmod +x ./node-fixture && sh ./check-declarations.sh ./frontend ./scratch ./node-fixture"],
        cwd=tmp_path,
        env={**os.environ, "FAULT": fault or ""},
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )
    # The production action invokes the gate explicitly through /bin/sh.
    if fault == "stale-producer":
        assert result.returncode == 1
        assert result.stderr.splitlines() == ["NCC_FRONTEND_DECLARATION_FAILURE producer"]
        assert not (tmp_path / "trace").exists()
        return
    assert result.returncode == (42 if fault else 0), result.stderr
    trace = (tmp_path / "trace").read_text(encoding="utf-8").splitlines()
    expected = ORDER[: ORDER.index(fault) + 1] if fault else ORDER
    assert tuple(trace) == expected
    marker = {"producer": "producer", "closure-guard": "guard-closure",
              "consumer-guard": "guard-consumer", "app-check": "application-check"}
    assert result.stderr.splitlines() == ([f"NCC_FRONTEND_DECLARATION_FAILURE {marker[fault]}"] if fault else [])


@pytest.mark.parametrize(("stage", "sample", "visible", "reference_code", "show_code"), [
    ("declarations", "reference-audit", True, "reference-output-not-physical", True),
    ("declarations", "reference-audit", True, "unexpected-raw-code", False),
    ("application", "application-check", True, "reference-output-not-physical", False),
    ("application", "reference-audit", False, "reference-output-not-physical", False),
    ("application", "guard-consumer injected-text", False, "unexpected-raw-code", False),
])
def test_declaration_failure_projects_only_a_scoped_fixed_marker(
    tmp_path: Path, stage: str, sample: str, visible: bool, reference_code: str, show_code: bool,
) -> None:
    bash = os.environ.get("COMFYUI_TEST_BASH") or (shutil.which("bash") if os.name == "posix" else None)
    if bash is None:
        pytest.skip("Bash workflow interpreter unavailable")
    source = yaml.safe_load((ACTION_ROOT / "action.yml").read_text(encoding="utf-8"))["runs"]["steps"][2]["run"]
    function = source[source.index("native_typecheck_marker() {"):source.index("report_typecheck_attribution() {")]
    lines = ["NCC_FRONTEND_TYPECHECK_BEGIN",
             "NCC_FRONTEND_STOCK_PHASE identity started", "NCC_FRONTEND_STOCK_PHASE identity completed",
             "NCC_FRONTEND_STOCK_PHASE declarations started"]
    if stage == "application":
        lines += ["NCC_FRONTEND_STOCK_PHASE declarations completed", "NCC_FRONTEND_STOCK_PHASE application started"]
    lines += ['{"status":"failed","code":"' + reference_code + '"}',
              f"NCC_FRONTEND_DECLARATION_FAILURE {sample}",
              f"NCC_FRONTEND_STOCK_PHASE {stage} failed", "NCC_FRONTEND_TYPECHECK_END"]
    (tmp_path / "messages.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    (tmp_path / "fixture.sh").write_text(
        function + "native_typecheck_marker < ./messages.txt\n", encoding="utf-8", newline="\n",
    )
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-eu", "./fixture.sh"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=8,
    )
    diagnostics = [line for line in result.stdout.splitlines() if line.startswith("Advisory frontend declarations:")]
    assert diagnostics == ([f"Advisory frontend declarations: failed_step={sample}"] if visible else [])
    reference_diagnostics = [line for line in result.stdout.splitlines() if line.startswith("Advisory frontend references:")]
    assert reference_diagnostics == ([f"Advisory frontend references: failure_code={reference_code}"] if show_code else [])


def test_every_image_labels_the_final_patched_frontend_tree() -> None:
    # The qualifier pins the image to the final tree (product patch plus declarations).
    action = yaml.safe_load((ACTION_ROOT / "action.yml").read_text(encoding="utf-8"))
    final_tree = action["runs"]["steps"][0]["env"]["FRONTEND_TREE"]
    product_tree = action["runs"]["steps"][0]["env"]["FRONTEND_PRODUCT_TREE"]
    assert final_tree != product_tree
    for name in ("images/Dockerfile", "images/comfyui-cuda12.8-cudnn9-runtime/Dockerfile",
                 "tools/optional-reference-node/candidate/Dockerfile"):
        dockerfile = (ROOT / name).read_text(encoding="utf-8")
        assert f'io.fardust.comfyui.frontend-tree="{final_tree}"' in dockerfile, name
        assert product_tree not in dockerfile, name


def test_native_cpu_fixture_names_its_user_for_the_mapped_uid() -> None:
    # The fixture runs as the runner's UID, which the image has no passwd entry for.
    action = yaml.safe_load((ROOT / ".github/actions/app-mode-qualify/action.yml").read_text(encoding="utf-8"))
    native = next(step["run"] for step in action["runs"]["steps"] if step["name"].startswith("Verify genuine Core CPU"))
    assert "--env USER=comfy --env LOGNAME=comfy" in native
    # A comment line inside the backslash-continued command would end it early.
    command = native[native.index("docker create --pull=never"):native.index("--whitelist-custom-nodes")]
    assert not [line for line in command.splitlines() if line.lstrip().startswith("#")]
