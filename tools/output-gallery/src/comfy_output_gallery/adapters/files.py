import hashlib
import os
import stat
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageOps

from ..domain import (
    MAX_THUMBNAIL_BYTES,
    Asset,
    AssetUnavailable,
    ImageType,
    ImportEntry,
    VerifiedOutput,
)

MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_IMAGE_PIXELS = 32_000_000
MAX_THUMBNAIL_EDGE = 320
MEDIA_TYPES: dict[str, ImageType] = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
}


class MountedOutput:
    def __init__(self, root: Path) -> None:
        self._root = root.resolve(strict=True)
        if not self._root.is_dir():
            raise ValueError("output root must be a directory")

    def _read_verified(self, relative_path: str, digest: str) -> tuple[bytes, float]:
        try:
            candidate = self._root / relative_path
            resolved = candidate.resolve(strict=True)
            if candidate != resolved or not resolved.is_relative_to(self._root):
                raise AssetUnavailable("output resolves outside its canonical path")
            if not stat.S_ISREG(resolved.stat().st_mode):
                raise AssetUnavailable("output must be a regular file")
            with resolved.open("rb") as file:
                details = os.fstat(file.fileno())
                if (
                    not stat.S_ISREG(details.st_mode)
                    or details.st_size > MAX_IMAGE_BYTES
                ):
                    raise AssetUnavailable("output exceeded the supported file bounds")
                content = file.read(MAX_IMAGE_BYTES + 1)
        except (OSError, RuntimeError) as error:
            raise AssetUnavailable("output file unavailable") from error
        if (
            len(content) > MAX_IMAGE_BYTES
            or hashlib.sha256(content).hexdigest() != digest
        ):
            raise AssetUnavailable("output content differs from its recorded SHA-256")
        return content, details.st_mtime

    def verify(self, entry: ImportEntry) -> VerifiedOutput:
        content, modified = self._read_verified(entry.path, entry.sha256)
        try:
            with Image.open(BytesIO(content)) as image:
                media_type = MEDIA_TYPES[image.format or ""]
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    raise AssetUnavailable("output exceeded the supported pixel count")
                image.verify()
            with Image.open(BytesIO(content)) as image, BytesIO() as preview:
                image.thumbnail(
                    (MAX_THUMBNAIL_EDGE, MAX_THUMBNAIL_EDGE), Image.Resampling.LANCZOS
                )
                with ImageOps.exif_transpose(image) as oriented:
                    oriented.save(preview, format="WEBP", quality=76)
                thumbnail = preview.getvalue()
                if not thumbnail or len(thumbnail) > MAX_THUMBNAIL_BYTES:
                    raise AssetUnavailable(
                        "generated thumbnail exceeded its size bound"
                    )
        except (
            KeyError,
            OSError,
            SyntaxError,
            ValueError,
            Image.DecompressionBombError,
        ) as error:
            raise AssetUnavailable(
                "output must be a valid PNG, JPEG or WebP"
            ) from error
        asset = Asset(
            id=uuid4(),
            relative_path=entry.path,
            sha256=entry.sha256,
            mime_type=media_type,
            size=len(content),
            created_at=datetime.fromtimestamp(modified, UTC),
        )
        return VerifiedOutput(asset, thumbnail)

    def read(self, asset: Asset) -> bytes:
        content, _ = self._read_verified(asset.relative_path, asset.sha256)
        return content
