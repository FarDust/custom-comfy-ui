from __future__ import annotations

import pytest

from inpaint_run.domain import preflight, workflow
from inpaint_run.domain.errors import MissingDependencyError, ServerError


def test_preflight_ok(graph, make_object_info):
    preflight.check(graph, make_object_info())


def test_preflight_missing_node_class(graph, make_object_info):
    with pytest.raises(MissingDependencyError, match="InpaintCropImproved"):
        preflight.check(graph, make_object_info(drop_class="InpaintCropImproved"))


def test_preflight_missing_model(graph, make_object_info):
    with pytest.raises(MissingDependencyError, match="flux1-fill-dev.safetensors"):
        preflight.check(graph, make_object_info(drop_model="flux1-fill-dev.safetensors"))


def test_preflight_malformed_object_info(graph, make_object_info):
    info = make_object_info()
    info["VAELoader"] = {"input": {}}
    with pytest.raises(ServerError, match="VAELoader.vae_name"):
        preflight.check(graph, info)


def test_preflight_accepts_v3_combo_shape(graph, make_object_info):
    info = make_object_info()
    for req in workflow.required_models(graph):
        files = info[req.class_type]["input"]["required"][req.field][0]
        info[req.class_type]["input"]["required"][req.field] = ["COMBO", {"options": files}]
    preflight.check(graph, info)


def test_preflight_v3_combo_missing_model(graph, make_object_info):
    info = make_object_info()
    info["VAELoader"]["input"]["required"]["vae_name"] = ["COMBO", {"options": ["x.safetensors"]}]
    with pytest.raises(MissingDependencyError, match="ae.safetensors"):
        preflight.check(graph, info)
