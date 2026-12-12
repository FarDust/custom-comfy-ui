"""ComfyUI's model-free predicate for one final, binary protected mask."""

from __future__ import annotations

import torch
from comfy_api.latest import ComfyExtension, io


SUPPORTED_DTYPES = (torch.bool, torch.float16, torch.bfloat16, torch.float32, torch.float64)


class ProtectedMaskInputError(ValueError):
    """The node received a mask outside its declared workflow contract."""


class FarDustProtectedMaskHasPixels(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(
            node_id="FarDustProtectedMaskHasPixels",
            display_name="Protected Mask Has Pixels",
            category="mask",
            description="Check one final binary mask before starting the inpaint branch.",
            inputs=[io.Mask.Input("mask")],
            outputs=[io.Boolean.Output(display_name="has_pixels")],
        )

    @classmethod
    def execute(cls, mask: torch.Tensor) -> io.NodeOutput:
        if not isinstance(mask, torch.Tensor):
            raise ProtectedMaskInputError("Protected mask must be a PyTorch tensor.")
        if mask.layout != torch.strided or mask.is_nested or mask.device.type not in ("cpu", "cuda"):
            raise ProtectedMaskInputError("Protected mask must be a dense CPU or CUDA tensor.")
        if mask.ndim != 3 or mask.shape[0] != 1 or mask.shape[1] == 0 or mask.shape[2] == 0:
            raise ProtectedMaskInputError("Protected mask must have shape [1, height, width] with positive dimensions.")
        if mask.dtype not in SUPPORTED_DTYPES:
            raise ProtectedMaskInputError("Protected mask must use a supported Boolean or floating-point dtype.")
        # Exact equality rejects non-finite and fractional values before branching.
        positive = mask if mask.dtype == torch.bool else mask == 1
        if mask.dtype != torch.bool and not ((mask == 0) | positive).all().item():
            raise ProtectedMaskInputError("Protected mask values must be finite and binary (0 or 1).")
        return io.NodeOutput(bool(positive.any().item()))


class ProtectedMaskExtension(ComfyExtension):
    async def get_node_list(self) -> list[type[io.ComfyNode]]:
        return [FarDustProtectedMaskHasPixels]


async def comfy_entrypoint() -> ComfyExtension:
    return ProtectedMaskExtension()
