# Changelog

## Unreleased

### Private region worker 0.1.0

- Add the optional CPU region worker adapter with verified input and mask provenance, native queue submission, durable dispatch recovery, and targeted cancellation. See docs/adr/private_region_worker_adr.md.

### Inpaint run 0.3.0

- Fix: ComfyUI owns queue admission for all `inpaint-run` submissions. The CLI uploads and submits independently of Windows memory or free-space readings and diagnostic configuration. Actual server failures and workflow validation retain their existing errors.
- The existing `admit` command remains a read-only diagnostic with its 0/1/2/3 exit contract. Exit 3 means the diagnostic measured a value below threshold; there is no submission decision. Its text reports the observed threshold status.
- Breaking Python API (0.x): `run()` no longer accepts host probe or policy arguments; use `AdmissionSettings` and the separate diagnostic instead.

### Saved outputs

- Require an approved dedicated POSIX mount and an initialized catalog before enabling Saved outputs. Add explicit initialization, legacy migration with version-preserving rollback snapshots, checked SQLite backup and digest-bound restore without replacing an existing catalog.
- `tools/output-gallery` 0.2.1: accept and lock Pillow 13.0.0. Thumbnails of images with an alpha channel now use the same downsampling as opaque images, so newly generated ones differ slightly from those made with Pillow 12. The gallery lock sets the Pillow version for the whole ComfyUI runtime, so stock images built from this source move to Pillow 13. The image jobs, branch publishing and signed-tag releases need a new signed stock carrier first; see the gallery ADR.

### Dependencies

- Update the release tooling lockfile (handlebars 4.7.10, js-yaml 4.3.3, lodash and lodash-es 4.18.1) and drop the `@semantic-release/git` entries that `package.json` no longer declares.

### Container fixes

- Read the revision label of an existing immutable tag from registry metadata instead of pulling the image in the publish workflow, and require every remaining `docker pull` in a workflow to declare why it needs the layers. A resumed publish no longer transfers the whole image (about 11 GiB of registry egress).

- Advance both images to ComfyUI v0.48.0 and its paired Manager 4.6. Keep the Python 3.12, PyTorch CUDA 12.8, and mounted addon contracts, and rebase the cache-signature and origin patches on the new core pin. Run the protected-mask predicate against each locally built PR image.

- Avoid redundant DNS lookups when the origin middleware has already normalized a request to equal host and origin authorities. Both images verify the existing origin decisions during the build.

- Reduce allocation and garbage collection during expanded graph cache signature generation. Both images verify this patch against the pinned upstream source during the build.
- Include ComfyUI-Manager 3.39.2 dependencies in both images and verify they load when imported by a mounted custom node.

### Features

- Preserve the 6 GiB App Mode sandbox and record the full frontend typecheck requirement for both release variants.
- Give the App Mode application typecheck 5.5 GiB of V8 old space inside the unchanged 6 GiB sandbox. The full application program exceeded the previous 4 GiB limit in both release variants; the measurements are in the packaging ADR.
- Label every App Mode image with the final patched frontend tree that the qualifier and the OCI delta pin, instead of the product tree from before the declaration patch.
- Name the user of the App Mode CPU qualification container so PyTorch can resolve its cache directory under the runner UID, which the image has no passwd entry for.

- Package the native optional reference and protected mask nodes with the reviewed App Mode frontend in both release images. Set `COMFYUI_APP_MODE_ENABLED=true` to activate the package. Native CPU and Chromium results identify each image before publication.
- ComfyUI v0.47.0 introduced the native Depth Anything 3 and Qwen Image 2.1 nodes to these images. CPU startup checks continue to verify their registered schemas on v0.48.0 without loading model weights.
- `workflows/inpaint-crop-stitch.json`: FLUX.1 Fill dev inpainting with Inpaint Crop and Stitch (API format).
- `tools/inpaint-run` 0.1.0: Typer CLI that injects image, mask and prompt, waits on the history outputs and downloads the result; `check` verifies node classes and model files.
- `docs/adr/comfyui_inpaint_workflow_adr.md` and `docs/README.md`.

### Fixes (review of #3)

- `inpaint-run`: `/prompt` and `/history` responses are parsed into typed models; malformed bodies are explicit `ServerError`s instead of tracebacks or default values.
- `inpaint-run`: per-run unique upload names, so concurrent runs cannot overwrite each other's inputs.
- `inpaint-run`: the seed and prompt id are printed on stderr; the HTTP client is closed.
- `inpaint-run`: preflight accepts the V3 `COMBO` option shape of `/object_info`.
- `inpaint-run`: tests use `httpx.MockTransport` instead of `respx` (below the library bar) and are split by layer.

## 0.2.0 - 2026-12-22

### Inpaint run admission

- `tools/inpaint-run` 0.2.0: admit a job only while `Win32_OperatingSystem.FreeVirtualMemory` is at least 12 GiB and `I:` has at least 6 GiB free. A refusal reports the live reading and its UTC stamp and exits 3 before any upload or submit; an unreadable source exits 1. Adds `inpaint-run admit` (needs no `INPAINT_COMFYUI_URL`) and the `INPAINT_ADMISSION_*` settings, which accept 8 to 64 GiB (commit) and 4 to 256 GiB (volume) and reject `inf` and `nan`. Decision in `docs/adr/comfyui_commit_admission_adr.md`.
- Breaking Python API (acceptable in 0.x): `inpaint_run.application.run.run()` now requires the `probe` and `policy` arguments; callers inject them from the composition root.
