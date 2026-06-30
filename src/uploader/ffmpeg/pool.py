from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from threading import Event

log = logging.getLogger(__name__)

ProgressCallback = Callable[[str, float], None]  # (label, 0.0-1.0)


class EncodeError(Exception):
    def __init__(self, label: str, message: str) -> None:
        super().__init__(message)
        self.label = label


@dataclass
class EncodeJob:
    label: str
    cmd: list[str]
    duration_sec: float          # source duration for progress calculation


class EncodePool:
    def __init__(self, max_workers: int = 3) -> None:
        self._max_workers = max(1, min(max_workers, 10))
        self._cancel_event = Event()
        self._processes: list[subprocess.Popen] = []

    def cancel_all(self) -> None:
        self._cancel_event.set()
        for proc in list(self._processes):
            try:
                proc.terminate()
            except Exception:
                pass

    def run_jobs(
        self,
        jobs: list[EncodeJob],
        progress_cb: ProgressCallback | None = None,
    ) -> None:
        """Run all jobs with up to max_workers in parallel. Raises EncodeError on first failure."""
        self._cancel_event.clear()

        with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
            futures: dict[Future, EncodeJob] = {
                pool.submit(self._run_one, job, progress_cb): job
                for job in jobs
            }
            for fut in as_completed(futures):
                job = futures[fut]
                exc = fut.exception()
                if exc:
                    # Cancel remaining
                    self.cancel_all()
                    raise exc if isinstance(exc, EncodeError) else EncodeError(job.label, str(exc))

    def _run_one(self, job: EncodeJob, progress_cb: ProgressCallback | None) -> None:
        if self._cancel_event.is_set():
            return

        log.debug("Starting encode: %s", job.label)
        try:
            proc = subprocess.Popen(
                job.cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except FileNotFoundError:
            raise EncodeError(job.label, "ffmpeg not found in PATH")

        self._processes.append(proc)
        stderr_lines: list[str] = []

        try:
            self._read_progress(proc, job, progress_cb, stderr_lines)
        finally:
            self._processes.remove(proc)

        proc.wait()
        if proc.returncode != 0 and not self._cancel_event.is_set():
            tail = "".join(stderr_lines[-20:])
            raise EncodeError(job.label, f"ffmpeg exited {proc.returncode}:\n{tail}")

        if progress_cb and not self._cancel_event.is_set():
            progress_cb(job.label, 1.0)

        log.debug("Finished encode: %s", job.label)

    def _read_progress(
        self,
        proc: subprocess.Popen,
        job: EncodeJob,
        progress_cb: ProgressCallback | None,
        stderr_lines: list[str],
    ) -> None:
        duration_us = job.duration_sec * 1_000_000.0

        # Start a thread to drain stderr so the process doesn't block
        import threading

        def drain_stderr():
            for line in proc.stderr:
                stderr_lines.append(line)

        t = threading.Thread(target=drain_stderr, daemon=True)
        t.start()

        for line in proc.stdout:
            if self._cancel_event.is_set():
                proc.terminate()
                break
            line = line.strip()
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            if key == "out_time_us" and progress_cb and duration_us > 0:
                try:
                    elapsed_us = float(value)
                    fraction = min(elapsed_us / duration_us, 0.99)
                    progress_cb(job.label, fraction)
                except ValueError:
                    pass

        t.join(timeout=5)
