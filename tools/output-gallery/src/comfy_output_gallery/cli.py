import sqlite3
from pathlib import Path
from typing import Annotated

import typer
from aiohttp import web
from pydantic import ValidationError
from rich.console import Console

from .adapters.catalog_recovery import (
    backup_catalog as write_backup,
)
from .adapters.catalog_recovery import (
    initialize_catalog,
    pin_destination,
)
from .adapters.catalog_recovery import (
    migrate_catalog as upgrade_catalog,
)
from .adapters.catalog_recovery import (
    restore_catalog as write_restore,
)
from .adapters.sqlite import pin_catalog
from .composition import (
    MountedCatalogSettings,
    ServerSettings,
    TransferCatalogSettings,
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
        settings = MountedCatalogSettings()
        added = open_gallery(settings).import_manifest(records)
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


def _storage_failure(operation: str, error: Exception) -> typer.Exit:
    message = (
        "invalid gallery storage settings"
        if isinstance(error, ValidationError)
        else str(error)
    )
    diagnostics.print(f"Gallery {operation} failed: {message}", markup=False)
    return typer.Exit(1)


@app.command("init-catalog")
def init_catalog() -> None:
    """Initialize a new catalog on the configured dedicated mount."""
    try:
        settings = MountedCatalogSettings()
        verify = pin_destination(settings.database_path, settings.verify_mount)
        initialize_catalog(settings.database_path, verify)
    except (OSError, sqlite3.Error, ValueError) as error:
        raise _storage_failure("initialization", error) from error
    Console().print("Initialized gallery catalog.")


@app.command("migrate-catalog")
def migrate_catalog() -> None:
    """Upgrade a supported legacy catalog while the gallery is stopped."""
    try:
        settings = MountedCatalogSettings()
        verify = pin_catalog(settings.database_path, settings.verify_mount)
        upgrade_catalog(settings.database_path, verify)
    except (OSError, sqlite3.Error, ValueError) as error:
        raise _storage_failure("migration", error) from error
    Console().print("Migrated gallery catalog.")


@app.command("backup-catalog")
def backup_catalog(
    destination: Annotated[Path, typer.Argument()],
    legacy: Annotated[
        bool, typer.Option("--legacy", help="Snapshot a supported legacy v0 catalog.")
    ] = False,
) -> None:
    """Write an integrity-checked online snapshot to a fresh scratch file."""
    try:
        settings = TransferCatalogSettings()
        scratch = settings.scratch_for(destination)
        source = pin_catalog(settings.database_path, settings.verify_mount)
        target = pin_destination(destination, lambda: scratch.verify(destination))
        digest = write_backup(
            settings.database_path, destination, source, target, legacy=legacy
        )
    except (OSError, sqlite3.Error, ValueError) as error:
        raise _storage_failure("backup", error) from error
    Console().print(f"Catalog backup SHA-256 {digest}", soft_wrap=True)


@app.command("restore-catalog")
def restore_catalog(
    source: Annotated[Path, typer.Argument()],
    sha256: Annotated[
        str, typer.Option(help="Expected SHA-256 from the backup receipt.")
    ],
    legacy: Annotated[
        bool,
        typer.Option(
            "--legacy", help="Restore a supported legacy v0 catalog unchanged."
        ),
    ] = False,
) -> None:
    """Restore a verified snapshot to an absent catalog on the configured mount."""
    try:
        settings = TransferCatalogSettings()
        scratch = settings.scratch_for(source)
        target = pin_destination(settings.database_path, settings.verify_mount)
        digest = write_restore(
            source,
            settings.database_path,
            sha256.lower(),
            scratch,
            target,
            legacy=legacy,
        )
    except (OSError, sqlite3.Error, ValueError) as error:
        raise _storage_failure("restore", error) from error
    Console().print(f"Restored catalog SHA-256 {digest}", soft_wrap=True)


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
