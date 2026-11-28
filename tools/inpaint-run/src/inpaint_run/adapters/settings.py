from __future__ import annotations

from pathlib import Path

from pydantic import Field, HttpUrl
from pydantic_settings import BaseSettings, SettingsConfigDict

# tools/inpaint-run/src/inpaint_run/adapters/settings.py: the repository root is parents[5]
DEFAULT_WORKFLOW = Path(__file__).resolve().parents[5] / "workflows" / "inpaint-crop-stitch.json"


class Settings(BaseSettings):
    """Environment-driven configuration (INPAINT_*). The URL is required: no default host."""

    model_config = SettingsConfigDict(env_prefix="INPAINT_", env_file=".env", extra="ignore")

    comfyui_url: HttpUrl
    workflow_path: Path = DEFAULT_WORKFLOW
    timeout_s: float = Field(default=900.0, gt=0)
    poll_interval_s: float = Field(default=2.0, gt=0)
    http_timeout_s: float = Field(default=30.0, gt=0)
