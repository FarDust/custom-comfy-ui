# ADR: Flux.1 Fill + Inpaint Crop and Stitch workflow and the `inpaint-run` CLI

Status: accepted, 2026-11-28. End-to-end run on the live instance is the one open gate (see Verification).

## Context

Gabriel asked whether the ComfyUI inpainting flow was ready; it was not started, only research existed (vault corpus of 18,120 dated sources, 2026-11-22). The target is an RTX 5090 (32 GB) behind the `vision-generation_comfy-gpu` Swarm service. SD1.5 is obsolete for him and he mostly runs Pony (SDXL lineage) because it fits. Corpus evidence used (all `source-reported`, years of sources stated in the vault notes):

- Crop-and-stitch grew from 9 graphs up to 2024 to 426 in 2025-26 and replaced `VAEEncodeForInpaint` (33 % to 12 % of inpainting graphs; 6 % in the firm 2025-26 fraction). It keeps unmasked pixels identical to the original and avoids the whole-image VAE round trip (15 to 18 % of threads) and visible seams (17 %).
- Model families in 2025-26 inpainting graphs: Flux Fill 13 % (15 % firm), Qwen-Image / Qwen-Image-Edit 15 %, Flux Kontext 4 %, Z-Image 3 %, SD1.5 9 %. Pony, Illustrious and NoobAI samples are too small (42, 52, 14 graphs) to conclude.
- Typical Flux Fill settings in graphs: denoise 1, cfg near 1 (median 1 in the firm fraction), about 20 steps, mask grow about 6 px.
- 32 GB: sources say Flux.1 dev/Fill fits (fp8 or bf16 with text-encoder offload); only Wan VACE 14B has no margin.

## Decision

1. Model: **FLUX.1 Fill [dev]**, a model trained for mask-conditioned fill (denoise 1), with `FluxGuidance` 30, `KSampler` cfg 1, euler/normal, 20 steps, plus `DifferentialDiffusion` and `InpaintModelConditioning`. Weights are bf16 (23.8 GB) with T5-XXL fp16 and CLIP-L; ComfyUI offloads the text encoders, which leaves headroom on 32 GB. If memory is tight, set `weight_dtype` to `fp8_e4m3fn` on the model loader and use the fp8 T5 file.
2. Pattern: **Inpaint Crop and Stitch (Improved)** around the sampler: crop with context factor 1.5 and 1024x1024 target, mask expand 6 px and blend 32 px, GPU mode, then stitch back into the original.
3. Only one custom node pack is required; everything else is ComfyUI core.
4. Tooling: `tools/inpaint-run` is a `uv` package (Python >=3.12, Typer, Rich, pydantic-settings, httpx) with domain / application / adapters / cli layers. The workflow is API format and nodes are found by `_meta.title`, so the file can be re-exported without breaking injection. The CLI reads `INPAINT_COMFYUI_URL` (required, no default host).
5. Failure policy: a preflight reads `/object_info` (both the legacy `[[options], {...}]` and the V3 `["COMBO", {"options": [...]}]` combo shapes) and fails before uploading when a node class or model file is absent; `/prompt` and `/history` bodies are parsed into pydantic models (`domain/history.py`) with required image `filename`, `subfolder` and `type`, so a malformed response is a `ServerError`, never a default; uploads get a per-run unique name because ComfyUI's input folder is shared and `overwrite` is on; the seed and prompt id are printed on stderr so a result can be reproduced; success is declared only when `/history/<id>` carries outputs of the `Result` node and the downloaded file is non-empty; execution errors, timeouts, malformed responses and rejected graphs are nonzero exits.

### Dependency bar (stars read from GitHub on 2026-11-28)

| Component | Provider | Stars / likes | Licence | Role |
| --- | --- | --- | --- | --- |
| ComfyUI core | comfyanonymous (Comfy Org) | 149,031 | GPL-3.0 | runtime and all core nodes |
| ComfyUI-Inpaint-CropAndStitch | lquesada | 1,222 (above 1,000) | GPL-3.0 | `InpaintCropImproved`, `InpaintStitchImproved` |
| FLUX.1-Fill-dev weights | Black Forest Labs (first party) | 1,400 likes on Hugging Face | FLUX.1 [dev] Non-Commercial License (gated) | inpainting model |
| flux_text_encoders (clip_l, t5xxl) | comfyanonymous | 1,523 likes | Apache-2.0 | text encoders |
| httpx | Encode | above 14,000 | BSD-3-Clause | HTTP client |
| Typer, Rich, pydantic, pydantic-settings | Tiangolo, Textualize, Pydantic | each above 1,000 | MIT | CLI, output, settings, response schemas |
| pytest, ruff (dev only) | pytest-dev, Astral | 14,787 / 51,474 | MIT | tests, lint and format |

HTTP tests use httpx's own `httpx.MockTransport` (first party). `respx` was considered and dropped in review: 847 stars, below the bar, and not first party.

Licence consequence: FLUX.1 Fill dev is non-commercial; fine for personal use, a blocker for commercial output (see Alternatives).

## Install list (exact files, sources, sizes; sizes from the Hugging Face API)

| File | Folder | Source | Size |
| --- | --- | --- | --- |
| `flux1-fill-dev.safetensors` | `models/diffusion_models/` (also read from `models/unet/`) | huggingface.co/black-forest-labs/FLUX.1-Fill-dev (accept the licence) | 23,804,922,408 B (23.8 GB) |
| `t5xxl_fp16.safetensors` | `models/text_encoders/` (or `models/clip/`) | huggingface.co/comfyanonymous/flux_text_encoders | 9,787,841,024 B (9.8 GB) |
| `clip_l.safetensors` | `models/text_encoders/` | same repo | 246,144,152 B (0.25 GB) |
| `ae.safetensors` | `models/vae/` | huggingface.co/black-forest-labs/FLUX.1-Fill-dev (same file as in FLUX.1-dev) | 335,304,388 B (0.34 GB) |
| custom node pack `ComfyUI-Inpaint-CropAndStitch` | `custom_nodes/` | github.com/lquesada/ComfyUI-Inpaint-CropAndStitch (no Python dependencies; registry id `comfyui-inpaint-cropandstitch`) | small |

Total about 34.2 GB of model files. On the Swarm service these go through the rclone-backed models and custom-nodes volumes; that change belongs to the service owner and was not made here.

## Alternatives

- **Qwen-Image-Edit 2511** (Apache-2.0): 15 % of recent graphs and the right choice if commercial use appears; sources recommend 24 GB (NF4 under 20 GB), and mask-guided edits use less standard graphs. Kept as the next workflow variant.
- **Pony / Illustrious / NoobAI inpaint (SDXL lineage)**: Gabriel's usual family and light on VRAM, but the public inpainting sample is too small to pick settings from; planned variant using the same Crop/Stitch pattern with `SetLatentNoiseMask` and denoise 0.5 to 0.8.
- **Flux Kontext / Flux.2 Klein / Z-Image**: instruction or turbo editing, less mask-faithful than a fill model, smaller samples (4 %, n/a, 3 %).
- **BrushNet / PowerPaint**: 1 % of recent graphs, `diffusers` import failures are the top install complaint.
- **LaMa**: non-generative filler for watermark or object removal, cannot invent content from a prompt.
- **VAEEncodeForInpaint without crop**: declining pattern, whole-image VAE round trip.
- **Impact Pack detailers**: automatic detection, but 937 graphs of heavier chains; not needed for a user-supplied mask.

## Consequences

- One 24 GB model plus encoders is a large first download and a cold-load cost on a cached rclone volume.
- GPL-3.0 node pack and a non-commercial model constrain redistribution of outputs for commerce.
- The workflow depends on node titles; renaming a titled node fails fast at load, not at runtime.
- The default workflow path resolves from the repository checkout; installed elsewhere, set `INPAINT_WORKFLOW_PATH`.

## Verification

- Done: 44 pytest tests (`uv run --project tools/inpaint-run pytest`), split by layer (`test_workflow`, `test_preflight`, `test_run`, `test_http`, `test_cli`), cover graph injection (inputs, overrides, immutability, blank prompt, missing or duplicate titles, UI-format rejection, link integrity of the shipped workflow), preflight (missing node class, missing model, malformed `/object_info`, V3 combo shape), the run use case (success, reported seed, unique upload names, nothing uploaded when a node or model is missing, execution error, timeout, completed without outputs, no images, empty download), the HTTP adapter (HTTP 500, connection failure, non-JSON, non-object, rejected graph, missing `prompt_id`, five malformed `/history` shapes, upload without `name`) and the CLI end to end through the real adapter on a mock transport (success writes the downloaded file, malformed history and empty download exit 1 without writing). `ruff check` and `ruff format --check` are clean.
- Review 2026-11-28 (independent self-review, CodeRabbit gave no line review): every node class and input name was checked against ComfyUI master (`nodes.py`, `comfy_extras/nodes_flux.py`, `nodes_differential_diffusion.py`) and lquesada `inpaint_cropandstitch.py` main; stars and licences above re-read from GitHub and the Hugging Face API. Pre-existing CI defect found: `build-images` fails on every pull request (tag built from `refs/pull/<n>/merge`) and pushes `:latest` from PR builds; tracked in issue #4, outside this change.
- Not done: no ComfyUI URL for the Swarm instance is documented in the vault without credentials, so `/object_info` was not read and no real image was generated. Gate remaining: set `INPAINT_COMFYUI_URL`, run `inpaint-run check`, install anything it lists, then `inpaint-run run image.png mask.png -p "..."` and inspect the result for seams and untouched pixels.
- Open risks to confirm in that run: exact VRAM peak at 1024x1024 with bf16 weights, and that the installed ComfyUI version matches master (`InpaintModelConditioning.noise_mask` exists there as of 2026-11-28).

Evidence: vault notes `ComfyUI inpainting what is recent 2025-2026 and what fits 32 GB 2026-11-22`, `... model families ...`, `... node choices ...`, `... piecewise editing patterns ...`, `... failure modes ...`, `ComfyUI-Inpaint-CropAndStitch`.
