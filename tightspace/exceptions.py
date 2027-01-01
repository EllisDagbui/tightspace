"""Typed exception hierarchy for TightSpace."""

from __future__ import annotations


class TightSpaceError(Exception):
    """Base error for all TightSpace failures."""


class SafetyError(TightSpaceError):
    """Raised when an archive or path violates safety rules."""


class PathValidationError(SafetyError):
    """Raised on Zip Slip, invalid Windows names, ADS, symlinks, or conflicts."""


class ArchiveFormatError(SafetyError):
    """Raised on encrypted, split, overlapping, or unsupported ZIP layouts."""


class VolumeError(SafetyError):
    """Raised when space-saver mode targets different actual volumes."""


class ArchiveLockError(TightSpaceError):
    """Raised when the archive cannot be exclusively locked."""


class SpaceError(TightSpaceError):
    """Raised when free space is insufficient (including safety margin)."""


class IntegrityError(TightSpaceError):
    """Raised when CRC32, size, or header verification fails."""


class JournalError(TightSpaceError):
    """Raised when a journal is corrupt, mismatched, or unreadable."""


class ExtractionStoppedError(TightSpaceError):
    """Raised when the user requests an emergency stop between files."""
