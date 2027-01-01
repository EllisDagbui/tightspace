"""Exclusive archive file locking so other programs cannot modify the ZIP."""

from __future__ import annotations

import os
from pathlib import Path
from typing import BinaryIO

from .exceptions import ArchiveLockError


class LockedArchiveHandle:
    """Context manager holding an exclusively locked read/write handle to a ZIP.

    - On Windows: opens via CreateFileW with dwShareMode=0 so no other process
      can read, write, rename, or delete the archive while TightSpace holds it.
    - On POSIX (Linux/macOS): opens with r+b and acquires an exclusive
      non-blocking flock.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._file: BinaryIO | None = None
        self._posix_fd: int | None = None

    @property
    def stream(self) -> BinaryIO:
        if self._file is None:
            raise ArchiveLockError("Archive handle is not open.")
        return self._file

    def __enter__(self) -> BinaryIO:
        if os.name == "nt":
            self._file = self._open_windows_exclusive(self.path)
        else:
            self._file = self._open_posix_exclusive(self.path)
        return self._file

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        if self._file is not None:
            try:
                if os.name != "nt" and self._posix_fd is not None:
                    import fcntl

                    try:
                        fcntl.flock(self._posix_fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
            finally:
                try:
                    self._file.close()
                finally:
                    self._file = None
                    self._posix_fd = None

    def _open_windows_exclusive(self, path: Path) -> BinaryIO:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        GENERIC_READ = 0x80000000
        GENERIC_WRITE = 0x40000000
        OPEN_EXISTING = 3
        FILE_ATTRIBUTE_NORMAL = 0x80
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        CreateFileW = kernel32.CreateFileW
        CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        CreateFileW.restype = wintypes.HANDLE

        handle = CreateFileW(
            str(path),
            GENERIC_READ | GENERIC_WRITE,
            0,  # dwShareMode = 0: exclusive lock, blocks other programs
            None,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL,
            None,
        )
        if handle == INVALID_HANDLE_VALUE or handle is None:
            err = ctypes.get_last_error()
            raise ArchiveLockError(
                f"Cannot exclusively lock archive {path.name!r} "
                f"(Win32 error {err}). Close any program using the file."
            )

        try:
            fd = msvcrt.open_osfhandle(int(handle), os.O_RDWR | os.O_BINARY)
        except OSError as exc:
            kernel32.CloseHandle(handle)
            raise ArchiveLockError(
                f"Failed to wrap locked Windows handle for {path.name!r}: {exc}"
            ) from exc

        try:
            return os.fdopen(fd, "r+b", buffering=0)
        except OSError as exc:
            os.close(fd)
            raise ArchiveLockError(
                f"Failed to open locked stream for {path.name!r}: {exc}"
            ) from exc

    def _open_posix_exclusive(self, path: Path) -> BinaryIO:
        import fcntl

        try:
            fh = open(path, "r+b", buffering=0)
        except OSError as exc:
            raise ArchiveLockError(
                f"Cannot open archive {path.name!r} for exclusive access: {exc}"
            ) from exc

        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            fh.close()
            raise ArchiveLockError(
                f"Archive {path.name!r} is locked by another process."
            ) from exc

        self._posix_fd = fh.fileno()
        return fh
