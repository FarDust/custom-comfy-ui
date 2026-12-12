# ADR: Optional reference image selection

## Context

An image-editing App should accept a base image and two prompts even when the
user supplies no reference. Stock `LoadImage` requires an existing file.
ComfyUI validates its linked inputs before lazy execution, so disabling an
affected branch later cannot waive the loader's validation.

## Decision

`FarDustOptionalReferenceImage` exposes a native image-upload combo with
`No reference` as its default and reset selection. The picker is a required
widget because ComfyUI frontend 1.61.13 only adds native image upload controls
to required combo inputs. The string is the only absent selection and cannot
be mistaken for an allowed image filename. Absence returns `(None, False)`
without touching an image. A missing input key is a malformed request.

The V3 combo declares `image_upload_empty_value` with the same value as the
default and first allowed option. Core includes this key alongside the native
`image_upload` flag in `/object_info`. The compatible App Mode frontend uses
the declared choice when clearing the native picker, and skips file previews
and asset lookup for that choice.

A provided selection must resolve within Core's permitted image directories
and identify a regular image file. The extension delegates the file resolution,
image format classification, content fingerprint, and decoding to Core. An
invalid selection fails validation. A file that becomes unreadable or fails
decoding after validation fails execution. Any successfully decoded image,
including an all-black image, returns `(image, True)`. The extension registers
through ComfyUI's V3 API and uses the existing upload transport and dependencies.

The reference graph can feed the image directly into a native nullable
reference consumer when its conditioning semantics match. If it requires VAE
encoding, the graph must gate that work with `has_image`. Keep the base image,
the two prompts and protected-region outputs independent of the reference
selection. An affected output can fail while independent output roots remain
eligible under Core's partial validation.

## Alternatives

KJNodes meets the adoption threshold (3,533 stars, GPL-3.0), but
`LoadAndResizeImage` requires an actual file. Easy-Use also meets it (2,869
stars, GPL-3.0), but `PassOrNone` accepts an optional connection without a file
picker. Registry MPI distinguishes loaded inputs from empty ones but treats
an invalid filename as empty or uses a fallback. Mosael provides an explicit
empty selection, but its upstream MIT package had 0 stars, no verified
Registry release, and no recognized provider was established. These sources
were checked on 2026-12-12.

[KJNodes loader](https://github.com/kijai/ComfyUI-KJNodes/blob/2a64f592a9b27166642527dd42f759bc73431286/nodes/image_nodes.py),
[Easy-Use logic](https://github.com/yolain/ComfyUI-Easy-Use/blob/f141539dfea4e69ac742967d5380cf97d60c007d/py/nodes/logic.py),
[MPI Registry](https://registry.comfy.org/publishers/mad-pony-interactive/nodes/ComfyUi-MpiNodes),
[Mosael loader](https://github.com/Alndaly/ComfyUI-Mosael-Plugins/blob/49278f75eb4e7310024a6d41b0c2812625a4630a/nodes/optional_loader.py).

## Frontend limitation

Frontend 1.61.13 adds the upload button on the graph canvas and hides it on
the panel surface used by App Mode. App Mode's built-in drop indicator and
visible file picker are bound to the literal `LoadImage`, `LoadVideo` and
`LoadAudio` node types. Promoting this extension's combo can expose the empty
selection and file list, but it does not surface the native file picker.
The node package provides the backend contract. A saved App also needs the
compatible frontend and a native browser verification of the picker on its
target release. Unmodified frontend 1.62.1 also uses the built-in type list.

[Core loader](https://github.com/Comfy-Org/ComfyUI/blob/v0.48.0/nodes.py#L1581),
[native upload registration](https://github.com/Comfy-Org/ComfyUI_frontend/blob/bbd4f88a9dd8e0f91d7b027d3f44b578b170e560/src/extensions/core/uploadImage.ts),
[native upload button](https://github.com/Comfy-Org/ComfyUI_frontend/blob/bbd4f88a9dd8e0f91d7b027d3f44b578b170e560/src/renderer/extensions/vueNodes/widgets/composables/useImageUploadWidget.ts),
[App Mode drop indicator](https://github.com/Comfy-Org/ComfyUI_frontend/blob/bbd4f88a9dd8e0f91d7b027d3f44b578b170e560/src/components/builder/useLoaderDropIndicator.ts).

## Verification

Run the [contract tests](../../tests/test_optional_reference_node.py) against
API doubles with `uv run --no-project --offline --python 3.12 python -m unittest
discover -s tests -p test_optional_reference_node.py`. They verify the
registration declaration, absence, invalid inputs, decoding failure and
reuse of native behavior. They do not start ComfyUI.

On an isolated pinned Core CPU checkout with its own disposable input folder,
run the same test command with `COMFYUI_OPTIONAL_REFERENCE_NATIVE_SCHEMA=1` and
the checkout importable. This additionally uses Core's custom-node loader and
asserts the real V1 schema exported by the V3 class, including the required
stock upload combo, file choices and matching default and clear value. It is
skipped in the double-only lane. Verify that metadata in `/object_info` when
starting the same isolated Core. Use the pinned Core
to validate and execute a tiny graph against a synthetic image, omitted key,
explicit empty selection, valid black PNG, missing and corrupt files. Compare
valid decode and fingerprint against stock `LoadImage` and verify that the
empty result reaches the intended nullable consumer without encoding a
placeholder. Once the frontend supports the visible picker, test on a pinned
browser by opening the saved App, running with no reference, uploading from
the App, then clearing and reopening. Check both prompt labels, required base
image, final result, intermediate outputs and the protected mask. Keep the
actual worker and active jobs out of those checks.
