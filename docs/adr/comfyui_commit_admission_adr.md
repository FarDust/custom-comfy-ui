# ADR: ComfyUI owns prompt admission

Status: accepted, 2026-12-26. Supersedes the client-side admission decision of 2026-12-22.

## Context

A December 2026 incident linked WSL model loads to rising Windows commit and temporary exhaustion of the volume holding paging and swap files. The prior decision recorded a SAM3 and SDXL load adding about 8 GiB of commit. It imposed live local commit and volume thresholds on the agent CLI as a precaution.

ComfyUI is the authority for its own queue. The CLI may call a remote server and its caller's resource measurements can be unrelated to the executing host. Even on the same host, a prompt queued now may start later, and concurrent callers may observe the same headroom. A caller-side measurement cannot establish the resources available when a prompt starts.

## Decision

The application `run()` uses the injected ComfyUI HTTP client and submits through `/prompt` after checking workflow dependencies and uploading inputs. ComfyUI controls prompt acceptance and ordering. HTTP errors, execution failures, timeouts and unavailable outputs propagate through the existing error contract.

The explicit `inpaint-run admit` command remains a standalone, read-only diagnostic for existing callers. It uses the Windows host probe and diagnostic settings independently of `run` and `check`. It makes no request to ComfyUI. Its exit codes retain compatibility (0 for within thresholds, 3 for below thresholds, 1 for an unreadable source, and 2 for invalid configuration).

| Diagnostic signal | Source | Default threshold | Accepted range |
| --- | --- | --- | --- |
| Commit headroom | WMI `Win32_OperatingSystem.FreeVirtualMemory` | 12 GiB | 8–64 GiB |
| Volume free space | `shutil.disk_usage` of `INPAINT_ADMISSION_VOLUME` | 6 GiB | 4–256 GiB |

These thresholds retain the historical incident-derived diagnostic defaults. Both numeric values reject non-finite or out-of-range inputs. Normal submission uses separate settings and is independent of the diagnostic configuration and host probe.

## Alternatives

- Client-side admission was the previous precaution. Its local observations cannot predict execution-time resources or represent a remote server's capacity.
- An additional queue or lock would duplicate ComfyUI's ownership of ordering and introduce contention.
- Runtime host pressure and model reuse are operational concerns that should be separately investigated using host and execution evidence. They do not change the client's submission contract.
- The diagnostic preserves the existing maintained pywin32 WMI client on Windows. The previous decision documented roughly 5,000 GitHub stars (above the 1,000 threshold) and a PSF-style licence.

## Consequences

The CLI submits to local or remote ComfyUI even if the caller has low commit, low disk space or an unavailable diagnostic source. Queue acceptance and execution failures remain observable from the server, including production incidents that require independent root-cause remediation. The standalone diagnostic remains useful to operators without affecting submission.

The Python application API removes the mandatory host probe and policy parameters. The command-line `run` invocation retains its arguments. The package records this API change in version 0.3.0.

## Verification

- `tools/inpaint-run/tests/test_cli.py` exercises real HTTP adapter wiring against a mock server, with low commit, low volume, an unreadable probe or invalid diagnostic configuration. Every run reaches prompt submission and retrieves the output without constructing a host probe.
- The CLI regression test also checks that a server-side queue refusal is surfaced, with the exact upload and submission requests and no output file.
- `tools/inpaint-run/tests/test_admission.py`, `test_host_probe.py` and `test_settings.py` preserve diagnostic thresholds, explicit failure reporting and independent settings validation.
