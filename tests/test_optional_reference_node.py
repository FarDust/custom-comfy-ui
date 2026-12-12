"""Model-free contract tests with doubles for the pinned ComfyUI API."""

from __future__ import annotations

import asyncio
import os
import runpy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


EXTENSION = Path(__file__).absolute().parents[1] / "tools" / "optional-reference-node" / "comfy_extension"


class OptionalReferenceTests(unittest.TestCase):
    def setUp(self):
        self.stock = Mock()
        self.stock.INPUT_TYPES.return_value = {"required": {"image": (["example.png"], {"image_upload": True})}}
        self.paths = Mock()
        self.paths.get_annotated_filepath.return_value = "example.png"
        self.paths.filter_files_content_types.return_value = ["example.png"]
        io = SimpleNamespace(
            ComfyNode=object,
            Schema=SimpleNamespace,
            Combo=SimpleNamespace(Input=lambda name, **options: (name, options)),
            UploadType=SimpleNamespace(image="image_upload"),
            Image=SimpleNamespace(Output=lambda **options: ("IMAGE", options)),
            Boolean=SimpleNamespace(Output=lambda **options: ("BOOLEAN", options)),
            NodeOutput=lambda *result: SimpleNamespace(result=result),
        )
        with patch.dict(sys.modules, {
            "folder_paths": self.paths,
            "comfy_api.latest": SimpleNamespace(ComfyExtension=object, io=io),
            "nodes": SimpleNamespace(LoadImage=self.stock),
        }):
            extension = runpy.run_path(str(EXTENSION / "__init__.py"))
        [self.node] = asyncio.run(asyncio.run(extension["comfy_entrypoint"]()).get_node_list())
        self.absent = extension["NO_REFERENCE"]

    def test_registration_uses_a_stock_upload_combo_with_an_explicit_default(self):
        schema = self.node.define_schema()
        self.assertEqual(schema.node_id, "FarDustOptionalReferenceImage")
        self.assertEqual(schema.inputs, [("image", {
            "options": [self.absent, "example.png"],
            "default": self.absent,
            "upload": "image_upload",
            "socketless": True,
            "extra_dict": {"image_upload_empty_value": self.absent},
        })])
        self.assertEqual([kind for kind, _ in schema.outputs], ["IMAGE", "BOOLEAN"])

    def test_explicit_absence_does_not_resolve_hash_or_decode_a_file(self):
        self.assertIs(self.node.validate_inputs(self.absent), True)
        self.assertEqual(self.node.fingerprint_inputs(self.absent), self.absent)
        self.assertEqual(self.node.execute(self.absent).result, (None, False))
        self.assertEqual(self.stock.mock_calls, [])
        self.assertEqual(self.paths.mock_calls, [])

    def test_malformed_selection_is_not_absence(self):
        for value in (None, "", 0, "invalid\0.png"):
            with self.subTest(value=value):
                self.assertIsInstance(self.node.validate_inputs(value), str)
                with self.assertRaisesRegex(ValueError, "Select 'No reference'"):
                    self.node.execute(value)
        self.paths.get_annotated_filepath.assert_not_called()

    def test_missing_or_unsupported_selection_is_rejected_before_decode(self):
        with patch.object(Path, "is_file", return_value=False):
            self.assertIn("missing", self.node.validate_inputs("chosen.png"))
            with self.assertRaisesRegex(ValueError, "missing"):
                self.node.fingerprint_inputs("chosen.png")
        with patch.object(Path, "is_file", return_value=True):
            self.paths.filter_files_content_types.return_value = []
            self.assertIn("format", self.node.validate_inputs("chosen.txt"))
            with self.assertRaisesRegex(ValueError, "format"):
                self.node.execute("chosen.txt")
        self.stock.assert_not_called()

    def test_native_path_rejection_is_preserved(self):
        self.paths.get_annotated_filepath.side_effect = ValueError("path rejected by Core")
        self.assertIn("outside the permitted", self.node.validate_inputs("../outside.png"))
        self.stock.assert_not_called()

    def test_unreadable_selection_fails_explicitly(self):
        with patch.object(Path, "is_file", side_effect=PermissionError):
            self.assertIn("cannot be accessed", self.node.validate_inputs("example.png"))
            with self.assertRaisesRegex(ValueError, "cannot be accessed"):
                self.node.execute("example.png")
        self.stock.assert_not_called()

    def test_valid_black_image_is_present_and_uses_stock_fingerprint(self):
        pixels = ((0.0, 0.0, 0.0),)
        self.stock.return_value.load_image.return_value = (pixels, object())
        self.stock.IS_CHANGED.return_value = "stock-fingerprint"
        with patch.object(Path, "is_file", return_value=True):
            self.assertIs(self.node.validate_inputs("example.png"), True)
            self.assertEqual(self.node.fingerprint_inputs("example.png"), "stock-fingerprint")
            output = self.node.execute("example.png")
        self.stock.IS_CHANGED.assert_called_once_with("example.png")
        self.stock.return_value.load_image.assert_called_once_with("example.png")
        self.assertIs(output.result[0], pixels)
        self.assertIs(output.result[1], True)

    def test_removed_or_undecodable_selection_never_turns_into_absence(self):
        with patch.object(Path, "is_file", side_effect=[True, False]):
            self.assertIs(self.node.validate_inputs("example.png"), True)
            with self.assertRaisesRegex(ValueError, "missing"):
                self.node.execute("example.png")
        self.stock.assert_not_called()

        self.stock.return_value.load_image.side_effect = OSError("stock decoding failed")
        with patch.object(Path, "is_file", return_value=True):
            with self.assertRaisesRegex(OSError, "stock decoding failed"):
                self.node.execute("example.png")


@unittest.skipUnless(
    os.environ.get("COMFYUI_OPTIONAL_REFERENCE_NATIVE_SCHEMA") == "1",
    "requires an isolated pinned ComfyUI CPU checkout",
)
class NativeOptionalReferenceSchemaTests(unittest.TestCase):
    def test_native_registration_exports_the_app_picker_clear_value(self):
        from comfy.cli_args import args

        args.cpu = True
        args.gpu_only = False
        import nodes

        node_id = "FarDustOptionalReferenceImage"
        self.assertNotIn(node_id, nodes.NODE_CLASS_MAPPINGS)
        self.assertTrue(asyncio.run(nodes.load_custom_node(str(EXTENSION), module_parent="custom_nodes")))
        node = nodes.NODE_CLASS_MAPPINGS[node_id]
        stock_files, stock_options = nodes.LoadImage.INPUT_TYPES()["required"]["image"]
        input_type, options = node.INPUT_TYPES()["required"]["image"]

        self.assertEqual(input_type, "COMBO")
        self.assertIs(stock_options["image_upload"], True)
        self.assertIs(options["image_upload"], True)
        self.assertIs(options["socketless"], True)
        self.assertEqual(options["image_upload_empty_value"], "No reference")
        self.assertEqual(options["default"], options["image_upload_empty_value"])
        self.assertEqual(options["options"], ["No reference", *stock_files])
        self.assertEqual(tuple(node.RETURN_TYPES), ("IMAGE", "BOOLEAN"))


if __name__ == "__main__":
    unittest.main()
