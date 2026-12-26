"""Behavioral unit tests for scripts/release_verify.py and scripts/verify_image_smoke.py."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import ModuleType
from zipfile import ZipFile

import httpx
import pytest
from typer.testing import CliRunner

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str, rel_path: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


release_verify = _load_script("release_verify", "scripts/release_verify.py")
smoke = _load_script("verify_image_smoke", "scripts/verify_image_smoke.py")


@pytest.mark.parametrize("qualify", [False, True])
def test_candidate_mask_qualification_follows_current_image_pins(monkeypatch, qualify) -> None:
    calls = []

    def candidate_probe(command, *, timeout):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="{}")

    monkeypatch.setattr(smoke, "verify_static_runtime", lambda *args, **kwargs: {})
    monkeypatch.setattr(smoke, "verify_cpu_http_startup", lambda *args: {})
    monkeypatch.setattr(smoke, "verify_gallery_packaging", lambda *args: {})
    monkeypatch.setattr(smoke, "_run", candidate_probe)
    args = ["local-validate-comfyui:candidate"]
    if qualify:
        args.append("--qualify-protected-mask")
    result = CliRunner().invoke(smoke.app, args)
    assert result.exit_code == 0, result.output
    if qualify:
        assert calls[0][4:] == [
            "--candidate-image", "local-validate-comfyui:candidate", "--expected-core", smoke.EXPECTED_COMFYUI_VERSION,
            "--expected-manager", smoke.EXPECTED_MANAGER_VERSION,
        ]
    else:
        assert calls == []


def test_parse_semver_tag_accepts_strict_v_xyz_and_rejects_others() -> None:
    assert release_verify.parse_semver_tag("v1.4.0") == (1, 4, 0)
    assert release_verify.parse_semver_tag("v0.4.0") == (0, 4, 0)
    for bad in ("1.4.0", "v1.4", "v1.4.0-rc.1", "latest", "v1.4.0;id", "v01.4.0", "v1.04.0", "v1.4.00"):
        with pytest.raises(ValueError):
            release_verify.parse_semver_tag(bad)


def test_extract_validsig_primary_fingerprint_handles_subkey_and_primary() -> None:
    subkey_raw = (
        "[GNUPG:] NEWSIG\n"
        "[GNUPG:] VALIDSIG 21C617BFA48BCF6E424D3C2006E3FD7D04C21F15 2026-12-04 1796365000 0 4 0 22 8 00 "
        "1AF0DEB701E00FAAC58A16388BA5BDD9DF9E6EBD\n"
    )
    assert (
        release_verify.extract_validsig_primary_fingerprint(subkey_raw)
        == "1AF0DEB701E00FAAC58A16388BA5BDD9DF9E6EBD"
    )
    with pytest.raises(RuntimeError, match="VALIDSIG"):
        release_verify.extract_validsig_primary_fingerprint("[GNUPG:] BADSIG 0000\n")


def test_is_strictly_latest_semver_prevents_backport_or_ancestor_rollback() -> None:
    head = "a" * 40
    older = "b" * 40
    assert release_verify.is_strictly_latest_semver("v1.4.0", ["v1.2.3", "v1.3.0", "v1.4.0"], head, head) is True
    # Leading-zero non-canonical tag v099.0.0 must be ignored when ranking valid SemVer tags
    assert release_verify.is_strictly_latest_semver("v2.0.0", ["v099.0.0", "v1.4.0", "v2.0.0"], head, head) is True
    # Older tag version must NOT claim latest even on main HEAD
    assert release_verify.is_strictly_latest_semver("v1.2.4", ["v1.2.3", "v1.3.0", "v1.2.4"], head, head) is False
    # Older ancestor commit must NOT claim latest even with higher version
    assert release_verify.is_strictly_latest_semver("v1.4.0", ["v1.3.0", "v1.4.0"], older, head) is False


def test_verify_github_tag_and_release_enforces_binding_and_non_overwrite() -> None:
    commit = "1" * 40
    tag_sha = "2" * 40

    def _client(tag_payload: dict, release_status: int = 404) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith(f"/git/tags/{tag_sha}"):
                return httpx.Response(200, json=tag_payload)
            if request.url.path.endswith("/releases/tags/v1.4.0"):
                return httpx.Response(release_status, json={"id": 1} if release_status == 200 else {"message": "Not Found"})
            return httpx.Response(500)

        return httpx.Client(transport=httpx.MockTransport(handler))

    good = {
        "tag": "v1.4.0",
        "sha": tag_sha,
        "object": {"sha": commit, "type": "commit"},
        "verification": {"verified": True, "reason": "valid"},
    }
    with _client(good, 404) as c:
        res = release_verify.verify_github_tag_and_release(
            repo="FarDust/custom-comfy-ui", tag="v1.4.0", tag_sha=tag_sha, commit_sha=commit, token="tok", client=c
        )
        assert res.tag == "v1.4.0"

    # Replayed tag object name mismatch
    bad_name = {**good, "tag": "v1.3.0"}
    with _client(bad_name, 404) as c:
        with pytest.raises(RuntimeError, match="Tag object name mismatch"):
            release_verify.verify_github_tag_and_release(
                repo="FarDust/custom-comfy-ui", tag="v1.4.0", tag_sha=tag_sha, commit_sha=commit, token="tok", client=c
            )

    # Mismatched commit SHA
    bad_obj = {**good, "object": {"sha": "9" * 40, "type": "commit"}}
    with _client(bad_obj, 404) as c:
        with pytest.raises(RuntimeError, match="Tag object commit mismatch"):
            release_verify.verify_github_tag_and_release(
                repo="FarDust/custom-comfy-ui", tag="v1.4.0", tag_sha=tag_sha, commit_sha=commit, token="tok", client=c
            )

    # Unverified signature
    bad_sig = {**good, "verification": {"verified": False, "reason": "unsigned"}}
    with _client(bad_sig, 404) as c:
        with pytest.raises(RuntimeError, match="signature verification failed"):
            release_verify.verify_github_tag_and_release(
                repo="FarDust/custom-comfy-ui", tag="v1.4.0", tag_sha=tag_sha, commit_sha=commit, token="tok", client=c
            )

    # Existing GitHub Release -> refuse overwrite
    with _client(good, 200) as c:
        with pytest.raises(RuntimeError, match="already exists"):
            release_verify.verify_github_tag_and_release(
                repo="FarDust/custom-comfy-ui", tag="v1.4.0", tag_sha=tag_sha, commit_sha=commit, token="tok", client=c
            )


def test_build_release_notes_verifies_commit_sha_count_and_digest(tmp_path: Path) -> None:
    commit = "a" * 40
    tag_sha = "b" * 40
    digest = "sha256:" + "c" * 64
    meta = {
        "image_name": "comfyui",
        "version": "1.4.0",
        "tag": "v1.4.0",
        "push": True,
        "registry": "us-central1-docker.pkg.dev",
        "repository": "landing-fardust/public-docker",
        "digest": digest,
        "full_image": "us-central1-docker.pkg.dev/landing-fardust/public-docker/comfyui:1.4.0",
        "full_image_by_digest": f"us-central1-docker.pkg.dev/landing-fardust/public-docker/comfyui@{digest}",
        "all_tags": "us-central1-docker.pkg.dev/landing-fardust/public-docker/comfyui:1.4.0",
        "commit_sha": commit,
        "app_mode": {
            "image_config": "sha256:" + "d" * 64,
            "frontend_manifest_sha256": "e" * 64,
            "carrier_manifest": "sha256:" + "1" * 64,
            "qualification_receipt": "sha256:" + "2" * 64,
            "cpu": True,
            "chromium": True,
        },
    }
    (tmp_path / "build-metadata-comfyui-1.4.0.json").write_text(json.dumps(meta), encoding="utf-8")

    notes = release_verify.build_release_notes(
        metadata_dir=tmp_path,
        expected_tag="v1.4.0",
        expected_version="1.4.0",
        expected_commit_sha=commit,
        expected_tag_sha=tag_sha,
        expected_count=1,
        signer_fpr=release_verify.EXPECTED_AGENT_PRIMARY_FPR,
    )
    assert f"docker pull us-central1-docker.pkg.dev/landing-fardust/public-docker/comfyui@{digest}" in notes
    assert release_verify.EXPECTED_AGENT_PRIMARY_FPR in notes
    assert meta["app_mode"]["image_config"] in notes
    assert meta["app_mode"]["frontend_manifest_sha256"] in notes

    second = tmp_path / "build-metadata-comfyui-cuda12.8-cudnn9-runtime-1.4.0.json"
    second_meta = {**meta, "image_name": "comfyui-cuda12.8-cudnn9-runtime"}
    for damage, expectation in (
        ({"chromium": False}, "CPU and Chromium must both pass"),
        ({"frontend_manifest_sha256": "f" * 64}, "frontend manifest differs"),
    ):
        second_meta["app_mode"] = {**meta["app_mode"], **damage}
        second.write_text(json.dumps(second_meta), encoding="utf-8")
        with pytest.raises(RuntimeError, match=expectation):
            release_verify.build_release_notes(
                metadata_dir=tmp_path,
                expected_tag="v1.4.0",
                expected_version="1.4.0",
                expected_commit_sha=commit,
                expected_tag_sha=tag_sha,
                expected_count=2,
                signer_fpr=release_verify.EXPECTED_AGENT_PRIMARY_FPR,
            )
    second.unlink()

    # Wrong expected count fails
    with pytest.raises(RuntimeError, match="Expected 2"):
        release_verify.build_release_notes(
            metadata_dir=tmp_path,
            expected_tag="v1.4.0",
            expected_version="1.4.0",
            expected_commit_sha=commit,
            expected_tag_sha=tag_sha,
            expected_count=2,
            signer_fpr=release_verify.EXPECTED_AGENT_PRIMARY_FPR,
        )

    # Mismatched commit_sha fails
    meta_bad_commit = {**meta, "commit_sha": "d" * 40}
    (tmp_path / "build-metadata-comfyui-1.4.0.json").write_text(json.dumps(meta_bad_commit), encoding="utf-8")
    with pytest.raises(RuntimeError, match="commit_sha"):
        release_verify.build_release_notes(
            metadata_dir=tmp_path,
            expected_tag="v1.4.0",
            expected_version="1.4.0",
            expected_commit_sha=commit,
            expected_tag_sha=tag_sha,
            expected_count=1,
            signer_fpr=release_verify.EXPECTED_AGENT_PRIMARY_FPR,
        )


@pytest.mark.parametrize(
    ("native_failure", "logs_timeout", "primary_message", "log_message"),
    [
        (None, False, "Mounted custom node route failed: status=404", "IMPORT_TRACEBACK_SENTINEL"),
        ("absent", False, "LoadDA3Model was not registered", "IMPORT_TRACEBACK_SENTINEL"),
        ("absent", True, "LoadDA3Model was not registered", "Container logs unavailable (TimeoutExpired)"),
        ("transport", True, "LoadDA3Model schema request failed (ReadTimeout)", "Container logs unavailable"),
    ],
)
def test_smoke_parsers_and_cleanup_error_propagation(
    monkeypatch: pytest.MonkeyPatch,
    native_failure: str | None,
    logs_timeout: bool,
    primary_message: str,
    log_message: str,
) -> None:
    assert smoke.parse_python_version_tuple("3.12.3 (main, Jan 1 2026)") == (3, 12)
    assert smoke.parse_python_version_tuple("3.13.1") >= (3, 12)
    assert smoke.parse_published_host_port("127.0.0.1:49152\n") == 49152
    with pytest.raises(RuntimeError):
        smoke.parse_published_host_port("")

    commands = []

    def fake_run(cmd: list[str], *, check: bool = True, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
        commands.append(cmd[1])
        if cmd[:2] == ["docker", "run"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="cid123\n", stderr="")
        if cmd[:2] == ["docker", "port"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="127.0.0.1:49152\n", stderr="")
        if cmd[:2] == ["docker", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="true\n", stderr="")
        if cmd[:2] == ["docker", "logs"]:
            if logs_timeout:
                raise subprocess.TimeoutExpired(cmd, timeout)
            return subprocess.CompletedProcess(cmd, 0, stdout="IMPORT_TRACEBACK_SENTINEL\n", stderr="")
        if cmd[:2] == ["docker", "rm"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="rm failed")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url: str) -> httpx.Response:
            if url.endswith("/system_stats"):
                return httpx.Response(
                    200,
                    json={
                        "system": {
                            "python_version": "3.12.3",
                            "pytorch_version": "2.10.0+cu128",
                            "comfyui_version": smoke.EXPECTED_COMFYUI_VERSION,
                        }
                    },
                )
            if native_failure and url.endswith("/smoke_custom_node/ping"):
                return httpx.Response(200, json={"ok": True})
            if url.endswith("/api/v2/manager/version"):
                return httpx.Response(200, text=smoke.EXPECTED_MANAGER_VERSION)
            if url.endswith("/api/features"):
                return httpx.Response(200, json={"extension": {"manager": {"supports_csrf_post": True}}})
            if native_failure and url.endswith("/object_info/LoadDA3Model"):
                if native_failure == "transport":
                    raise httpx.ReadTimeout("fixture timeout")
                return httpx.Response(200, json={})
            return httpx.Response(404, text="not found")

    monkeypatch.setattr(smoke, "_run", fake_run)
    monkeypatch.setattr(smoke, "prepare_hayden_fixture", lambda *_: None)
    monkeypatch.setattr(smoke, "prepare_wan_fixture", lambda _: None)
    monkeypatch.setattr(smoke.httpx, "Client", FakeClient)

    cfg = smoke.SmokeSettings(startup_timeout_s=5.0, poll_interval_s=0.01)
    with pytest.raises(RuntimeError) as excinfo:
        smoke.verify_cpu_http_startup("local:candidate", cfg)
    msg = str(excinfo.value)
    assert primary_message in msg
    assert log_message in msg
    assert "Container cleanup failed" in msg
    assert commands[-2:] == ["logs", "rm"]


@pytest.mark.parametrize("damage", [None, "size", "digest", "entrypoint"])
def test_wan_registry_fixture_requires_exact_archive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, damage: str | None
) -> None:
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("README.md" if damage == "entrypoint" else "__init__.py", "# fixture\n")
    payload = buffer.getvalue()
    requests = []

    @contextmanager
    def stream(method: str, url: str, **kwargs: object):
        requests.append((method, url))
        yield httpx.Response(200, content=payload, request=httpx.Request(method, url))

    monkeypatch.setattr(smoke.httpx, "stream", stream)
    monkeypatch.setattr(smoke, "WAN_ARCHIVE_BYTES", len(payload) - (damage == "size"))
    monkeypatch.setattr(smoke, "WAN_ARCHIVE_SHA256", "0" * 64 if damage == "digest" else sha256(payload).hexdigest())
    destination = tmp_path / "mounted-node"
    errors = {"size": "exceeded", "digest": "pinned digest", "entrypoint": "lacks its entry point"}
    if damage:
        with pytest.raises(RuntimeError, match=errors[damage]):
            smoke.prepare_wan_fixture(destination)
        assert not destination.exists()
    else:
        smoke.prepare_wan_fixture(destination)
        assert (destination / "__init__.py").read_text(encoding="utf-8") == "# fixture\n"
    assert requests == [("GET", smoke.WAN_ARCHIVE_URL)]


@pytest.mark.parametrize(
    ("version", "features", "legacy_status", "failure"),
    [
        ("V4.6", {"supports_csrf_post": True}, 404, None),
        ("V4.5", {"supports_csrf_post": True}, 404, "Expected Manager"),
        ("V3.39.2", {"supports_csrf_post": True}, 404, "Expected Manager"),
        ("V4.6", {}, 404, "Missing or malformed Manager frontend capability"),
        ("V4.6", {"supports_csrf_post": False}, 404, "supports_csrf_post is disabled"),
        ("V4.6", {"supports_csrf_post": True}, 200, "Mounted legacy Manager fixture must be skipped"),
    ],
)
def test_manager_api_requires_v4_ui_and_suppresses_mounted_legacy(
    version: str, features: dict[str, bool], legacy_status: int, failure: str | None
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/manager/version":
            return httpx.Response(200, text=version)
        if request.url.path == "/api/features":
            return httpx.Response(200, json={"extension": {"manager": features}})
        assert request.url.path == smoke.LEGACY_MANAGER_PING_PATH
        return httpx.Response(legacy_status)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        if failure:
            with pytest.raises(RuntimeError, match=failure):
                smoke.verify_manager_api(client, "http://example.test")
        else:
            assert smoke.verify_manager_api(client, "http://example.test") == "V4.6"


@pytest.mark.parametrize(
    ("changed_socket", "reported_type"),
    [(None, None), ("mask", "IMAGE"), ("mask", None), ("inpaint_image", "MASK"), ("inpaint_image", None)],
)
def test_native_node_contract_reports_actual_registered_schemas(
    changed_socket: str | None, reported_type: str | None
) -> None:
    paths = []

    def serve_schema(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        node_id = request.url.path.removeprefix("/object_info/")
        required = {key: ["FIXTURE"] for key in smoke.REQUIRED_NATIVE_NODE_INPUTS[node_id]}
        inputs = {"required": required}
        if node_id == "ZImageFunControlnet":
            inputs["optional"] = {"image": ["IMAGE"], "inpaint_image": ["IMAGE"], "mask": ["MASK"]}
            if changed_socket is not None:
                if reported_type is None:
                    del inputs["optional"][changed_socket]
                else:
                    inputs["optional"][changed_socket] = [reported_type]
        return httpx.Response(200, json={node_id: {"name": node_id, "input": inputs}})

    with httpx.Client(transport=httpx.MockTransport(serve_schema)) as client:
        if changed_socket is not None:
            with pytest.raises(RuntimeError, match=f"requires optional socket {changed_socket} of type"):
                smoke.verify_native_node_schemas(client, "http://example.test")
            return
        result = smoke.verify_native_node_schemas(client, "http://example.test")

    assert {
        "LoadDA3Model",
        "DA3Inference",
        "DA3Render",
        "TextEncodeQwenImage21",
        "QwenImage21Cache",
        "TextGenerateV2",
        "SaveImageAdvanced",
    } <= set(result)
    assert paths == [f"/object_info/{node_id}" for node_id in result]


def test_packaged_private_region_worker_requires_the_live_native_schema() -> None:
    node = 'FarDustPrivateAutomaticRegion'
    inputs = smoke.PRIVATE_REGION_WORKER_INPUTS[node]

    def serve(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f'/object_info/{node}'
        return httpx.Response(200, json={node: {'name': node, 'input': {'required': {key: ['STRING'] for key in inputs}}}})

    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        assert smoke.verify_registered_node_schemas(client, 'http://example.test', smoke.PRIVATE_REGION_WORKER_INPUTS) == [node]


@pytest.mark.parametrize(
    ("status", "payload", "message"),
    [
        (404, {}, "schema returned HTTP 404"),
        (200, {}, "was not registered"),
        (200, {"LoadDA3Model": {"name": "LoadDA3Model"}}, "schema is invalid"),
        (
            200,
            {"LoadDA3Model": {"name": "LoadDA3Model", "input": {"required": {}}}},
            "required inputs mismatch",
        ),
    ],
)
def test_native_node_contract_rejects_missing_or_invalid_schema(status, payload, message) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=payload))
    with httpx.Client(transport=transport) as client, pytest.raises(RuntimeError, match=message):
        smoke.verify_native_node_schemas(client, "http://example.test")


def test_smoke_cleanup_timeout_preserves_primary_error_and_launch_timeout_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    removed: list[str] = []

    def fake_run_launch_timeout(cmd: list[str], *, check: bool = True, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["docker", "run"]:
            raise subprocess.TimeoutExpired(cmd, timeout)
        if cmd[:2] == ["docker", "rm"]:
            removed.append(cmd[-1])
            raise subprocess.TimeoutExpired(cmd, timeout)
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr(smoke, "_run", fake_run_launch_timeout)
    monkeypatch.setattr(smoke, "prepare_hayden_fixture", lambda *_: None)
    monkeypatch.setattr(smoke, "prepare_wan_fixture", lambda _: None)
    cfg = smoke.SmokeSettings(startup_timeout_s=5.0, poll_interval_s=0.01)
    with pytest.raises(RuntimeError) as excinfo:
        smoke.verify_cpu_http_startup("local:candidate", cfg)
    assert len(removed) == 1 and removed[0].startswith("comfyui-smoke-")
    assert "timed out" in str(excinfo.value).lower()
    assert "Container cleanup raised TimeoutExpired" in str(excinfo.value)


@pytest.mark.parametrize(
    ("asset_status", "extension_payload", "error"),
    [
        (404, [], None),
        (401, [], "hide the gallery endpoint"),
        (404, [smoke.GALLERY_SCRIPT_PATH], "omit the gallery"),
    ],
)
def test_smoke_gallery_is_absent_in_the_default_image(asset_status, extension_payload, error) -> None:
    def dispatch(request: httpx.Request) -> httpx.Response:
        if request.url.path == smoke.GALLERY_ASSET_LIST:
            return httpx.Response(asset_status)
        assert request.url.path == "/extensions"
        return httpx.Response(200, json=extension_payload)

    with httpx.Client(transport=httpx.MockTransport(dispatch)) as client:
        if error is None:
            smoke.verify_gallery_default_dark(client, "http://example.invalid")
        else:
            with pytest.raises(RuntimeError, match=error):
                smoke.verify_gallery_default_dark(client, "http://example.invalid")


@pytest.mark.parametrize("enabled", [False, True])
def test_smoke_default_app_mode_does_not_register_optional_nodes(enabled: bool) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={name: {}} if enabled else {})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        if enabled:
            with pytest.raises(RuntimeError, match="must leave App Mode node"):
                smoke.verify_app_mode_default_dark(client, "http://example.invalid")
        else:
            smoke.verify_app_mode_default_dark(client, "http://example.invalid")
