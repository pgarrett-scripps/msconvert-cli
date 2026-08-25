"""Tests for the public conversion library contract."""

from __future__ import annotations

import sys
import threading
from pathlib import Path

from msconvert_cli import SimplePWizConverter


def test_vendor_directory_is_discovered_as_one_acquisition(tmp_path: Path) -> None:
    bundle = tmp_path / "sample.d"
    bundle.mkdir()
    (bundle / "analysis.tdf").write_bytes(b"tdf")
    (bundle / "analysis.tdf_bin").write_bytes(b"binary")

    converter = SimplePWizConverter()

    assert converter.find_files([tmp_path]) == [bundle.resolve()]


def test_public_command_builder_uses_pinned_image_and_read_only_inputs(tmp_path: Path) -> None:
    source = tmp_path / "content-addressed"
    source.write_bytes(b"raw")
    output = tmp_path / "output"
    converter = SimplePWizConverter()

    command = converter.build_docker_command(
        [source],
        output,
        ["--mzML"],
        input_names={source: "sample.raw"},
    )

    assert converter.docker_image.endswith(":3.0.26121-ed8dc8a")
    assert f"{source.resolve()}:/input/sample.raw:ro" in command
    assert "/input/sample.raw" in command
    assert f"{output}:/output" in command


def test_execute_command_returns_outputs_checksums_and_metadata(tmp_path: Path) -> None:
    output = tmp_path / "output"
    output.mkdir()
    created = output / "sample.mzML"
    command = [
        sys.executable,
        "-c",
        f"__import__('pathlib').Path({str(created)!r}).write_bytes(b'<mzML/>')",
    ]
    converter = SimplePWizConverter()

    report = converter.execute_command(command, output)

    assert report.succeeded
    assert report.image == converter.docker_image
    assert report.tool_version
    assert report.outputs[0].path == created
    assert report.outputs[0].byte_size == 7
    assert len(report.outputs[0].sha256) == 64


def test_execute_command_honors_cancellation(tmp_path: Path) -> None:
    output = tmp_path / "output"
    cancel = threading.Event()
    cancel.set()
    converter = SimplePWizConverter()

    report = converter.execute_command(
        [sys.executable, "-c", "__import__('time').sleep(10)"],
        output,
        cancel_event=cancel,
    )

    assert report.cancelled
    assert not report.succeeded
