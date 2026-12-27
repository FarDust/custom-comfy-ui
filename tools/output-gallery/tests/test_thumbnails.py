import hashlib
from io import BytesIO
from pathlib import Path

import pytest
from comfy_output_gallery.adapters.files import MountedOutput
from comfy_output_gallery.domain import ImportEntry
from PIL import Image, ImageChops

ORIGINAL_SIZE = (1024, 1536)
THUMBNAIL_SIZE = (213, 320)
EXIF_ORIENTATION = 0x0112


def detailed_image() -> Image.Image:
    ramp = Image.linear_gradient("L")
    tile = Image.merge("RGB", (ramp, ramp.rotate(90), Image.radial_gradient("L")))
    tile = tile.resize((64, 64))
    image = Image.new("RGB", ORIGINAL_SIZE)
    for x in range(0, ORIGINAL_SIZE[0], 64):
        for y in range(0, ORIGINAL_SIZE[1], 64):
            image.paste(tile, (x, y))
    return image


def thumbnail_of(root: Path, name: str, image: Image.Image, **options: object) -> Image.Image:
    path = root / name
    image.save(path, **options)
    entry = ImportEntry(path=name, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    thumbnail = Image.open(BytesIO(MountedOutput(root).verify(entry).thumbnail))
    assert thumbnail.format == "WEBP"
    return thumbnail


def test_opaque_alpha_channel_leaves_the_thumbnail_unchanged(tmp_path: Path) -> None:
    # Pillow 13 downsamples RGBA with the same reducing gap as RGB; Pillow 12 used another path.
    image = detailed_image()
    plain = thumbnail_of(tmp_path, "plain.png", image)
    opaque = thumbnail_of(tmp_path, "opaque.png", image.convert("RGBA"))
    assert plain.size == opaque.size == THUMBNAIL_SIZE
    difference = ImageChops.difference(plain.convert("RGB"), opaque.convert("RGB"))
    assert difference.getbbox() is None


@pytest.mark.parametrize("mode", ["RGBA", "LA"])
def test_thumbnail_keeps_transparency(tmp_path: Path, mode: str) -> None:
    image = detailed_image().convert(mode)
    image.putalpha(Image.linear_gradient("L").resize(ORIGINAL_SIZE))
    thumbnail = thumbnail_of(tmp_path, "transparent.png", image)
    assert thumbnail.size == THUMBNAIL_SIZE
    alpha = thumbnail.getchannel("A")
    assert alpha.getpixel((100, 0)) < 5
    assert alpha.getpixel((100, 319)) > 250


def test_thumbnail_applies_exif_orientation(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[EXIF_ORIENTATION] = 6
    thumbnail = thumbnail_of(tmp_path, "rotated.jpg", detailed_image(), exif=exif)
    assert thumbnail.size == THUMBNAIL_SIZE[::-1]
