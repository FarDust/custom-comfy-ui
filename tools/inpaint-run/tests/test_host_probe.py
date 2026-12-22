from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from inpaint_run.adapters import host_probe
from inpaint_run.domain.errors import AdmissionSourceError


def test_reading_converts_kib_and_stamps_utc(monkeypatch):
    monkeypatch.setattr(host_probe, "_query_free_virtual_kib", lambda: 8 * 1024 * 1024)
    monkeypatch.setattr(
        host_probe.shutil, "disk_usage", lambda path: SimpleNamespace(free=3 * 1024**3)
    )
    got = host_probe.WindowsHostProbe().read("I:")
    assert got.free_virtual_bytes == 8 * 1024**3 and got.volume_free_bytes == 3 * 1024**3
    assert got.observed_at.utcoffset().total_seconds() == 0


def test_missing_volume_is_an_explicit_source_error(monkeypatch):
    monkeypatch.setattr(host_probe, "_query_free_virtual_kib", lambda: 1)

    def boom(path):
        raise FileNotFoundError(path)

    monkeypatch.setattr(host_probe.shutil, "disk_usage", boom)
    with pytest.raises(AdmissionSourceError, match="cannot read free space of Z:"):
        host_probe.WindowsHostProbe().read("Z:")


def test_non_windows_host_is_unreadable_not_admitted(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(AdmissionSourceError, match="run on the ComfyUI host"):
        host_probe.WindowsHostProbe().read("I:")


@pytest.mark.skipif(sys.platform != "win32", reason="WMI exists on Windows only")
def test_live_wmi_reading_is_positive():
    got = host_probe.WindowsHostProbe().read("C:")
    assert got.free_virtual_bytes > 0 and got.volume_free_bytes > 0


@pytest.mark.parametrize(("raw", "expected"), [("3582044", 3582044), (3582044, 3582044), ("0", 0)])
def test_wmi_uint64_string_or_int_is_accepted(monkeypatch, raw, expected):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(
        sys.modules,
        "pythoncom",
        SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None),
    )
    monkeypatch.setattr(host_probe, "_wmi_free_virtual_values", lambda: [raw])
    assert host_probe._query_free_virtual_kib() == expected


@pytest.mark.parametrize("raw", [None, "", "-5", "1.5", "abc", True, -1])
def test_wmi_unusable_value_is_explicit_error(monkeypatch, raw):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(
        sys.modules,
        "pythoncom",
        SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None),
    )
    monkeypatch.setattr(host_probe, "_wmi_free_virtual_values", lambda: [raw])
    with pytest.raises(AdmissionSourceError, match="not a non-negative integer"):
        host_probe._query_free_virtual_kib()


def _fake_pythoncom(monkeypatch, *, init=None):
    calls = []

    def co_init():
        calls.append("init")
        if init is not None:
            raise init

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(
        sys.modules,
        "pythoncom",
        SimpleNamespace(CoInitialize=co_init, CoUninitialize=lambda: calls.append("uninit")),
    )
    return calls


def test_wmi_query_failure_is_explicit_and_uninitializes_com(monkeypatch):
    calls = _fake_pythoncom(monkeypatch)

    def boom():
        raise OSError("RPC server unavailable")

    monkeypatch.setattr(host_probe, "_wmi_free_virtual_values", boom)
    with pytest.raises(AdmissionSourceError, match="WMI query .* failed: RPC server") as caught:
        host_probe._query_free_virtual_kib()
    assert isinstance(caught.value.__cause__, OSError)
    assert calls == ["init", "uninit"]


def test_com_initialize_failure_is_explicit_not_admitted(monkeypatch):
    calls = _fake_pythoncom(monkeypatch, init=RuntimeError("COM unavailable"))
    monkeypatch.setattr(host_probe, "_wmi_free_virtual_values", lambda: [1])
    with pytest.raises(AdmissionSourceError, match="WMI query .* failed: COM unavailable"):
        host_probe._query_free_virtual_kib()
    assert calls == ["init"]


def test_probe_read_propagates_wmi_failure_without_a_reading(monkeypatch):
    _fake_pythoncom(monkeypatch)

    def boom():
        raise OSError("access denied")

    monkeypatch.setattr(host_probe, "_wmi_free_virtual_values", boom)
    with pytest.raises(AdmissionSourceError, match="access denied"):
        host_probe.WindowsHostProbe().read("I:")


def test_wmi_row_count_not_one_is_explicit_error(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(
        sys.modules,
        "pythoncom",
        SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None),
    )
    monkeypatch.setattr(host_probe, "_wmi_free_virtual_values", list)
    with pytest.raises(AdmissionSourceError, match="returned 0 rows"):
        host_probe._query_free_virtual_kib()
