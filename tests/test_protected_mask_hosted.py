"""Exercise the hosted CPU carrier contracts without Docker or network."""

from __future__ import annotations

import json
import runpy
import subprocess
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from uuid import UUID

import pytest
from pydantic import SecretStr, ValidationError

ROOT = Path(__file__).resolve().parents[1]
TEST_TOKEN = SecretStr("synthetic-metadata-token")


@pytest.fixture
def hosted():
    module = runpy.run_path(str(ROOT / "scripts/verify_protected_mask_hosted.py"))
    return module["main"].__globals__


def release_documents(hosted):
    example = "test-region-docker.pkg.dev/test-project/public-images/comfyui-cuda12.8-cudnn9-runtime"
    image = f"{example}@{hosted['DIGEST']}"
    references = {
        f"git/ref/tags/{hosted['TAG']}": {"object": {"type": "tag", "sha": hosted["TAG_OBJECT"]}},
        f"git/tags/{hosted['TAG_OBJECT']}": {
            "tag": hosted["TAG"], "object": {"type": "commit", "sha": hosted["REVISION"]},
            "verification": {"verified": True},
        },
        f"releases/{hosted['RELEASE_ID']}": {
            "id": hosted["RELEASE_ID"], "tag_name": hosted["TAG"], "draft": False,
            "prerelease": False, "body": f"Release notes\n\n    Not an image reference\ndocker pull {image}\n",
        },
    }
    return image, references


def test_source_is_resolved_from_pinned_signed_release(hosted, monkeypatch):
    image, docs = release_documents(hosted)
    seen = []

    def metadata(path, token):
        assert token is TEST_TOKEN
        seen.append(path)
        return json.dumps(docs[path]).encode()

    monkeypatch.setitem(hosted, "public_json", metadata)
    assert hosted["resolve_release_image"](TEST_TOKEN) == image
    assert seen == [hosted["REF_PATH"], hosted["TAG_PATH"], hosted["RELEASE_PATH"]]


@pytest.mark.parametrize("change", ["moved-tag", "bad-signature", "ambiguous-image", "mutable-tag"])
def test_untrusted_or_ambiguous_release_ref_fails(hosted, monkeypatch, change):
    image, docs = release_documents(hosted)
    if change == "moved-tag":
        docs[f"git/ref/tags/{hosted['TAG']}"]["object"]["sha"] = "0" * 40
    elif change == "bad-signature":
        docs[f"git/tags/{hosted['TAG_OBJECT']}"]["verification"]["verified"] = False
    elif change == "ambiguous-image":
        docs[f"releases/{hosted['RELEASE_ID']}"]["body"] += f"docker pull {image}\n"
    else:
        docs[f"releases/{hosted['RELEASE_ID']}"]["body"] = f"docker pull {image.split('@')[0]}:latest"
    monkeypatch.setitem(hosted, "public_json", lambda path, token: json.dumps(docs[path]).encode())
    with pytest.raises((RuntimeError, ValidationError)):
        hosted["resolve_release_image"](TEST_TOKEN)


@pytest.mark.parametrize("status", [302, 401, 403])
def test_metadata_stays_on_pinned_github_get_and_sanitizes_refusals(hosted, monkeypatch, status):
    sent = []

    def build_fake_opener(proxy, redirect):
        assert proxy.proxies == {}
        assert redirect.redirect_request(None, None, 302, "", None, "https://other.invalid/") is None

        def get(request, *, timeout):
            sent.append(request.full_url)
            assert request.get_method() == "GET"
            assert request.get_header("Authorization") == f"Bearer {TEST_TOKEN.get_secret_value()}"
            assert timeout == 10
            raise HTTPError(request.full_url, status, "upstream response contains synthetic-metadata-token", {},
                            BytesIO(b"synthetic-metadata-token"))

        return SimpleNamespace(open=get)

    monkeypatch.setitem(hosted, "build_opener", build_fake_opener)
    with pytest.raises(RuntimeError, match=rf"HTTP {status}") as error:
        hosted["public_json"](hosted["REF_PATH"], TEST_TOKEN)
    assert sent == [f"{hosted['GITHUB_API']}/{hosted['REF_PATH']}"]
    assert TEST_TOKEN.get_secret_value() not in str(error.value)
    assert error.value.__suppress_context__


def test_metadata_request_outside_allowlist_never_opens_connection(hosted, monkeypatch):
    def never_open(*args):
        pytest.fail("A non-allowlisted metadata path initiated a request")

    monkeypatch.setitem(hosted, "build_opener", never_open)
    with pytest.raises(RuntimeError, match="outside the pinned allowlist"):
        hosted["public_json"]("https://other.invalid", TEST_TOKEN)


def test_metadata_token_is_read_from_input_without_export_to_children(hosted, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(hosted["sys"], "stdin", SimpleNamespace(buffer=BytesIO(TEST_TOKEN.get_secret_value().encode())))
    assert hosted["metadata_token"]() == TEST_TOKEN
    assert "GITHUB_TOKEN" not in hosted["os"].environ

    monkeypatch.setenv("GITHUB_TOKEN", TEST_TOKEN.get_secret_value())
    with pytest.raises(RuntimeError, match="standard input only"):
        hosted["metadata_token"]()


@pytest.mark.parametrize("value", [b"", b"bad\r\nheader", b"x" * (16 * 1024 + 1)])
def test_empty_malformed_or_oversized_metadata_token_fails_closed(hosted, monkeypatch, value):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(hosted["sys"], "stdin", SimpleNamespace(buffer=BytesIO(value)))
    with pytest.raises(RuntimeError, match="missing or malformed"):
        hosted["metadata_token"]()


def test_metadata_failure_precedes_any_docker_work(hosted, monkeypatch):
    empty_config = SimpleNamespace(is_symlink=lambda: False, iterdir=lambda: iter(()))
    monkeypatch.setitem(hosted, "HostedSettings", lambda: SimpleNamespace(docker_config=empty_config))
    monkeypatch.setitem(hosted, "metadata_token", lambda: TEST_TOKEN)

    def metadata_refused(token):
        assert token is TEST_TOKEN
        raise RuntimeError("GitHub release metadata access was refused (HTTP 403)")

    def never_docker(*args):
        pytest.fail("Docker was reached after metadata admission failed")

    monkeypatch.setitem(hosted, "resolve_release_image", metadata_refused)
    monkeypatch.setitem(hosted, "docker", never_docker)
    with pytest.raises(RuntimeError, match="metadata access was refused"):
        hosted["main"]()


def test_storage_refusal_precedes_image_import(hosted, monkeypatch):
    def insufficient_space(*args):
        raise RuntimeError("insufficient storage")

    def never_spawn(*args, **kwargs):
        pytest.fail("Image import started before a successful disk check")

    monkeypatch.setitem(hosted, "require_storage", insufficient_space)
    monkeypatch.setattr(subprocess, "Popen", never_spawn)
    with pytest.raises(RuntimeError, match="insufficient storage"):
        hosted["pull_image"]("synthetic-image", Path("synthetic-storage"))


def test_loaded_image_requires_revision_and_platform(hosted, monkeypatch):
    reference = "example"
    image = {
        "Id": hosted["CONFIG"], "Os": "linux", "Architecture": "amd64", "Size": 42,
        "RepoDigests": [reference], "Config": {"Labels": {"org.opencontainers.image.revision": hosted["REVISION"]}},
    }
    monkeypatch.setitem(hosted, "docker", lambda *args: json.dumps([image]))
    assert hosted["check_loaded_image"](reference) == 42
    image["Architecture"] = "arm64"
    with pytest.raises(RuntimeError, match="identity, platform or revision"):
        hosted["check_loaded_image"](reference)


def test_candidate_uses_loaded_image_and_exact_checkout_without_registry_or_token(hosted, monkeypatch):
    revision = "a" * 40
    pr_head = "c" * 40
    dockerfile = "images/comfyui-cuda12.8-cudnn9-runtime/Dockerfile"
    config = "sha256:" + "b" * 64
    local_tag = "local-validate-comfyui-cuda12.8-cudnn9-runtime:candidate"
    labels = {
        "org.opencontainers.image.revision": revision,
        "io.fardust.comfyui.pr-head": pr_head,
        "io.fardust.comfyui.pr-dockerfile": dockerfile,
    }
    calls = []
    image = {
        "Id": config, "Os": "linux", "Architecture": "amd64", "Size": 42,
        "Config": {"Labels": labels},
    }

    def fake_docker(*args):
        calls.append(args)
        assert args == ("image", "inspect", local_tag)
        return json.dumps([image])

    def unexpected(*args):
        pytest.fail("Candidate path must not use release credentials or import a registry image")

    def fixture(image_id, core, manager):
        assert (image_id, core, manager) == (config, "0.48.0", "V4.6")
        receipt = queue_document()
        receipt.update(comfy_version=core, manager_version=manager)
        return hosted["verify_queue_receipt"](json.dumps(receipt), core, manager)

    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_SHA", revision)
    monkeypatch.setenv("COMFYUI_PR_HEAD", pr_head)
    monkeypatch.setenv("COMFYUI_PR_DOCKERFILE", dockerfile)
    monkeypatch.setitem(hosted, "docker", fake_docker)
    monkeypatch.setitem(hosted, "docker_storage", lambda: Path("/synthetic"))
    monkeypatch.setitem(hosted, "require_storage", lambda *args: 32 * hosted["GIB"])
    monkeypatch.setitem(hosted, "require_host_memory", lambda: None)
    monkeypatch.setitem(hosted, "pull_image", unexpected)
    monkeypatch.setitem(hosted, "metadata_token", unexpected)
    monkeypatch.setitem(hosted, "run_fixture", fixture)
    result = hosted["qualify_candidate"](local_tag, "0.48.0", "V4.6")
    assert result["config_digest"] == config
    assert result["candidate_checkout_revision"] == revision
    assert result["candidate_pr_head"] == pr_head
    assert result["candidate_dockerfile"] == dockerfile
    assert result["docker_root_dir"] == str(Path("/synthetic"))
    assert result["docker_free_bytes"] == 32 * hosted["GIB"]
    assert result["docker_minimum_free_bytes"] == 20 * hosted["GIB"]
    assert result["manager_version"] == "V4.6"
    assert calls == [("image", "inspect", local_tag)]

    for label in labels:
        before = labels[label]
        labels[label] = "d" * 40
        with pytest.raises(RuntimeError, match="matrix provenance is wrong"):
            hosted["qualify_candidate"](local_tag, "0.48.0", "V4.6")
        labels[label] = before

    monkeypatch.setenv("COMFYUI_PR_DOCKERFILE", "images/Dockerfile")
    with pytest.raises(RuntimeError, match="local image tag for the selected pull-request Dockerfile"):
        hosted["qualify_candidate"](local_tag, "0.48.0", "V4.6")


def test_candidate_and_released_receipts_cannot_satisfy_each_other(hosted):
    released = queue_document()
    candidate = dict(released, comfy_version="0.48.0", manager_version="V4.6")
    assert hosted["verify_queue_receipt"](json.dumps(released)).manager_version == "V4.5"
    assert hosted["verify_queue_receipt"](json.dumps(candidate), "0.48.0", "V4.6").manager_version == "V4.6"
    for record, expected in ((released, ("0.48.0", "V4.6")), (candidate, ("0.47.0", "V4.5"))):
        with pytest.raises(RuntimeError, match="expected ComfyUI and Manager versions"):
            hosted["verify_queue_receipt"](json.dumps(record), *expected)


@pytest.mark.parametrize("with_ack", [True, False])
def test_cleanup_recovers_only_exact_owned_container(hosted, monkeypatch, with_ack):
    container = "a" * 64
    scope = hosted["ContainerScope"]("test-owner", "test-container", create_attempted=True)
    if with_ack:
        scope.record_creation(container)
    calls = []
    listings = iter((container, "") if with_ack else ("", container, ""))
    inspections = iter((True, False) if with_ack else (False, True, True, False))

    def fake_docker(*args):
        calls.append(args)
        if args[:2] == ("container", "ls"):
            assert args[-1] == f"label={scope.label}"
            return next(listings)
        if args[:2] == ("container", "inspect"):
            assert args[-1] in (scope.name, container)
            if next(inspections):
                return f"{container} /{scope.name} {scope.owner}"
            raise subprocess.CalledProcessError(1, args, stderr="No such container")
        assert args == ("container", "rm", "--force", container)
        return container

    monkeypatch.setitem(hosted, "docker", fake_docker)
    monkeypatch.setattr(hosted["time"], "sleep", lambda _: None)
    hosted["cleanup_container"](scope)
    assert scope.container_id == container
    assert calls[-3][2:] == ("--force", container)
    assert calls[-2][-1] == container
    assert calls[-1][-1] == f"label={scope.label}"


def test_conflicting_label_never_deletes_an_alias(hosted, monkeypatch):
    scope = hosted["ContainerScope"]("test-owner", "test-container", create_attempted=True)
    scope.record_creation("a" * 64)

    def fake_docker(*args):
        assert args[:2] == ("container", "ls")
        return "b" * 64

    monkeypatch.setitem(hosted, "docker", fake_docker)
    with pytest.raises(RuntimeError, match="different container ID"):
        hosted["cleanup_container"](scope)


def test_lost_ack_with_no_container_readback_remains_unknown(hosted, monkeypatch):
    scope = hosted["ContainerScope"]("test-owner", "test-container", create_attempted=True)
    calls = []

    def fake_docker(*args):
        calls.append(args)
        if args[:2] == ("container", "ls"):
            return ""
        assert args[:2] == ("container", "inspect")
        assert args[-1] == scope.name
        raise subprocess.CalledProcessError(1, args, stderr="No such container")

    monkeypatch.setitem(hosted, "docker", fake_docker)
    monkeypatch.setattr(hosted["time"], "sleep", lambda _: None)
    with pytest.raises(RuntimeError, match="create outcome is unknown"):
        hosted["cleanup_container"](scope)
    assert len(calls) == 6


def queue_document():
    expected = [
        ("empty", "success", False, None),
        ("pixel", "success", True, None),
        ("fractional", "error", None, "ProtectedMaskInputError"),
    ]
    return {
        "device": "cpu", "mounted_node": "FarDustProtectedMaskHasPixels",
        "loader_module": "custom_nodes.fardust_protected_mask", "comfy_version": "0.47.0",
        "torch_version": "2.10.0+cu128", "manager_version": "V4.5", "manager_csrf_post": True,
        "cases": [
            {"case": case, "prompt_id": str(UUID(int=ordinal)), "status": status, "value": value, "error": error}
            for ordinal, (case, status, value, error) in enumerate(expected, start=1)
        ],
    }


def test_native_receipt_requires_actual_terminal_cases_and_manager_contract(hosted):
    payload = queue_document()
    receipt = hosted["verify_queue_receipt"](json.dumps(payload))
    assert receipt.model_dump(mode="json") == payload


@pytest.mark.parametrize(
    "change", ["missing", "wrong-device", "wrong-module", "wrong-version", "csrf-disabled",
               "coerced-value", "wrong-result", "duplicate-id", "missing-error"],
)
def test_invalid_receipt_cannot_report_success(hosted, change):
    payload = queue_document()
    if change == "missing":
        payload.clear()
    elif change == "wrong-device":
        payload["device"] = "cuda"
    elif change == "wrong-module":
        payload["loader_module"] = "nodes"
    elif change == "wrong-version":
        payload["manager_version"] = "V4.6"
    elif change == "csrf-disabled":
        payload["manager_csrf_post"] = False
    elif change == "coerced-value":
        payload["cases"][1]["value"] = 1
    elif change == "wrong-result":
        payload["cases"][1]["value"] = False
    elif change == "duplicate-id":
        payload["cases"][1]["prompt_id"] = payload["cases"][0]["prompt_id"]
    else:
        payload["cases"][2]["error"] = None
    with pytest.raises((RuntimeError, ValidationError)):
        hosted["verify_queue_receipt"](json.dumps(payload))


def test_queue_probe_reads_manager_version_and_csrf(monkeypatch):
    probe = runpy.run_path(str(ROOT / "scripts/verify_protected_mask_queue.py"))["main"].__globals__
    accesses = []

    def version(path):
        accesses.append(path)
        return b"V4.5\n"

    def features(path):
        accesses.append(path)
        return {"extension": {"manager": {"supports_csrf_post": True}}}

    monkeypatch.setitem(probe, "request_bytes", version)
    monkeypatch.setitem(probe, "request", features)
    assert probe["verify_manager"]() == "V4.5"
    assert accesses == ["/api/v2/manager/version", "/api/features"]
    with pytest.raises(RuntimeError, match="expected V4.6"):
        probe["verify_manager"]("V4.6")
    assert accesses[-1:] == ["/api/v2/manager/version"]
    monkeypatch.setitem(probe, "request", lambda _: {"extension": {"manager": {"supports_csrf_post": 1}}})
    with pytest.raises(RuntimeError, match="true CSRF POST"):
        probe["verify_manager"]()
