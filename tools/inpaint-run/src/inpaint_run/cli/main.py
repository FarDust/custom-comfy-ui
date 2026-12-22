from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from rich.console import Console

from inpaint_run.adapters.host_probe import WindowsHostProbe
from inpaint_run.adapters.http_client import HttpComfyClient
from inpaint_run.adapters.settings import AdmissionSettings, Settings
from inpaint_run.application.run import RunRequest, run
from inpaint_run.domain import admission, preflight, workflow
from inpaint_run.domain.errors import AdmissionRefusedError, InpaintError

app = typer.Typer(help="Run the inpaint-crop-stitch ComfyUI workflow.", no_args_is_help=True)
err = Console(stderr=True)
EXIT_REFUSED = 3  # admission refused: nothing submitted, safe to retry later


def _settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        err.print(f"[red]configuration error[/red]: {exc}\nSet INPAINT_COMFYUI_URL.")
        raise typer.Exit(2) from exc


def _admission_settings() -> AdmissionSettings:
    """Admission thresholds only: the read-only `admit` command needs no ComfyUI URL."""
    try:
        return AdmissionSettings()
    except ValidationError as exc:
        err.print(f"[red]configuration error[/red]: {exc}")
        raise typer.Exit(2) from exc


def _build() -> tuple[Settings, HttpComfyClient, workflow.Graph]:
    """Composition root: the only place settings are read and adapters are built."""
    settings = _settings()
    graph = workflow.load_graph(settings.workflow_path)
    client = HttpComfyClient(str(settings.comfyui_url), timeout_s=settings.http_timeout_s)
    return settings, client, graph


@app.command("run")
def run_cmd(
    image: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    mask: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="White = inpaint")],
    prompt: Annotated[str, typer.Option("--prompt", "-p")],
    output: Annotated[Path, typer.Option("--output", "-o")] = Path("result.png"),
    seed: Annotated[int | None, typer.Option(help="Random when omitted")] = None,
) -> None:
    """Inpaint IMAGE where MASK is white, writing the stitched result to OUTPUT."""
    try:
        settings, client, graph = _build()
        with client, err.status("waiting for ComfyUI history outputs"):
            result = run(
                client,
                graph,
                RunRequest(image=image, mask=mask, prompt=prompt, output=output, seed=seed),
                timeout_s=settings.timeout_s,
                poll_s=settings.poll_interval_s,
                probe=WindowsHostProbe(),
                policy=settings.admission_policy(),
            )
    except AdmissionRefusedError as exc:
        err.print(f"[yellow]refused[/yellow]: {exc}")
        raise typer.Exit(EXIT_REFUSED) from exc
    except InpaintError as exc:
        err.print(f"[red]failed[/red]: {exc}")
        raise typer.Exit(1) from exc
    err.print(f"seed {result.seed}, prompt {result.prompt_id}")
    typer.echo(str(result.output))


@app.command("check")
def check_cmd() -> None:
    """Read-only: verify the server has every node class and model the workflow needs."""
    try:
        _, client, graph = _build()
        with client:
            preflight.check(graph, client.object_info())
    except InpaintError as exc:
        err.print(f"[red]failed[/red]: {exc}")
        raise typer.Exit(1) from exc
    typer.echo("ok")


@app.command("admit")
def admit_cmd() -> None:
    """Read-only: print the live host reading and exit 3 when admission would be refused."""
    try:
        policy = _admission_settings().admission_policy()
        reading = admission.admit(WindowsHostProbe(), policy)
    except AdmissionRefusedError as exc:
        err.print(f"[yellow]refused[/yellow]: {exc}")
        raise typer.Exit(EXIT_REFUSED) from exc
    except InpaintError as exc:
        err.print(f"[red]failed[/red]: {exc}")
        raise typer.Exit(1) from exc
    typer.echo(
        f"admitted at {reading.stamp}: FreeVirtualMemory "
        f"{reading.free_virtual_bytes / admission.GIB:.2f} GiB, "
        f"{reading.volume} free {reading.volume_free_bytes / admission.GIB:.2f} GiB"
    )
