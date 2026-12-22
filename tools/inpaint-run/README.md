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
Admission: before any request, `run` reads `Win32_OperatingSystem.FreeVirtualMemory` and the free space of `INPAINT_ADMISSION_VOLUME` (default `I:`) on the host that runs ComfyUI, and refuses below `INPAINT_ADMISSION_MIN_FREE_VIRTUAL_GIB` (12) or `INPAINT_ADMISSION_MIN_VOLUME_FREE_GIB` (6). `inpaint-run admit` prints the reading. Run it on gabriel-pc; other hosts cannot read the source and fail explicitly. See the [admission ADR](../../docs/adr/comfyui_commit_admission_adr.md).
Exit codes: 0 success, 1 failure (missing node or model, unreadable admission source, server error, execution error or timeout), 2 configuration error, 3 admission refused (nothing submitted; retry later).
Tests: `uv run --project tools/inpaint-run pytest`.
