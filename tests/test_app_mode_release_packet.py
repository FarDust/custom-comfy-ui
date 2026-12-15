"""Verify the same frontend-packet check that runs inside both canonical images."""

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("damage", [None, "extra asset", "changed manifest", "changed node", "changed activation"])
def test_canonical_app_mode_packet_custody(tmp_path: Path, damage: str | None) -> None:
    (tmp_path / "site/assets").mkdir(parents=True)
    (tmp_path / "site/assets/app.js").write_bytes(b"export default 42;")
    (tmp_path / "site/index.html").write_bytes(b"<html></html>")
    (tmp_path / "provenance.json").write_bytes(b'{"synthetic": true}')
    shutil.copyfile(REPO / "tools/optional-reference-node/candidate/COPYING", tmp_path / "COPYING")
    shutil.copyfile(REPO / "images/app-mode/extra_model_paths.yaml", tmp_path / "extra_model_paths.yaml")
    shutil.copyfile(REPO / "images/app-mode/launch.py", tmp_path / "launch.py")
    for directory, source in (
        ("fardust_optional_reference_image", "optional-reference-node"),
        ("fardust_protected_mask", "protected-mask-node"),
    ):
        module = tmp_path / "custom_nodes" / directory / "__init__.py"
        module.parent.mkdir(parents=True)
        shutil.copyfile(REPO / "tools" / source / "comfy_extension/__init__.py", module)

    frontend = sorted([tmp_path / "COPYING", tmp_path / "provenance.json", *(
        asset for asset in (tmp_path / "site").rglob("*") if asset.is_file()
    )])
    manifest = "".join(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  ./{path.relative_to(tmp_path).as_posix()}\n"
        for path in frontend
    ).encode()
    manifest_path = tmp_path / "SHA256SUMS"
    manifest_path.write_bytes(manifest)

    match damage:
        case "extra asset":
            (tmp_path / "site/assets/unverified.js").write_bytes(b"unexpected")
        case "changed manifest":
            manifest_path.write_bytes(manifest + b"invalid")
        case "changed node":
            module.write_bytes(b"unknown content")
        case "changed activation":
            (tmp_path / "extra_model_paths.yaml").write_bytes(b"redirected path")

    result = subprocess.run(
        [
            sys.executable,
            str(REPO / "images/app-mode/verify_packet.py"),
            str(tmp_path),
            hashlib.sha256(manifest).hexdigest(),
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if damage is None:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0
        assert "App Mode packaging verification failed" in result.stderr


def test_canonical_matrix_witnesses_opt_in_before_immutable_release() -> None:
    import yaml

    for file, job in (
        ("deploy-to-gcp.yml", "build-pr-images"),
        ("reusable-build.yml", "qualify"),
    ):
        workflow = yaml.safe_load((REPO / ".github/workflows" / file).read_text(encoding="utf-8"))
        steps = workflow["jobs"][job]["steps"]
        preparer = next(index for index, step in enumerate(steps)
                        if step.get("uses") == "./.github/actions/app-mode-prepare")
        builder = next(index for index, step in enumerate(steps)
                       if step.get("uses", "").startswith("docker/build-push-action"))
        witness = next(index for index, step in enumerate(steps)
                       if step.get("uses") == "./.github/actions/app-mode-qualify")
        assert preparer < builder < witness
        carrier = steps[preparer]["with"]["carrier"]
        assert carrier == "$" + "{{ steps.carrier.outputs.reference }}"
        assert f"stock=docker-image://{carrier}" in steps[builder]["with"]["build-contexts"]
        assert steps[builder]["with"]["target"] == "app-mode-enabled"
        assert steps[builder]["with"]["push"] is False
        assert steps[witness]["with"]["activation"] == "packaged"
        smoke = next(index for index, step in enumerate(steps)
                     if "--verify-app-mode-dark" in step.get("run", ""))
        assert witness < smoke
        assert 'test "$(docker image inspect' in steps[smoke]["run"]
        published = workflow["jobs"].get("publish")
        if published:
            assert workflow["jobs"]["verify-packet"]["needs"] == job
            assert published["needs"] == "verify-packet"
            assert all(
                "docker run " not in step.get("run", "") and
                "docker load " not in step.get("run", "") and
                "pnpm " not in step.get("run", "")
                for step in published["steps"]
            )


def test_native_witness_starts_packaged_app_mode_using_operator_switch() -> None:
    import yaml

    source = REPO / ".github/actions/app-mode-qualify/action.yml"
    action = yaml.safe_load(source.read_text(encoding="utf-8"))
    step = next(item for item in action["runs"]["steps"] if item.get("id") == "native-cpu")
    assert "--env COMFYUI_APP_MODE_ENABLED=true" in step["run"]
    assert "--front-end-root" not in step["run"]
    assert "--extra-model-paths-config" not in step["run"]
