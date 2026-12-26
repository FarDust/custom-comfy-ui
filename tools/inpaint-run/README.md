# inpaint-run

Runs `workflows/inpaint-crop-stitch.json` (FLUX.1 Fill dev + Inpaint Crop and Stitch) on a ComfyUI server.
Design, install list and verification: [ADR](../../docs/adr/comfyui_inpaint_workflow_adr.md).

```bash
export INPAINT_COMFYUI_URL=http://<comfyui-host>:<port>   # required
uv run --project tools/inpaint-run inpaint-run check       # read-only: node classes and model files
uv run --project tools/inpaint-run inpaint-run run image.png mask.png -p "a red scarf" -o out.png
```

The mask is white where the image is repainted. Settings (`INPAINT_` prefix): `COMFYUI_URL`, `WORKFLOW_PATH`, `TIMEOUT_S`, `POLL_INTERVAL_S`, `HTTP_TIMEOUT_S`.
The seed and prompt id are printed on stderr; the result path on stdout.
ComfyUI owns queue admission. `run` checks workflow dependencies, uploads the inputs, submits and waits on the server even when the caller cannot read host resource metrics.

Optional diagnostic: run `inpaint-run admit` on the Windows machine hosting ComfyUI to read `Win32_OperatingSystem.FreeVirtualMemory` and free space of the configured volume (`INPAINT_ADMISSION_VOLUME`). It compares readings with `INPAINT_ADMISSION_MIN_FREE_VIRTUAL_GIB` (12) and `INPAINT_ADMISSION_MIN_VOLUME_FREE_GIB` (6). It requires no ComfyUI URL and makes no server request. Diagnostic settings are independent of `run` and `check`. See the [queue and diagnostics ADR](../../docs/adr/comfyui_commit_admission_adr.md).

Exit codes: 0 success, 1 failure (missing node or model, server error, execution error, timeout, or unreadable source for the diagnostic), 2 configuration error, 3 only for an explicit `admit` diagnostic below threshold. The diagnostic does not decide whether the server accepts a prompt.
Tests: `uv run --project tools/inpaint-run pytest`.
