"""Tests for the public conversion library contract."""

from __future__ import annotations

import gzip
import sys
import threading
from pathlib import Path
from unittest.mock import call, patch

import pytest

from msconvert_cli import OutputValidationError, SimplePWizConverter, validate_output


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
        container_name="conversion-1",
    )

    assert converter.docker_image.endswith(":3.0.26121-ed8dc8a")
    assert f"{source.resolve()}:/input/sample.raw:ro" in command
    assert "/input/sample.raw" in command
    assert f"{output}:/output" in command
    assert command[3:5] == ["--name", "conversion-1"]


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

    report = converter.execute_command(command, output, validators=[validate_output])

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


def test_execute_command_cleans_up_named_container_on_cancellation(tmp_path: Path) -> None:
    cancel = threading.Event()
    cancel.set()
    converter = SimplePWizConverter()

    with patch("msconvert_cli.converter.subprocess.run") as docker_run:
        report = converter.execute_command(
            [sys.executable, "-c", "__import__('time').sleep(10)"],
            tmp_path / "output",
            cancel_event=cancel,
            container_name="conversion-1",
        )

    assert report.cancelled
    assert docker_run.call_args_list == [
        call(
            ["docker", "stop", "--time", "10", "conversion-1"],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        ),
        call(
            ["docker", "rm", "--force", "conversion-1"],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        ),
    ]


def test_builtin_output_validator_checks_known_formats_and_gzip(tmp_path: Path) -> None:
    mzml = tmp_path / "sample.mzML"
    mzml.write_text("<?xml version='1.0'?><mzML></mzML>")
    validate_output(mzml)

    mgf = tmp_path / "sample.mgf.gz"
    with gzip.open(mgf, "wb") as stream:
        stream.write(b"BEGIN IONS\nTITLE=scan 1\nEND IONS\n")
    validate_output(mgf)

    invalid = tmp_path / "invalid.mzML"
    invalid.write_text("<not-mzml/>")
    with pytest.raises(OutputValidationError, match="mzML root"):
        validate_output(invalid)
