"""Structured library results for ProteoWizard conversions."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class ConversionOutput:
    """One file created by a conversion command."""

    path: Path
    byte_size: int
    sha256: str


@dataclass(frozen=True)
class ConversionReport:
    """Complete process and output metadata for one conversion command."""

    return_code: int
    command: tuple[str, ...]
    image: str
    tool_version: str
    duration_seconds: float
    stdout: str = ""
    stderr: str = ""
    outputs: tuple[ConversionOutput, ...] = field(default_factory=tuple)
    cancelled: bool = False

    @property
    def succeeded(self) -> bool:
        """Return whether the process completed successfully."""

        return self.return_code == 0 and not self.cancelled
