from __future__ import annotations

from pathlib import Path

from pydantic import Field, HttpUrl
from pydantic_settings import BaseSettings, SettingsConfigDict

from inpaint_run.domain.admission import GIB, AdmissionPolicy

# tools/inpaint-run/src/inpaint_run/adapters/settings.py: the repository root is parents[5]
DEFAULT_WORKFLOW = Path(__file__).resolve().parents[5] / "workflows" / "inpaint-crop-stitch.json"

# Accepted threshold ranges in GiB (docs/adr/comfyui_commit_admission_adr.md).
MIN_VIRTUAL_GIB, MAX_VIRTUAL_GIB = 8.0, 64.0
MIN_VOLUME_GIB, MAX_VOLUME_GIB = 4.0, 256.0


class AdmissionSettings(BaseSettings):
    """Host diagnostic thresholds (INPAINT_ADMISSION_*); needs no ComfyUI URL."""

    model_config = SettingsConfigDict(env_prefix="INPAINT_", env_file=".env", extra="ignore")

    # Historical threshold defaults retained for the explicit host diagnostic.
    admission_volume: str = Field(default="I:", pattern=r"^[A-Za-z]:$")
    # Keep diagnostic thresholds finite and within reproducible ranges.
    admission_min_free_virtual_gib: float = Field(
        default=12.0, ge=MIN_VIRTUAL_GIB, le=MAX_VIRTUAL_GIB, allow_inf_nan=False
    )
    admission_min_volume_free_gib: float = Field(
        default=6.0, ge=MIN_VOLUME_GIB, le=MAX_VOLUME_GIB, allow_inf_nan=False
    )

    def admission_policy(self) -> AdmissionPolicy:
        return AdmissionPolicy(
            volume=self.admission_volume.upper(),
            min_free_virtual_bytes=int(self.admission_min_free_virtual_gib * GIB),
            min_volume_free_bytes=int(self.admission_min_volume_free_gib * GIB),
        )


class Settings(BaseSettings):
    """Environment-driven configuration (INPAINT_*). The URL is required: no default host."""

    model_config = SettingsConfigDict(env_prefix="INPAINT_", env_file=".env", extra="ignore")

    comfyui_url: HttpUrl
    workflow_path: Path = DEFAULT_WORKFLOW
    timeout_s: float = Field(default=900.0, gt=0)
    poll_interval_s: float = Field(default=2.0, gt=0)
    http_timeout_s: float = Field(default=30.0, gt=0)
