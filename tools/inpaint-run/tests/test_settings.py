from __future__ import annotations

import pytest
from pydantic import ValidationError

from inpaint_run.adapters.settings import AdmissionSettings, Settings
from inpaint_run.domain.admission import GIB

URL = "http://127.0.0.1:8188"


def test_defaults_are_inside_the_bounds():
    policy = AdmissionSettings().admission_policy()
    assert policy.min_free_virtual_bytes == 12 * GIB
    assert policy.min_volume_free_bytes == 6 * GIB


@pytest.mark.parametrize(
    "field", ["admission_min_free_virtual_gib", "admission_min_volume_free_gib"]
)
@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan"), 0.001, 0, -1])
def test_invalid_diagnostic_thresholds_are_rejected(field, value):
    with pytest.raises(ValidationError, match=field):
        AdmissionSettings(**{field: value})


@pytest.mark.parametrize(
    ("field", "low", "high"),
    [
        ("admission_min_free_virtual_gib", 8.0, 64.0),
        ("admission_min_volume_free_gib", 4.0, 256.0),
    ],
)
def test_bounds_are_inclusive_and_enforced(field, low, high):
    assert AdmissionSettings(**{field: low})
    assert AdmissionSettings(**{field: high})
    with pytest.raises(ValidationError):
        AdmissionSettings(**{field: low - 0.5})
    with pytest.raises(ValidationError):
        AdmissionSettings(**{field: high + 0.5})


def test_run_settings_do_not_load_diagnostic_thresholds(monkeypatch):
    monkeypatch.setenv("INPAINT_ADMISSION_MIN_FREE_VIRTUAL_GIB", "invalid")
    assert str(Settings(comfyui_url=URL).comfyui_url) == URL + "/"
    with pytest.raises(ValidationError, match="admission_min_free_virtual_gib"):
        AdmissionSettings()
