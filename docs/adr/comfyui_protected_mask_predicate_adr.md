# ADR: Checking the protected mask before inpainting

## Context

The secondary inpainting region must contain a pixel after protected areas
have been excluded. Counting the detections or the final mask frames cannot
tell whether the remaining mask is all zeros. Check the final binary mask
before the crop and sampler branches can run.

## Decision

Hold Impact Pack image and mount changes pending approval of its required
Piexif dependency or evidence of an already supported compatible dependency.
Evaluate `FarDustProtectedMaskHasPixels` as a separate first-party fallback
on the current image. The candidate exposes one MASK input and one BOOLEAN
output through the ComfyUI extension API. It expects one final binary mask
of shape `[1, height, width]`. An all-zero mask returns false and any
supported pixel returns true. Missing, malformed, fractional and non-finite
inputs fail explicitly before the branch receives a value. Boolean and
standard floating-point CPU and CUDA tensors are accepted. Both the binary
check and pixel reduction run on the tensor's original device.

The proposed provider is Impact Pack 9.6.0 from the
[Comfy Registry](https://api.comfy.org/nodes/comfyui-impact-pack/versions/9.6.0).
The 2,664,026-byte archive has SHA-256
`10d1605828de4dc946d869b4551cb01fbbd6cb32bc3815051fd9075f1e087441`.
All 31 Python and dependency manifest files in the archive match Git blobs at
[the reviewed source commit](https://github.com/ltdrdata/ComfyUI-Impact-Pack/tree/b566dde6ba0b8451e6d4b8f3065ba0956ca9090b).
Its `ImpactIsNotEmptyMask` node returns one Boolean from `bool(mask.any())`
and accepts the final binary mask directly.

Piexif is imported unconditionally at startup and the source calls its
metadata APIs elsewhere. The existing image recipes and pinned ComfyUI
requirements do not declare it. A read-only lookup with the active v1.6.0
task's Python 3.12.3 on 2026-12-12 found neither the package metadata nor
the module. The lookup did not import any add-on or launch ComfyUI.
[Piexif](https://github.com/hMatoba/Piexif)
is MIT licensed and had 392 GitHub stars on 2026-12-12, below the 1,000-star
adoption threshold. The same-import [Piexif fork](https://pypi.org/project/piexif-fork/)
had 0 stars and offered a pre-release. Pillow already serves the image path,
but does not supply the `piexif` module or its API.

## Alternatives

KJNodes can count surviving mask frames after appending a nonzero sentinel and
providing two matched image frames. The active node inventory lacks its
`FilterZeroMasksAndCorrespondingImages` class. Its NumPy conversion also
requires CPU masks. ComfyUI v0.47.0 emits SAM3 masks on the intermediate
device, which defaults to CPU and changes with `--gpu-only`. Mask thresholding
preserves that device and mask compositing follows the destination device. The
deployed v1.6.0 manifest enables `--gpu-only`; an isolated CPU fixture alone
would therefore miss the device mismatch.
[KJNodes filter](https://github.com/kijai/ComfyUI-KJNodes/blob/2a64f592a9b27166642527dd42f759bc73431286/nodes/batchcrop_nodes.py#L428),
[ComfyUI SAM3](https://github.com/Comfy-Org/ComfyUI/blob/4ff9e8438fef74e5953a852e9ce22b738f0c837a/comfy_extras/nodes_sam3.py),
[ComfyUI device policy](https://github.com/Comfy-Org/ComfyUI/blob/4ff9e8438fef74e5953a852e9ce22b738f0c837a/comfy/model_management.py).

The stock math node only accepts scalar floats, integers and Booleans.
The fallback uses the pinned ComfyUI typed extension API and PyTorch
reduction. The [output gallery](comfyui_scoped_output_gallery_adr.md) remains
a separate extension with its own responsibility.
[ComfyUI extension types](https://github.com/Comfy-Org/ComfyUI/blob/4ff9e8438fef74e5953a852e9ce22b738f0c837a/comfy_api/latest/_io.py),
[ComfyUI math node](https://github.com/Comfy-Org/ComfyUI/blob/4ff9e8438fef74e5953a852e9ce22b738f0c837a/comfy_extras/nodes_math.py).

## Mount and image contract

The [fallback source](../../tools/protected-mask-node/comfy_extension/__init__.py)
is a stock loader package. For an isolated candidate, place that directory's
contents under `/data/config/comfy/custom_nodes/fardust_protected_mask`.
The existing extra path resolves it. The first-party node uses the image's
existing ComfyUI and PyTorch packages. It requires no model files, services
or installation step.

For a future Impact Pack adoption, use the following split.
Follow the [image ADR](comfyui_python312_cuda128_image_adr.md). Stage the
verified source once in the persistent custom-node root and resolve declared
Python dependencies in both active images under their existing Torch and CUDA
constraints. The archive provides no model weights or prestartup script.
Normal node import does not invoke `install.py`. On the first wildcard load,
the pack attempts to create its default INI when absent and falls back to its
in-memory defaults if the mount is read-only. Keep installer execution out of
staging because it can download SAM weights and remove legacy add-on paths.
Keep optional detector or classifier execution outside the predicate gate.

## Verification before adoption

From the repository root run the [contract tests](../../tests/test_protected_mask_node.py)
with `python -m unittest discover -s tests -p test_protected_mask_node.py`.
Without a test-device setting this runs lightweight CPU doubles. For each
native check, run the same command in a dedicated container from the pinned
image with the repository mounted read-only and ComfyUI on `PYTHONPATH`.
Set `COMFYUI_PROTECTED_MASK_TEST_DEVICE=cpu` with networking disabled,
then repeat with `COMFYUI_PROTECTED_MASK_TEST_DEVICE=cuda` in an approved
GPU fixture. Native mode uses the actual ComfyUI loader and checks the
requested intermediate device. It fails if that runtime is unavailable.
Before adoption, boot the same image with the staged folder under the stock
mount and verify its schema through loopback. The protected-area workflow must
also prove that fully protected B skips crop and sampling and that one
remaining pixel allows the B branch. Run these gates without model files
except where the separate workflow gate requires its already pinned assets.

The [hosted CPU job](../../.github/workflows/protected-mask-cpu.yml) discovers
the public image reference in the v1.6.0 release metadata. It checks the signed
annotated source tag and independently verifies the immutable image manifest,
configuration, platform and source revision. The ephemeral GitHub
`contents: read` token goes through standard input to the fixed GitHub
metadata requests. Registry import and Docker receive no token. Only a cold runner
imports the pinned image, with 45 GiB available before import and a 20 GiB
floor during and after import. The runner also requires 5 GiB available
memory before creating the 4 GiB fixture. Each hosted runner must show
actual fit. A smaller runner fails the check and retains its installed
toolchains. The boot and
[queue cases](../../scripts/verify_protected_mask_queue.py)
run with a read-only package mount, an empty Docker configuration and no
container network. The receipt requires the actual loader, the Manager
version and CSRF POST capability, and distinct prompts for the three exact
terminal outcomes. Success also requires verified absence of the full
container ID and ownership label after cleanup. An unconfirmed create
remains a failure and is never retried. The usual image build checks,
CUDA check and full workflow check remain separate.

Each pull-request image matrix entry also runs that predicate fixture
against its locally built candidate. The ordinary image smoke supplies its
expected Core and Manager versions. The fixture checks the image labels
for the checkout revision, PR head and matrix Dockerfile, then starts the
exact local image ID. The receipt keeps those three identities distinct,
reports the measured Docker storage root and its 20 GiB floor, and checks
the actual versions together with the mask outcomes. Its container has no
network and enables no registry pull. When Core or Manager changes,
the new versions are qualified here. The standalone hosted base check
continues to use the historical v1.6.0 digest and its original versions.
