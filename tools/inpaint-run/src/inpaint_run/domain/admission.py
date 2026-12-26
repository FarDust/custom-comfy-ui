"""Explicit host diagnostics, independent of ComfyUI queue submission.

The existing `admit` command compares readings with diagnostic thresholds.
See docs/adr/comfyui_commit_admission_adr.md.
"""

from __future__ import annotations

from datetime import UTC
from typing import Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from inpaint_run.domain.errors import AdmissionRefusedError

GIB = 1024**3


class HostReading(BaseModel):
    """One live measurement. Byte counts are never negative; the stamp is timezone-aware."""

    model_config = ConfigDict(frozen=True)

    free_virtual_bytes: int = Field(ge=0)  # Win32_OperatingSystem.FreeVirtualMemory
    volume: str
    volume_free_bytes: int = Field(ge=0)
    observed_at: AwareDatetime

    @property
    def stamp(self) -> str:
        return self.observed_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class AdmissionPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)

    volume: str
    min_free_virtual_bytes: int = Field(gt=0)
    min_volume_free_bytes: int = Field(gt=0)


class HostProbe(Protocol):
    def read(self, volume: str) -> HostReading:
        """Return a live reading or raise AdmissionSourceError."""
        ...


def breaches(reading: HostReading, policy: AdmissionPolicy) -> list[str]:
    found: list[str] = []
    if reading.free_virtual_bytes < policy.min_free_virtual_bytes:
        found.append(
            f"commit headroom (FreeVirtualMemory) {reading.free_virtual_bytes / GIB:.2f} GiB "
            f"< {policy.min_free_virtual_bytes / GIB:.2f} GiB"
        )
    if reading.volume_free_bytes < policy.min_volume_free_bytes:
        found.append(
            f"{reading.volume} free {reading.volume_free_bytes / GIB:.2f} GiB "
            f"< {policy.min_volume_free_bytes / GIB:.2f} GiB"
        )
    return found


def admit(probe: HostProbe, policy: AdmissionPolicy) -> HostReading:
    """Compare readings for the explicit diagnostic, retaining its existing exit contract."""
    reading = probe.read(policy.volume)
    found = breaches(reading, policy)
    if found:
        raise AdmissionRefusedError(
            f"below diagnostic thresholds at {reading.stamp}: "
            + "; ".join(found)
            + ". This diagnostic makes no server request; ComfyUI owns queue admission."
        )
    return reading
