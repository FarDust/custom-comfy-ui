"""Mount the scoped gallery API during ComfyUI custom-node initialization."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class ExtensionSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="COMFY_OUTPUT_GALLERY_")

    enabled: bool = False


def register() -> str | None:
    if not ExtensionSettings().enabled:
        return None
    bundle = Path(__file__).with_name("web")
    for filename in ("scoped-output-gallery.js", "scoped-output-gallery.css"):
        if not (bundle / filename).is_file():
            raise RuntimeError(f"Output gallery frontend bundle missing {filename}")

    from comfy_output_gallery.composition import ServerSettings, create_routes
    from server import PromptServer

    PromptServer.instance.app.add_routes(create_routes(ServerSettings()))
    return "web"


NODE_CLASS_MAPPINGS = {}
WEB_DIRECTORY = register()
