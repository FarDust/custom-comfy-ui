"""Exercise the hosted CPU carrier contracts without Docker or network."""

from __future__ import annotations

import json
import runpy
import subprocess
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]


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
    monkeypatch.setitem(hosted, "public_json", lambda path: json.dumps(docs[path]).encode())
    assert hosted["resolve_release_image"]() == image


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
    monkeypatch.setitem(hosted, "public_json", lambda path: json.dumps(docs[path]).encode())
    with pytest.raises((RuntimeError, ValidationError)):
        hosted["resolve_release_image"]()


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
    monkeypatch.setitem(probe, "request", lambda _: {"extension": {"manager": {"supports_csrf_post": 1}}})
    with pytest.raises(RuntimeError, match="true CSRF POST"):
        probe["verify_manager"]()
