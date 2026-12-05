from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Subject = Annotated[str, StringConstraints(min_length=1, max_length=255)]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
ImageType = Literal["image/png", "image/jpeg", "image/webp"]
MAX_THUMBNAIL_BYTES = 128 * 1024


class ImportEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: Annotated[str, StringConstraints(min_length=1, max_length=1024)]
    sha256: Digest

    @field_validator("path")
    @classmethod
    def canonical_relative_path(cls, path: str) -> str:
        relative = PurePosixPath(path)
        if (
            relative.is_absolute()
            or not relative.parts
            or ".." in relative.parts
            or relative.as_posix() != path
            or ":" in path
            or "\\" in path
            or any(ord(character) < 32 for character in path)
        ):
            raise ValueError("expected a canonical output-relative path")
        return path


class ImportManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    subject: Subject
    evidence: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    files: Annotated[tuple[ImportEntry, ...], Field(min_length=1, max_length=500)]


class Asset(BaseModel):
    id: UUID
    relative_path: str
    sha256: Digest
    mime_type: ImageType
    size: int
    created_at: datetime
    has_thumbnail: bool = False


@dataclass(frozen=True)
class VerifiedOutput:
    asset: Asset
    thumbnail: bytes


class AssetUnavailable(Exception):
    """The expected image cannot be read with its recorded identity."""


class ImportConflict(Exception):
    """A path is already cataloged with a different subject or byte identity."""
