"""ProteoWizard Docker converter implementation."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

from . import __version__
from .models import ConversionOutput, ConversionReport

ProgressCallback = Callable[[str, float], None]
CONTAINER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class SimplePWizConverter:
    """Simple wrapper for ProteoWizard Docker container."""

    SUPPORTED_FORMATS = frozenset({
        ".raw",
        ".wiff",
        ".wiff2",
        ".d",
        ".baf",
        ".fid",
        ".yep",
        ".tsf",
        ".tdf",
        ".mbi",
        ".lcd",
        ".ms",
        ".cms1",
        ".ms1",
        ".cms2",
        ".ms2",
        ".t2d",
    })

    DEFAULT_DOCKER_IMAGE = "proteowizard/pwiz-skyline-i-agree-to-the-vendor-licenses:3.0.26121-ed8dc8a"

    def __init__(
        self,
        logger: logging.Logger | None = None,
        docker_image: str | None = None,
        worker_cores: float | None = None,
        worker_memory: str | None = None,
        worker_swap: str | None = None,
        worker_shm_size: str | None = None,
        dry_run: bool = False,
    ):
        """Initialize converter with optional logger and Docker settings."""
        self.logger = logger or logging.getLogger(__name__)
        self.docker_image = docker_image or self.DEFAULT_DOCKER_IMAGE
        self.worker_cores = worker_cores
        self.worker_memory = worker_memory
        self.worker_swap = worker_swap
        self.worker_shm_size = worker_shm_size
        self.dry_run = dry_run

    def find_files(self, paths: list[Path]) -> list[Path]:
        """Find all supported mass spec files from input paths."""
        files: list[Path] = []

        for path in paths:
            if path.is_file():
                if path.suffix.lower() in self.SUPPORTED_FORMATS:
                    files.append(path.resolve())
                    self.logger.debug(f"Found supported file: {path}")
                else:
                    msg = f"Warning: {path} has unsupported format"
                    print(msg, file=sys.stderr)
                    self.logger.warning(msg)
            elif path.is_dir() and path.suffix.lower() in self.SUPPORTED_FORMATS:
                files.append(path.resolve())
                self.logger.debug(f"Found vendor acquisition directory: {path}")
            elif path.is_dir():
                found_files = self._discover_directory(path)
                files.extend(found_files)
                self.logger.info(f"Found {len(found_files)} files in directory: {path}")
            else:
                msg = f"Error: {path} does not exist"
                print(msg, file=sys.stderr)
                self.logger.error(msg)

        return sorted(files)

    def _discover_directory(self, root: Path) -> list[Path]:
        """Discover acquisitions without descending into vendor bundles."""

        acquisitions: list[Path] = []
        for current_root, directory_names, file_names in os.walk(root):
            current = Path(current_root)
            bundle_names = [name for name in directory_names if Path(name).suffix.lower() in self.SUPPORTED_FORMATS]
            for name in bundle_names:
                acquisitions.append((current / name).resolve())
            directory_names[:] = [name for name in directory_names if name not in bundle_names]
            acquisitions.extend(
                (current / name).resolve() for name in file_names if Path(name).suffix.lower() in self.SUPPORTED_FORMATS
            )
        return sorted(acquisitions)

    @staticmethod
    def get_unique_directories(files: list[Path]) -> set[Path]:
        """Get unique parent directories from file list."""
        return {f.parent for f in files}

    def _build_docker_command(
        self, files: list[Path], output_dir: Path, msconvert_args: list[str], config_path: Path | None = None
    ) -> list[str]:
        """Compatibility wrapper for the public command builder."""

        return self.build_docker_command(files, output_dir, msconvert_args, config_path)

    def build_docker_command(
        self,
        files: list[Path],
        output_dir: Path,
        msconvert_args: list[str],
        config_path: Path | None = None,
        input_names: dict[Path, str] | None = None,
        read_only_inputs: bool = True,
        container_name: str | None = None,
    ) -> list[str]:
        """Build a public, reproducible Docker command for one or more acquisitions."""

        if not files:
            raise ValueError("Missing input acquisition")  # noqa: TRY003
        aliases = {path.resolve(): name for path, name in (input_names or {}).items()}
        for alias in aliases.values():
            if Path(alias).name != alias or alias in {"", ".", ".."}:
                raise ValueError("Invalid input alias")  # noqa: TRY003
        cmd = ["docker", "run", "--rm"]
        if container_name:
            if not CONTAINER_NAME_PATTERN.fullmatch(container_name):
                raise ValueError("Invalid container name")  # noqa: TRY003
            cmd.extend(["--name", container_name])

        # Add resource limits
        if self.worker_cores:
            cmd.extend(["--cpus", str(self.worker_cores)])

        if self.worker_memory:
            cmd.extend(["--memory", self.worker_memory])

        if self.worker_swap:
            # Docker expects memory-swap to be total (memory + swap)
            # If user wants to disable swap, they should set it equal to memory
            cmd.extend(["--memory-swap", self.worker_swap])

        if self.worker_shm_size:
            cmd.extend(["--shm-size", self.worker_shm_size])

        resolved_files = [path.resolve() for path in files]
        aliased_files = {path for path in resolved_files if path in aliases and path.is_file()}
        input_dirs = self.get_unique_directories([path for path in resolved_files if path not in aliased_files])
        dir_mappings = {
            input_dir: f"/input{i}" if i > 0 else "/input" for i, input_dir in enumerate(sorted(input_dirs))
        }

        for input_dir, mount_point in dir_mappings.items():
            mount = f"{input_dir}:{mount_point}"
            if read_only_inputs:
                mount = f"{mount}:ro"
            cmd.extend(["-v", mount])

        alias_mappings: dict[Path, str] = {}
        next_index = len(dir_mappings)
        for path in sorted(aliased_files):
            mount_point = f"/input{next_index}" if next_index > 0 else "/input"
            container_path = f"{mount_point}/{aliases[path]}"
            mount = f"{path}:{container_path}"
            if read_only_inputs:
                mount = f"{mount}:ro"
            cmd.extend(["-v", mount])
            alias_mappings[path] = container_path
            next_index += 1

        # Mount config directory if provided
        if config_path:
            config_path = config_path.resolve()
            config_mount = f"{config_path.parent}:/config"
            if read_only_inputs:
                config_mount = f"{config_mount}:ro"
            cmd.extend(["-v", config_mount])

        # Mount output directory
        cmd.extend(["-v", f"{output_dir}:/output"])

        # Add image and command
        cmd.extend([self.docker_image, "wine", "msconvert"])

        # Add input files with Docker paths
        for file_path in resolved_files:
            if file_path in alias_mappings:
                cmd.append(alias_mappings[file_path])
            else:
                docker_dir = dir_mappings[file_path.parent]
                cmd.append(f"{docker_dir}/{file_path.name}")

        # Add output and config
        cmd.extend(["-o", "/output"])

        if config_path:
            cmd.extend(["-c", f"/config/{config_path.name}"])

        cmd.extend(msconvert_args)

        return cmd

    def execute_command(
        self,
        command: list[str],
        output_dir: Path,
        cancel_event: threading.Event | None = None,
        progress: ProgressCallback | None = None,
        validators: Iterable[Callable[[Path], None]] = (),
        container_name: str | None = None,
    ) -> ConversionReport:
        """Execute a command and return process, output, and checksum metadata."""

        output_dir = output_dir.resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        before = {path.resolve() for path in output_dir.rglob("*") if path.is_file()}
        if progress:
            progress("started", 0.0)
        started = time.monotonic()
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        cancelled = False
        stdout = ""
        stderr = ""
        while True:
            try:
                stdout, stderr = process.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                if progress:
                    progress("running", min(0.8, 0.05 + (time.monotonic() - started) / 3600))
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    if container_name:
                        self._stop_container(container_name)
                    if process.poll() is None:
                        process.terminate()
                    try:
                        stdout, stderr = process.communicate(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        stdout, stderr = process.communicate()
                    break
        duration = time.monotonic() - started
        if progress:
            progress("validating", 0.9)
        created = sorted(
            path.resolve() for path in output_dir.rglob("*") if path.is_file() and path.resolve() not in before
        )
        outputs: list[ConversionOutput] = []
        if process.returncode == 0 and not cancelled:
            for path in created:
                for validator in validators:
                    validator(path)
                outputs.append(
                    ConversionOutput(
                        path=path,
                        byte_size=path.stat().st_size,
                        sha256=self._sha256(path),
                    )
                )
        if progress:
            progress("cancelled" if cancelled else "finished", 1.0)
        return ConversionReport(
            return_code=process.returncode if process.returncode is not None else 1,
            command=tuple(command),
            image=self.docker_image,
            tool_version=__version__,
            duration_seconds=round(duration, 6),
            stdout=stdout,
            stderr=stderr,
            outputs=tuple(outputs),
            cancelled=cancelled,
        )

    def convert_one(
        self,
        source: Path,
        output_dir: Path,
        msconvert_args: list[str],
        config_path: Path | None = None,
        source_name: str | None = None,
        cancel_event: threading.Event | None = None,
        progress: ProgressCallback | None = None,
        validators: Iterable[Callable[[Path], None]] = (),
    ) -> ConversionReport:
        """Build and execute one isolated acquisition conversion."""

        aliases = {source.resolve(): source_name} if source_name else None
        container_name = f"msconvert-cli-{uuid.uuid4().hex}"
        command = self.build_docker_command(
            [source],
            output_dir,
            msconvert_args,
            config_path,
            input_names=aliases,
            read_only_inputs=True,
            container_name=container_name,
        )
        return self.execute_command(command, output_dir, cancel_event, progress, validators, container_name)

    def _stop_container(self, container_name: str) -> None:
        """Stop and remove a named conversion container without masking cancellation."""

        self.logger.info(f"Stopping cancelled conversion container: {container_name}")
        for command in (
            ["docker", "stop", "--time", "10", container_name],
            ["docker", "rm", "--force", container_name],
        ):
            try:
                subprocess.run(command, check=False, capture_output=True, text=True, timeout=15)
            except (OSError, subprocess.TimeoutExpired) as error:
                self.logger.warning(f"Could not clean up container {container_name}: {error}")

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _run_single_batch(
        self,
        files: list[Path],
        output_dir: Path,
        msconvert_args: list[str],
        config_path: Path | None = None,
        batch_num: int | None = None,
    ) -> tuple[bool, list[Path], float]:
        """Run msconvert for a single batch of files. Returns (success, files, elapsed_seconds)."""
        if not files:
            return True, [], 0.0

        cmd = self._build_docker_command(files, output_dir, msconvert_args, config_path)

        batch_label = f" (batch {batch_num})" if batch_num is not None else ""
        file_name = files[0].name if len(files) == 1 else f"{len(files)} files"

        self.logger.info(f"{'=' * 60}")
        self.logger.info(f"Starting conversion{batch_label}: {file_name}")
        self.logger.info(f"{'=' * 60}")
        self.logger.debug(f"Command: {' '.join(cmd)}")
        self.logger.debug(f"Files in batch: {[f.name for f in files]}")

        if self.dry_run:
            print(f"[DRY RUN] Would execute: {' '.join(cmd)}")
            self.logger.info(f"[DRY RUN] Would execute: {' '.join(cmd)}")
            return True, files, 0.0

        print(f"Running{batch_label}: {len(files)} file(s)")

        start = time.monotonic()
        try:
            result = subprocess.run(cmd, check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as e:
            elapsed = time.monotonic() - start
            msg = f"Error{batch_label}: msconvert failed with return code {e.returncode}"
            print(msg, file=sys.stderr)
            self.logger.error(msg)

            if e.stdout:
                self.logger.error("msconvert stdout before failure:")
                for line in e.stdout.strip().split("\n"):
                    self.logger.error(f"  {line}")

            if e.stderr:
                self.logger.error("msconvert stderr:")
                for line in e.stderr.strip().split("\n"):
                    self.logger.error(f"  {line}")
                print(f"stderr: {e.stderr}", file=sys.stderr)
            else:
                self.logger.error("No stderr output available")

            self.logger.error(f"✗ Batch {batch_num} failed ({elapsed:.1f}s)")
            self.logger.error(f"{'=' * 60}")
            return False, files, elapsed
        except KeyboardInterrupt:
            elapsed = time.monotonic() - start
            msg = f"\nInterrupted by user{batch_label}"
            print(msg, file=sys.stderr)
            self.logger.warning(msg)
            self.logger.warning(f"{'=' * 60}")
            return False, files, elapsed
        else:
            elapsed = time.monotonic() - start
            if result.stdout:
                self.logger.info("msconvert output:")
                for line in result.stdout.strip().split("\n"):
                    self.logger.info(f"  {line}")

            self.logger.info(f"✓ Batch {batch_num} completed successfully ({elapsed:.1f}s)")
            self.logger.info(f"{'=' * 60}")
            return result.returncode == 0, files, elapsed

    def run_msconvert(
        self,
        files: list[Path],
        output_dir: Path,
        msconvert_args: list[str],
        config_path: Path | None = None,
        workers: int = 1,
    ) -> bool:
        """Run msconvert in Docker with proper volume mounting."""
        if not files:
            msg = "No supported files found"
            print(msg, file=sys.stderr)
            self.logger.error(msg)
            return False

        output_dir = output_dir.resolve()
        if not self.dry_run:
            output_dir.mkdir(parents=True, exist_ok=True)
        self.logger.info(f"Output directory: {output_dir}")

        total = len(files)
        batch_start = time.monotonic()

        # Single worker mode
        if workers == 1:
            cmd = self._build_docker_command(files, output_dir, msconvert_args, config_path)
            self.logger.info(f"Running single worker mode with {total} files")
            self.logger.debug(f"Command: {' '.join(cmd)}")

            if self.dry_run:
                print(f"[DRY RUN] Would execute: {' '.join(cmd)}")
                self.logger.info(f"[DRY RUN] Would execute: {' '.join(cmd)}")
                return True

            print(f"Running: {' '.join(cmd)}")
            start = time.monotonic()
            try:
                result = subprocess.run(cmd, check=True)
            except subprocess.CalledProcessError as e:
                elapsed = time.monotonic() - start
                msg = f"Error: msconvert failed with return code {e.returncode} ({elapsed:.1f}s)"
                print(msg, file=sys.stderr)
                self.logger.error(msg)
                return False
            except KeyboardInterrupt:
                msg = "\nInterrupted by user"
                print(msg, file=sys.stderr)
                self.logger.warning(msg)
                return False
            else:
                elapsed = time.monotonic() - start
                success = result.returncode == 0
                status = "succeeded" if success else "failed"
                summary = f"Conversion {status}: {total} file{'s' if total != 1 else ''} in {elapsed:.1f}s"
                print(summary)
                self.logger.info(summary)
                return success

        # Multiple workers mode
        print(f"Using {workers} parallel workers (1 file per worker)")
        self.logger.info(f"Using {workers} parallel workers (1 file per worker)")
        self.logger.info("Note: Wine-based msconvert processes one file at a time for stability")

        file_batches = [[f] for f in files]
        self.logger.info(f"Processing {total} files with up to {workers} concurrent workers")

        succeeded: list[str] = []
        failed: list[str] = []
        completed = 0

        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_to_batch = {
                executor.submit(self._run_single_batch, batch, output_dir, msconvert_args, config_path, i + 1): i
                for i, batch in enumerate(file_batches)
            }

            try:
                for future in as_completed(future_to_batch):
                    success, batch_files, elapsed = future.result()
                    completed += 1
                    fname = batch_files[0].name

                    if success:
                        elapsed_str = f" — {elapsed:.1f}s" if not self.dry_run else ""
                        msg = f"✓ [{completed}/{total}] {fname}{elapsed_str}"
                        print(msg)
                        self.logger.info(msg)
                        succeeded.append(fname)
                    else:
                        elapsed_str = f" — {elapsed:.1f}s" if not self.dry_run else ""
                        msg = f"✗ [{completed}/{total}] {fname}{elapsed_str} (failed)"
                        print(msg, file=sys.stderr)
                        self.logger.error(msg)
                        failed.append(fname)

            except KeyboardInterrupt:
                msg = "\nInterrupted by user - cancelling remaining tasks"
                print(msg, file=sys.stderr)
                self.logger.warning(msg)
                executor.shutdown(wait=False, cancel_futures=True)
                return False

        total_elapsed = time.monotonic() - batch_start
        all_success = len(failed) == 0

        print(f"{'=' * 60}")
        if all_success:
            summary = f"Summary: {len(succeeded)}/{total} succeeded — {total_elapsed:.1f}s total"
            print(summary)
            self.logger.info(summary)
        else:
            summary = f"Summary: {len(succeeded)}/{total} succeeded, {len(failed)} failed — {total_elapsed:.1f}s total"
            print(summary, file=sys.stderr)
            self.logger.error(summary)
            self.logger.error(f"Failed files: {failed}")
        print(f"{'=' * 60}")

        return all_success
