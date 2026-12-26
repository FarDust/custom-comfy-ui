# Documentation index

## Container Images and CI

| Topic | Document | Implementation | Tests |
| --- | --- | --- | --- |
| Python 3.12 + PyTorch 2.10.0 CUDA 12.8 image upgrade and build-only CI | [ADR: Python 3.12 and PyTorch 2.10.0 CUDA 12.8 ComfyUI image](adr/comfyui_python312_cuda128_image_adr.md) | [Dockerfile](../images/Dockerfile), [CUDA 12.8 Dockerfile](../images/comfyui-cuda12.8-cudnn9-runtime/Dockerfile), [constraints](../config/constraints-cu128.txt), [workflows](../.github/workflows) | [image contract tests](../tests/test_image_contract.py), [smoke verifier](../scripts/verify_image_smoke.py) |
| Gallery latency during graph expansion | [ADR: ComfyUI cache signatures](adr/comfyui_gallery_cache_adr.md) | [Pinned source patch](../images/patches/comfyui-v0.48.0/cache-signature-fragments.patch) | [Cache signature verification](../images/patches/comfyui-v0.48.0/verify_cache_signature.py) |

## Output gallery

| Topic | Document | Implementation | Tests |
| --- | --- | --- | --- |
| Owner-scoped historical output | [ADR: Scoped output gallery](adr/comfyui_scoped_output_gallery_adr.md) | [API and import guide](../tools/output-gallery/README.md) | [gallery verification](../tools/output-gallery/tests/test_gallery.py) |

## Inpainting

| Topic | Document | Implementation | Tests |
| --- | --- | --- | --- |
| Model, nodes, alternatives, install list, verification | [ADR: Flux Fill + Crop and Stitch workflow](adr/comfyui_inpaint_workflow_adr.md) | [workflow](../workflows/inpaint-crop-stitch.json) | [tests](../tools/inpaint-run/tests) |
| Final protected-mask support and node dependency decision | [ADR: Checking the protected mask before inpainting](adr/comfyui_protected_mask_predicate_adr.md) | [Native candidate extension](../tools/protected-mask-node/comfy_extension/__init__.py) | [CPU and CUDA contract](../tests/test_protected_mask_node.py) |
| Optional reference without substitute pixels | [ADR: Optional reference image selection](adr/comfyui_optional_reference_image_adr.md) | [Native extension](../tools/optional-reference-node/comfy_extension/__init__.py) | [Reference node contract](../tests/test_optional_reference_node.py) |
| Local optional-reference App Mode image | [ADR: Package the optional-reference App Mode candidate](adr/comfyui_optional_reference_packaging_adr.md) | [Candidate overlay](../tools/optional-reference-node/candidate/Dockerfile) | [Qualification steps](adr/comfyui_optional_reference_packaging_adr.md#verification-and-release-boundary) |
| Running the workflow from the command line | [inpaint-run README](../tools/inpaint-run/README.md) | [package](../tools/inpaint-run/src/inpaint_run) | [tests](../tools/inpaint-run/tests) |
| ComfyUI queue ownership and optional host diagnostics | [ADR: ComfyUI queue and diagnostics](adr/comfyui_commit_admission_adr.md) | [submission](../tools/inpaint-run/src/inpaint_run/application/run.py), [host probe](../tools/inpaint-run/src/inpaint_run/adapters/host_probe.py) | [tests](../tools/inpaint-run/tests/test_cli.py) |

- [Private CPU automatic-region worker](adr/private_region_worker_adr.md) — private Stage A native queue and mask custody.
