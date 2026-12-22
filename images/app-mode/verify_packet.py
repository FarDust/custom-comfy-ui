# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Verify the App Mode installation during the network-disabled image build."""

import hashlib
import re
import sys
from pathlib import Path


EXPECTED_ACTIVATION_CONFIG = "09743bf95a82f6a3672fff6442ea9afe1107bfee788adde4dc0f62845f84c016"
EXPECTED_LICENSE = "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"
EXPECTED_NODES = {
    "fardust_optional_reference_image": "cf55c0a0b25f69c3f32b559a2e7b29616214e99c7f31ffd24edb929d9dcf741c",
    "fardust_protected_mask": "da6204787c0144334d2f68c8ba41507f6f20799077fdc84cbef386abad1a00e9",
}


def file_digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"App Mode expected a regular file: {path.name}")
    with path.open("rb") as content:
        return hashlib.file_digest(content, "sha256").hexdigest()


def verify_installation(root: Path, expected_manifest: str) -> None:
    if not re.fullmatch("[0-9a-f]{64}", expected_manifest):
        raise ValueError("App Mode expected a SHA-256 frontend manifest digest")
    manifest = root / "SHA256SUMS"
    if file_digest(manifest) != expected_manifest:
        raise ValueError("App Mode frontend manifest digest mismatch")

    files = {}
    for location in root.rglob("*"):
        name = location.relative_to(root).as_posix()
        if location.is_symlink() or not (location.is_file() or location.is_dir()):
            raise ValueError(f"App Mode installation contains an unsupported file type: {name}")
        if location.is_file() and name != "SHA256SUMS":
            files[name] = location
    required = {"COPYING", "provenance.json", "site/index.html"}
    packaged = {"extra_model_paths.yaml", "launch.py"} | {
        f"custom_nodes/{name}/__init__.py" for name in EXPECTED_NODES
    }
    if not (required | packaged) <= files.keys():
        raise ValueError("App Mode installation is missing a required file")
    frontend = files.keys() - packaged
    if not any(name.startswith("site/assets/") for name in frontend):
        raise ValueError("App Mode frontend asset directory is empty")
    if any(name not in required and not name.startswith("site/") for name in frontend):
        raise ValueError("App Mode installation contains an unexpected file")

    canonical = "".join(
        f"{file_digest(files[name])}  ./{name}\n"
        for name in sorted(frontend, key=lambda name: name.encode("utf-8"))
    )
    if canonical.encode("utf-8") != manifest.read_bytes():
        raise ValueError("App Mode frontend files do not match the complete manifest")
    if file_digest(files["COPYING"]) != EXPECTED_LICENSE:
        raise ValueError("App Mode frontend license digest mismatch")
    if file_digest(files["extra_model_paths.yaml"]) != EXPECTED_ACTIVATION_CONFIG:
        raise ValueError("App Mode activation config digest mismatch")
    for name, expected in EXPECTED_NODES.items():
        if file_digest(files[f"custom_nodes/{name}/__init__.py"]) != expected:
            raise ValueError(f"App Mode node digest mismatch: {name}")


if __name__ == "__main__":
    try:
        verify_installation(Path(sys.argv[1]), sys.argv[2])
    except (IndexError, OSError, ValueError) as error:
        raise SystemExit(f"App Mode packaging verification failed: {error}") from error
