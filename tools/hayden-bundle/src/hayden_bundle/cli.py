"""CLI entry point for reproducible addon staging."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from rich.console import Console
import typer

from .bundle import prepare_bundle


class BundleSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HAYDEN_BUNDLE_")
    timeout_seconds: float = Field(default=30, gt=0)


app = typer.Typer(add_completion=False, pretty_exceptions_show_locals=False)


@app.command()
def prepare(destination: Path) -> None:
    """Create a verified bundle in a new directory."""
    prepare_bundle(destination, timeout_seconds=BundleSettings().timeout_seconds)
    Console(stderr=True).print(f"Prepared Hayden bundle at {destination}")
