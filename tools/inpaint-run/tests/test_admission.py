from __future__ import annotations

import pytest

from inpaint_run.domain import admission
from inpaint_run.domain.admission import GIB
from inpaint_run.domain.errors import AdmissionRefusedError, AdmissionSourceError


def test_admits_above_both_thresholds(policy, FakeProbe, reading):
    probe = FakeProbe(reading(virtual_gib=17.0, volume_gib=11.9))
    assert admission.admit(probe, policy).free_virtual_bytes == 17 * GIB


def test_admits_exactly_at_thresholds(policy, FakeProbe, reading):
    admission.admit(FakeProbe(reading(virtual_gib=12.0, volume_gib=6.0)), policy)


def test_refuses_below_commit_headroom_with_live_reading_and_stamp(policy, FakeProbe, reading):
    with pytest.raises(AdmissionRefusedError) as info:
        admission.admit(FakeProbe(reading(virtual_gib=7.2)), policy)
    text = str(info.value)
    assert "2026-12-22T12:00:05Z" in text and "7.20 GiB < 12.00 GiB" in text
    assert "This diagnostic makes no server request" in text


def test_refuses_below_volume_free(policy, FakeProbe, reading):
    with pytest.raises(AdmissionRefusedError, match=r"I: free 0\.42 GiB < 6\.00 GiB"):
        admission.admit(FakeProbe(reading(volume_gib=0.42)), policy)


def test_reports_every_breach_at_once(policy, FakeProbe, reading):
    with pytest.raises(AdmissionRefusedError) as info:
        admission.admit(FakeProbe(reading(virtual_gib=1, volume_gib=1)), policy)
    assert "FreeVirtualMemory" in str(info.value) and "I: free" in str(info.value)


def test_missing_source_propagates_instead_of_admitting(policy, FakeProbe):
    probe = FakeProbe(error=AdmissionSourceError("no WMI"))
    with pytest.raises(AdmissionSourceError, match="no WMI"):
        admission.admit(probe, policy)
