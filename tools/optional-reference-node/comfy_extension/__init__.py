"""A native image picker that distinguishes no reference from an invalid file."""

from __future__ import annotations

from pathlib import Path

import folder_paths
from comfy_api.latest import ComfyExtension, io
from nodes import LoadImage


NO_REFERENCE = "No reference"


def _selection_error(image: str) -> str | None:
    if not isinstance(image, str) or not image or "\x00" in image:
        return "Select 'No reference' or a supported image file."

    try:
        path = folder_paths.get_annotated_filepath(image)
    except ValueError:
        return "The selected reference is outside the permitted image directory."

    try:
        is_file = Path(path).is_file()
    except OSError:
        return "The selected reference image cannot be accessed."
    if not is_file:
        return "The selected reference image is missing or is not a regular file."
    if not folder_paths.filter_files_content_types([path], ["image"]):
        return "The selected reference does not have a supported image format."
    return None


def _require_valid_selection(image: str) -> None:
    error = _selection_error(image)
    if error is not None:
        raise ValueError(error)


class FarDustOptionalReferenceImage(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        files, _ = LoadImage.INPUT_TYPES()["required"]["image"]
        return io.Schema(
            node_id="FarDustOptionalReferenceImage",
            display_name="Optional Reference Image",
            category="image",
            description="Upload an image or select 'No reference' to leave the reference unset.",
            inputs=[
                io.Combo.Input(
                    "image",
                    options=[NO_REFERENCE, *files],
                    default=NO_REFERENCE,
                    upload=io.UploadType.image,
                    socketless=True,
                    extra_dict={"image_upload_empty_value": NO_REFERENCE},
                ),
            ],
            outputs=[
                io.Image.Output(display_name="image"),
                io.Boolean.Output(display_name="has_image"),
            ],
        )

    @classmethod
    def validate_inputs(cls, image: str) -> bool | str:
        if image == NO_REFERENCE:
            return True
        error = _selection_error(image)
        return True if error is None else error

    @classmethod
    def fingerprint_inputs(cls, image: str) -> str:
        if image == NO_REFERENCE:
            return NO_REFERENCE
        _require_valid_selection(image)
        return LoadImage.IS_CHANGED(image)

    @classmethod
    def execute(cls, image: str) -> io.NodeOutput:
        if image == NO_REFERENCE:
            return io.NodeOutput(None, False)
        _require_valid_selection(image)
        pixels, _ = LoadImage().load_image(image)
        return io.NodeOutput(pixels, True)


class OptionalReferenceExtension(ComfyExtension):
    async def get_node_list(self) -> list[type[io.ComfyNode]]:
        return [FarDustOptionalReferenceImage]


async def comfy_entrypoint() -> ComfyExtension:
    return OptionalReferenceExtension()
