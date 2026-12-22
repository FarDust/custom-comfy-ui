# ADR: Admit ComfyUI jobs by commit headroom and volume free space

Status: accepted, 2026-12-22. Review: 2027-01-19 (SCL), or earlier after any panic or `I:` alarm.

## Context

On gabriel-pc, ComfyUI runs in the WSL2 VM. A prompt that loads SAM3 and an SDXL checkpoint raised `vmmemWSL` private bytes from about 25 GB to 33 GB. Windows charges those bytes as VM commit, so it grew `I:\pagefile.sys` to 27.5 GB while the WSL swap file (`wsl-swap.vhdx`, 16.2 GB) stayed on the same volume. On 2026-12-19, `I:` free fell from 11.9 GB to 0.4 GB in 8 minutes; commit peaked at 66.6 to 67.3 GB of 74.5 GB. The pagefile shrinks again when commit falls, so every model load repeats the swing. The full measurement is in the Agent Memory vault note "I drive free 11.9 to 0.4 GB in 8 minutes from ComfyUI model loads charged as VM commit 2026-12-19".

The cause is the load itself, so the fix is at the submitter: do not queue a load the host cannot absorb. Normal user edits from the Inpainter apps keep going straight to the backend queue (the 2026-12-20 decision in the Inpainter Launcher documentation); this ADR gates only the agent-side submitter, `tools/inpaint-run`, which is the only agent code in this repository that calls `/prompt`. `image-review comfyui publish` is read-only on ComfyUI and `comfyui-lora-pull` downloads files, so neither queues model loads.

## Decision

`inpaint-run` takes two live measurements before any server call and refuses the job when either is below its threshold:

| Signal | Source | Default threshold | Reason |
| --- | --- | --- | --- |
| Commit headroom | `Win32_OperatingSystem.FreeVirtualMemory` (KiB, read through WMI with pywin32) | 12 GiB (`INPAINT_ADMISSION_MIN_FREE_VIRTUAL_GIB`) | A SAM3 plus SDXL load adds about 8 GB of commit; 4 GiB of margin. The 2026-12-19 peak left 7.2 GiB, and the quiet state 17 GiB. |
| Volume free space | `shutil.disk_usage` of `INPAINT_ADMISSION_VOLUME` (`I:`) | 6 GiB (`INPAINT_ADMISSION_MIN_VOLUME_FREE_GIB`) | Stays above the 4 GiB alarm floor in force since 2026-12-18 with room for a partial pagefile growth. |

Behavior:

- `inpaint_run.domain.admission` holds the typed `HostReading`, `AdmissionPolicy`, the `HostProbe` port and `admit()`. `adapters/host_probe.py` is the Windows adapter; the composition root (`cli/main.py`) injects it, and `run()` requires `probe` and `policy`.
- A refusal raises `AdmissionRefusedError` whose message carries the live values, each threshold and the UTC stamp of the reading, and states that nothing was submitted. The CLI prints it and exits 3, which callers treat as "retry later", distinct from failure (exit 1).
- A missing or unreadable source (WMI error, volume missing, a non-Windows host) raises `AdmissionSourceError`, exit 1. The decision never falls back to "admit". There is no switch that turns the gate off: the two thresholds are tunable only inside fixed bounds (see "Threshold bounds"), and `inf`, `nan` or out-of-range values fail settings validation with a clear error.
- `inpaint-run admit` is a read-only command that prints the reading and exits 3 when a run would be refused.
- Admission is a measured signal against one budget per host, not a lock or a serial queue: any number of agents may run concurrently while headroom holds, as in the parallel-agents policy (ledger, not locks). Admission is checked at submit time and is not a reservation, so concurrent submitters can each pass the check; the backend queue remains the ordering mechanism.

### Threshold bounds

| Setting | Accepted range | Why |
| --- | --- | --- |
| `INPAINT_ADMISSION_MIN_FREE_VIRTUAL_GIB` | 8 to 64 GiB (default 12) | The floor is the roughly 8 GB of commit that one SAM3 plus SDXL load adds: a lower threshold would admit a job the host cannot absorb, which is the gate disabled in practice. The ceiling sits below the 74.5 GB commit limit, so a typo cannot make every job refuse for good. |
| `INPAINT_ADMISSION_MIN_VOLUME_FREE_GIB` | 4 to 256 GiB (default 6) | The floor is the 4 GiB `I:` alarm floor in force since 2026-12-18. The ceiling is a sanity cap above any volume this host uses for the pagefile. |

Both fields reject `inf` and `nan` at validation, so a non-finite value fails with a settings error instead of a traceback in the byte conversion. `tests/test_settings.py` covers the bounds and the rejection.

### Intended refusal on a low-commit host

The live reading on 2026-12-22 was about 4.1 GiB against the 12 GiB threshold, so `inpaint-run` is refused on gabriel-pc while the host is low on commit. This is intended: it protects the host (the 2026-12-19 `I:` exhaustion), the refusal is explicit (exit 3, live values and UTC stamp, nothing uploaded or submitted) and it never passes silently. A human recovers by freeing commit (close memory-heavy applications or let the VM release memory) until `inpaint-run admit` exits 0, then retries. There is no bypass.

## Alternatives

- Lock or serial queue between agents: rejected by policy; it hides the cause and blocks when headroom exists.
- Cap WSL memory or swap in `.wslconfig`: rejected; it shrinks the workload instead of gating it and needs Gabriel's approval.
- `ctypes` `GlobalMemoryStatusEx` (no dependency): `ullAvailPageFile` is the same commit headroom, but the agreed signal is `Win32_OperatingSystem.FreeVirtualMemory`, which operators already read in the vault evidence. pywin32 (mhammond/pywin32, about 5,000 GitHub stars, PSF-style licence, Windows-only marker) is the maintained WMI client; `psutil` has no `FreeVirtualMemory`.
- Remote probe (HTTP exporter) so that runs from cluster nodes can be admitted: not built here; today a Linux or remote run is refused with a message to run on the ComfyUI host. Follow-up when a host-metrics endpoint exists.
- Model-reuse ordering (load SAM3 and SDXL once per batch): a separate change in the workflow and queue ordering, tracked outside this ADR.

## Consequences

- Runs from non-Windows hosts fail explicitly until a remote probe exists.
- Thresholds are heuristics from one incident; adjust them through the settings and record the new values here at the review date.
- The check is a point-in-time reading; a job admitted at 12.1 GiB may still see headroom drop during its load.

## Verification

- `tests/test_admission.py`: below and above each threshold, exactly at the threshold, both breaches reported, unreadable source propagates.
- `tests/test_host_probe.py`: KiB conversion and UTC stamp, missing volume, non-Windows host, and a live WMI read on Windows.
- `tests/test_run.py` and `tests/test_cli.py`: a refused run uploads and submits nothing and exits 3; an unreadable source exits 1.
- Live reading on gabriel-pc on 2026-12-22: `FreeVirtualMemory` 4.3 million KiB (about 4.1 GiB), below the 12 GiB threshold, so `inpaint-run admit` would refuse on that reading.
