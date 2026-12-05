import sqlite3
from pathlib import Path
from typing import Annotated

import typer
from aiohttp import web
from pydantic import ValidationError
from rich.console import Console

from .composition import (
    CatalogSettings,
    ServerSettings,
    create_application,
    open_gallery,
)
from .domain import AssetUnavailable, ImportConflict, ImportManifest

app = typer.Typer(no_args_is_help=True)
diagnostics = Console(stderr=True)
MAX_MANIFEST_BYTES = 1024 * 1024


@app.command("import-manifest")
def import_manifest(
    manifest: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
) -> None:
    """Register verified historical images for one Keycloak subject."""
    try:
        with manifest.open("rb") as contents:
            payload = contents.read(MAX_MANIFEST_BYTES + 1)
        if len(payload) > MAX_MANIFEST_BYTES:
            raise ValueError("gallery manifest exceeds 1 MiB")
        records = ImportManifest.model_validate_json(payload)
        added = open_gallery(CatalogSettings()).import_manifest(records)
    except (
        AssetUnavailable,
        ImportConflict,
        OSError,
        sqlite3.Error,
        ValueError,
    ) as error:
        message = (
            "invalid gallery settings or manifest"
            if isinstance(error, ValidationError)
            else str(error)
        )
        diagnostics.print(f"Gallery import failed: {message}", markup=False)
        raise typer.Exit(1) from error
    Console().print(f"Registered {added} output files.")


@app.command()
def serve(port: Annotated[int, typer.Option(min=1, max=65535)] = 8080) -> None:
    """Run the owner-scoped gallery API on a private bind address."""
    try:
        application = create_application(ServerSettings())
    except (OSError, sqlite3.Error, ValueError) as error:
        message = (
            "invalid gallery server settings"
            if isinstance(error, ValidationError)
            else str(error)
        )
        diagnostics.print(f"Gallery startup failed: {message}", markup=False)
        raise typer.Exit(1) from error
    web.run_app(application, host="127.0.0.1", port=port, access_log=None)
