"""ProteoWizard Docker converter implementation."""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path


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

    DEFAULT_DOCKER_IMAGE = "proteowizard/pwiz-skyline-i-agree-to-the-vendor-licenses:latest"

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
            elif path.is_dir():
                found_files = [
                    file_path.resolve()
                    for file_path in path.rglob("*")
                    if file_path.is_file() and file_path.suffix.lower() in self.SUPPORTED_FORMATS
                ]
                files.extend(found_files)
                self.logger.info(f"Found {len(found_files)} files in directory: {path}")
            else:
                msg = f"Error: {path} does not exist"
                print(msg, file=sys.stderr)
                self.logger.error(msg)

        return sorted(files)

    @staticmethod
    def get_unique_directories(files: list[Path]) -> set[Path]:
        """Get unique parent directories from file list."""
        return {f.parent for f in files}

    def _build_docker_command(
        self, files: list[Path], output_dir: Path, msconvert_args: list[str], config_path: Path | None = None
    ) -> list[str]:
        """Build complete Docker command with volume mounts."""
        cmd = ["docker", "run", "--rm"]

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

        # Mount input directories
        input_dirs = self.get_unique_directories(files)
        dir_mappings = {
            input_dir: f"/input{i}" if i > 0 else "/input" for i, input_dir in enumerate(sorted(input_dirs))
        }

        for input_dir, mount_point in dir_mappings.items():
            cmd.extend(["-v", f"{input_dir}:{mount_point}"])

        # Mount config directory if provided
        if config_path:
            config_path = config_path.resolve()
            cmd.extend(["-v", f"{config_path.parent}:/config"])

        # Mount output directory
        cmd.extend(["-v", f"{output_dir}:/output"])

        # Add image and command
        cmd.extend([self.docker_image, "wine", "msconvert"])

        # Add input files with Docker paths
        for file_path in files:
            docker_dir = dir_mappings[file_path.parent]
            cmd.append(f"{docker_dir}/{file_path.name}")

        # Add output and config
        cmd.extend(["-o", "/output"])

        if config_path:
            cmd.extend(["-c", f"/config/{config_path.name}"])

        cmd.extend(msconvert_args)

        return cmd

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
                print(f"stdout: {e.stdout}", file=sys.stderr)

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
