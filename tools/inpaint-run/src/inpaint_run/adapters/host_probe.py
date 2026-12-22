"""Windows host probe: Win32_OperatingSystem.FreeVirtualMemory through WMI and volume free space."""

from __future__ import annotations

import shutil
import sys
from datetime import UTC, datetime
from typing import Any

from inpaint_run.domain.admission import HostReading
from inpaint_run.domain.errors import AdmissionSourceError

_KIB = 1024


def _wmi_free_virtual_values() -> list[Any]:
    import win32com.client

    service: Any = win32com.client.GetObject(r"winmgmts:root\cimv2")
    return [
        row.FreeVirtualMemory
        for row in service.ExecQuery("SELECT FreeVirtualMemory FROM Win32_OperatingSystem")
    ]


def _query_free_virtual_kib() -> int:
    if sys.platform != "win32":
        raise AdmissionSourceError(
            f"cannot read Win32_OperatingSystem on {sys.platform}; run on the ComfyUI host "
            "(gabriel-pc), where the commit charge lives"
        )
    try:
        import pythoncom

        pythoncom.CoInitialize()
        try:
            # COM objects live and die inside the helper, before CoUninitialize.
            values = _wmi_free_virtual_values()
        finally:
            pythoncom.CoUninitialize()
    except Exception as exc:
        raise AdmissionSourceError(
            f"WMI query of Win32_OperatingSystem.FreeVirtualMemory failed: {exc}"
        ) from exc
    if len(values) != 1:
        raise AdmissionSourceError(f"Win32_OperatingSystem returned {len(values)} rows, expected 1")
    # WMI publishes uint64 properties as decimal strings; accept an int or a digit string only.
    raw = values[0]
    if isinstance(raw, bool) or not (
        isinstance(raw, int)
        and raw >= 0
        or (isinstance(raw, str) and raw.isascii() and raw.isdigit())
    ):
        raise AdmissionSourceError(f"FreeVirtualMemory is not a non-negative integer: {raw!r}")
    value = int(raw)
    return value


class WindowsHostProbe:
    """Reads the two admission signals on the machine that runs ComfyUI."""

    def read(self, volume: str) -> HostReading:
        free_kib = _query_free_virtual_kib()
        try:
            usage = shutil.disk_usage(f"{volume.rstrip(':\\/')}:\\")
        except OSError as exc:
            raise AdmissionSourceError(f"cannot read free space of {volume}: {exc}") from exc
        return HostReading(
            free_virtual_bytes=free_kib * _KIB,
            volume=volume,
            volume_free_bytes=usage.free,
            observed_at=datetime.now(UTC),
        )
