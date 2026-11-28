"""Typed shapes of the ComfyUI responses the run depends on.

External JSON is parsed into these models at the adapter boundary; code past it reads
required fields directly instead of falling back to defaults.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class HistoryImage(_Model):
    filename: str
    subfolder: str
    type: str


class NodeOutput(_Model):
    # Optional by contract: only image-producing nodes report images.
    images: list[HistoryImage] | None = None


class HistoryStatus(_Model):
    status_str: str
    completed: bool
    messages: list[tuple[str, dict[str, Any]]]


class HistoryEntry(_Model):
    status: HistoryStatus
    outputs: dict[str, NodeOutput]


class PromptAccepted(_Model):
    prompt_id: str
    # Optional by contract: ComfyUI omits or empties it when the graph validates.
    node_errors: dict[str, Any] | None = None
