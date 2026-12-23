from __future__ import annotations

import pytest
from pydantic import ValidationError

from inpaint_run.adapters.settings import Settings
from inpaint_run.domain.admission import GIB

URL = "http://127.0.0.1:8188"


def test_defaults_are_inside_the_bounds():
    policy = Settings(comfyui_url=URL).admission_policy()
    assert policy.min_free_virtual_bytes == 12 * GIB
    assert policy.min_volume_free_bytes == 6 * GIB


@pytest.mark.parametrize(
    "field", ["admission_min_free_virtual_gib", "admission_min_volume_free_gib"]
)
@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan"), 0.001, 0, -1])
def test_non_finite_or_gate_disabling_values_are_rejected(field, value):
    with pytest.raises(ValidationError, match=field):
        Settings(comfyui_url=URL, **{field: value})


@pytest.mark.parametrize(
    ("field", "low", "high"),
    [
        ("admission_min_free_virtual_gib", 8.0, 64.0),
        ("admission_min_volume_free_gib", 4.0, 256.0),
    ],
)
def test_bounds_are_inclusive_and_enforced(field, low, high):
    assert Settings(comfyui_url=URL, **{field: low})
    assert Settings(comfyui_url=URL, **{field: high})
    with pytest.raises(ValidationError):
        Settings(comfyui_url=URL, **{field: low - 0.5})
    with pytest.raises(ValidationError):
        Settings(comfyui_url=URL, **{field: high + 0.5})
