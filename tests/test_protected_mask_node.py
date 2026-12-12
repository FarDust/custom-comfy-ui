"""Run the same contract with small doubles or with the native ComfyUI loader."""

from __future__ import annotations

import asyncio
import os
import runpy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

EXTENSION = Path(__file__).resolve().parents[1] / "tools" / "protected-mask-node" / "comfy_extension"
NODE_ID = "FarDustProtectedMaskHasPixels"


class TensorDouble:
    """Small CPU stand-in for the elementwise API used by the node."""

    layout = "strided"
    is_nested = False
    device = SimpleNamespace(type="cpu")

    def __init__(self, values, shape=(1, 2, 2), dtype="float32"):
        self.values = tuple(values)
        self.shape = shape
        self.ndim = len(shape)
        self.dtype = dtype

    def __eq__(self, other):
        return TensorDouble((value == other for value in self.values), self.shape, "bool")

    def __or__(self, other):
        return TensorDouble((a or b for a, b in zip(self.values, other.values, strict=True)), self.shape, "bool")

    def all(self):
        return SimpleNamespace(item=lambda: all(self.values))

    def any(self):
        return SimpleNamespace(item=lambda: any(self.values))


def load_with_doubles():
    def socket(data_type):
        return lambda *args, **kwargs: SimpleNamespace(get_io_type=lambda: data_type)

    io = SimpleNamespace(
        ComfyNode=object,
        Schema=SimpleNamespace,
        Mask=SimpleNamespace(Input=socket("MASK")),
        Boolean=SimpleNamespace(Output=socket("BOOLEAN")),
        NodeOutput=lambda value: SimpleNamespace(result=(value,)),
    )
    torch = SimpleNamespace(Tensor=TensorDouble, strided="strided", bool="bool", float16="float16",
                            bfloat16="bfloat16", float32="float32", float64="float64", int32="int32")
    with patch.dict(sys.modules, {"torch": torch, "comfy_api.latest": SimpleNamespace(ComfyExtension=object, io=io)}):
        source = runpy.run_path(str(EXTENSION / "__init__.py"))
    extension = asyncio.run(source["comfy_entrypoint"]())
    [node] = asyncio.run(extension.get_node_list())
    return node, TensorDouble, source["ProtectedMaskInputError"]


def load_with_comfy(device):
    if device not in ("cpu", "cuda"):
        raise ValueError("COMFYUI_PROTECTED_MASK_TEST_DEVICE must be cpu or cuda")
    import torch
    from comfy.cli_args import args

    args.cpu = device == "cpu"
    args.gpu_only = device == "cuda"
    if device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA test requested without an available Torch CUDA device")

    import nodes
    from comfy.model_management import intermediate_device

    if intermediate_device().type != device:
        raise RuntimeError("ComfyUI intermediate device does not match the requested test device")
    if NODE_ID in nodes.NODE_CLASS_MAPPINGS:
        raise RuntimeError("An existing node already uses the protected-mask ID")
    if not asyncio.run(nodes.load_custom_node(str(EXTENSION), module_parent="custom_nodes")):
        raise RuntimeError("ComfyUI refused to load the protected-mask node")
    node = nodes.NODE_CLASS_MAPPINGS[NODE_ID]
    input_error = sys.modules[node.__module__].ProtectedMaskInputError

    def make_tensor(values, shape=(1, 2, 2), dtype="float32"):
        return torch.tensor(values, dtype=getattr(torch, dtype), device=device).reshape(shape)

    return node, make_tensor, input_error


class ProtectedMaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        device = os.environ.get("COMFYUI_PROTECTED_MASK_TEST_DEVICE")
        cls.node, make_tensor, cls.input_error = load_with_doubles() if device is None else load_with_comfy(device)
        cls.make_tensor = staticmethod(make_tensor)

    def test_schema(self):
        schema = self.node.define_schema()
        self.assertEqual(schema.node_id, NODE_ID)
        self.assertEqual([entry.get_io_type() for entry in schema.inputs], ["MASK"])
        self.assertEqual([entry.get_io_type() for entry in schema.outputs], ["BOOLEAN"])

    def test_black_mask(self):
        result, = self.node.execute(self.make_tensor([0, 0, 0, 0])).result
        self.assertIs(result, False)

    def test_one_pixel_at_any_location(self):
        for dtype in ("bool", "float16", "bfloat16", "float32", "float64"):
            for pixel in range(4):
                with self.subTest(dtype=dtype, pixel=pixel):
                    mask = self.make_tensor([i == pixel for i in range(4)], dtype=dtype)
                    result, = self.node.execute(mask).result
                    self.assertIs(result, True)

    def test_rejects_invalid_values_instead_of_releasing_branch(self):
        for value in (-1, 0.25, 2, float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value), self.assertRaisesRegex(self.input_error, "finite and binary"):
                self.node.execute(self.make_tensor([0, 1, value, 0]))

    def test_rejects_missing_mask_and_wrong_batch_or_dtype(self):
        with self.assertRaisesRegex(self.input_error, "PyTorch tensor"):
            self.node.execute(None)
        for shape in ((2, 2), (0, 2, 2), (1, 0, 2), (1, 2, 0), (2, 2, 2), (1, 1, 2, 2)):
            count = 1
            for dimension in shape:
                count *= dimension
            with self.subTest(shape=shape), self.assertRaisesRegex(self.input_error, "shape"):
                self.node.execute(self.make_tensor([0] * count, shape=shape))
        with self.assertRaisesRegex(self.input_error, "dtype"):
            self.node.execute(self.make_tensor([0, 1, 0, 0], dtype="int32"))


if __name__ == "__main__":
    unittest.main()
