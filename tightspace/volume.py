"""Actual volume identity (handles mount points and junctions) and free space."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from .exceptions import VolumeError


def _nearest_existing_path(path: Path) -> Path:
    """Walk upward until an existing directory/file is found."""
    current = path.expanduser()
    try:
        current = current.resolve(strict=False)
    except OSError:
        current = Path(os.path.abspath(str(current)))
    while not current.exists():
        parent = current.parent
        if parent == current:
            break
        current = parent
    return current


def _windows_volume_guid(path: Path) -> str:
    """Resolve the canonical Windows volume GUID path for any path or junction.

    Uses GetVolumePathNameW -> GetVolumeNameForVolumeMountPointW so mounted
    volumes and NTFS junctions pointing to another disk are NOT fooled by a
    shared drive letter prefix like C:\\.
    """
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    GetVolumePathNameW = kernel32.GetVolumePathNameW
    GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    GetVolumePathNameW.restype = wintypes.BOOL

    GetVolumeNameForVolumeMountPointW = kernel32.GetVolumeNameForVolumeMountPointW
    GetVolumeNameForVolumeMountPointW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    GetVolumeNameForVolumeMountPointW.restype = wintypes.BOOL

    target = _nearest_existing_path(path)
    # Resolve symlinks/junctions to their true target path before querying.
    target_str = os.path.realpath(str(target))
    buf_len = 1024

    mount_buf = ctypes.create_unicode_buffer(buf_len)
    if not GetVolumePathNameW(target_str, mount_buf, buf_len):
        err = ctypes.get_last_error()
        raise VolumeError(
            f"GetVolumePathNameW failed for {target_str!r} (Win32 error {err})."
        )

    mount_point = mount_buf.value
    if not mount_point.endswith("\\"):
        mount_point += "\\"

    guid_buf = ctypes.create_unicode_buffer(buf_len)
    if not GetVolumeNameForVolumeMountPointW(mount_point, guid_buf, buf_len):
        err = ctypes.get_last_error()
        raise VolumeError(
            f"GetVolumeNameForVolumeMountPointW failed for {mount_point!r} "
            f"(Win32 error {err})."
        )

    return guid_buf.value.rstrip("\\").lower()


def get_volume_id(path: Path) -> str:
    """Return a canonical identifier for the actual storage volume backing path."""
    if os.name == "nt":
        return _windows_volume_guid(path)

    target = _nearest_existing_path(path)
    try:
        st = os.stat(target)
    except OSError as exc:
        raise VolumeError(f"Cannot inspect volume for {path}: {exc}") from exc
    return f"posix-dev:{st.st_dev}"


def are_same_volume(
    path_a: Path,
    path_b: Path,
    volume_resolver=get_volume_id,
) -> tuple[bool, str, str]:
    """Compare the actual underlying volumes of path_a and path_b."""
    vol_a = volume_resolver(path_a)
    vol_b = volume_resolver(path_b)
    return (vol_a == vol_b, vol_a, vol_b)


def get_free_space(path: Path) -> int:
    """Return real free bytes available on the volume backing path."""
    target = _nearest_existing_path(path)
    usage = shutil.disk_usage(target)
    return int(usage.free)
