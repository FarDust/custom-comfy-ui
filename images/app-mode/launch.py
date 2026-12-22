# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Start stock ComfyUI with the packaged App Mode only when explicitly enabled."""

import os
import sys
from pathlib import Path


FEATURE_ENV = "COMFYUI_APP_MODE_ENABLED"
MODEL_CONFIG = "--extra-model-paths-config"
FRONTEND_ROOT = "--front-end-root"
FRONTEND_VERSION = "--front-end-version"


def check_conflicts(arguments: list[str], packaged_config: Path) -> None:
    config_values_follow = False
    for argument in arguments:
        if argument == "--":
            raise ValueError(f"{FEATURE_ENV}=true requires options before any argument separator.")
        if argument.startswith("-") and argument != "-":
            option, equals, value = argument.partition("=")
            # Core's argparse accepts unambiguous long-option abbreviations.
            if option.startswith("--") and (
                FRONTEND_ROOT.startswith(option) or FRONTEND_VERSION.startswith(option)
            ):
                raise ValueError(
                    f"{FEATURE_ENV}=true supplies the frontend. Remove the explicit frontend override."
                )
            config_option = option.startswith("--") and MODEL_CONFIG.startswith(option)
            config_values_follow = config_option and not equals
            if not config_option or not equals:
                continue
            argument = value
        elif not config_values_follow:
            continue
        try:
            duplicate = Path(argument).samefile(packaged_config)
        except FileNotFoundError:
            continue
        if duplicate:
            raise ValueError(
                f"{FEATURE_ENV}=true already appends the packaged model-path configuration."
            )


def option_arguments(arguments: list[str], enabled: str, package_root: Path) -> list[str]:
    if enabled == "false":
        return arguments
    if enabled != "true":
        raise ValueError(f"{FEATURE_ENV} must be exactly true or false.")

    frontend = package_root / "site"
    model_config = package_root / "extra_model_paths.yaml"
    if not (frontend / "index.html").is_file() or not model_config.is_file():
        raise ValueError("The enabled App Mode package is missing its frontend or model-path configuration.")
    check_conflicts(arguments, model_config)
    return [*arguments, FRONTEND_ROOT, str(frontend), MODEL_CONFIG, str(model_config)]


def main() -> None:
    try:
        arguments = option_arguments(
            sys.argv[1:], os.environ.get(FEATURE_ENV, "false"), Path(__file__).absolute().parent,
        )
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(f"App Mode startup failed: {error}") from error
    command = [
        sys.executable, "-u", "main.py", "--listen", "--port", "7860", "--enable-manager", *arguments,
    ]
    os.execv(sys.executable, command)


if __name__ == "__main__":
    main()
