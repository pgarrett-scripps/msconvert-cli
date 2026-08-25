"""Lightweight validation helpers for converted mass spectrometry files."""

from __future__ import annotations

import gzip
from pathlib import Path
from typing import BinaryIO, cast


class OutputValidationError(ValueError):
    """Raised when a converted output fails a lightweight sanity check."""


def validate_nonempty(path: Path) -> None:
    """Require an output file to exist and contain at least one byte."""

    if not path.is_file():
        raise OutputValidationError(f"Output is not a file: {path}")  # noqa: TRY003
    if path.stat().st_size == 0:
        raise OutputValidationError(f"Output is empty: {path}")  # noqa: TRY003


def validate_mzml(path: Path) -> None:
    """Check that an mzML output has a recognizable XML root element."""

    validate_nonempty(path)
    with _open_binary(path) as stream:
        prefix = stream.read(256 * 1024)
    if b"<mzML" not in prefix and b"<indexedmzML" not in prefix:
        raise OutputValidationError(f"Output does not contain an mzML root element: {path}")  # noqa: TRY003


def validate_mgf(path: Path) -> None:
    """Check that an MGF output contains at least one complete ion block."""

    validate_nonempty(path)
    with _open_binary(path) as stream:
        in_block = False
        for line in stream:
            marker = line.strip().upper()
            if marker == b"BEGIN IONS":
                in_block = True
            elif marker == b"END IONS" and in_block:
                return
    raise OutputValidationError(f"Output does not contain a complete MGF ion block: {path}")  # noqa: TRY003


def validate_output(path: Path) -> None:
    """Apply a lightweight format check for known outputs and a size check otherwise."""

    suffixes = [suffix.lower() for suffix in path.suffixes]
    format_suffix = suffixes[-2] if suffixes and suffixes[-1] == ".gz" and len(suffixes) > 1 else path.suffix.lower()
    if format_suffix == ".mzml":
        validate_mzml(path)
    elif format_suffix == ".mgf":
        validate_mgf(path)
    else:
        validate_nonempty(path)


def _open_binary(path: Path) -> BinaryIO:
    if path.suffix.lower() == ".gz":
        return cast(BinaryIO, gzip.open(path, "rb"))
    return path.open("rb")
