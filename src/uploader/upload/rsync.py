from __future__ import annotations

import subprocess
from pathlib import Path

from uploader.upload.base import AbstractUploader, ProgressCallback, UploadError


class RsyncUploader(AbstractUploader):
    def __init__(
        self,
        host: str,
        username: str,
        remote_base: str,
        port: int = 22,
        key_path: str = "",
    ) -> None:
        self._host = host
        self._username = username
        self._remote_base = remote_base
        self._port = port
        self._key_path = key_path

    def connect(self) -> None:
        pass  # rsync is connectionless per-call

    def makedirs(self, remote_dir: str) -> None:
        pass  # rsync creates dirs automatically

    def upload_file(
        self,
        local_path: Path,
        remote_path: str,
        progress_cb: ProgressCallback | None = None,
    ) -> None:
        ssh_cmd = f"ssh -p {self._port}"
        if self._key_path:
            ssh_cmd += f" -i {self._key_path}"

        dest = f"{self._username}@{self._host}:{self._remote_base}/{remote_path}"
        cmd = [
            "rsync", "-avz", "--progress",
            "-e", ssh_cmd,
            local_path.as_posix(),
            dest,
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", timeout=3600)
        except FileNotFoundError:
            raise UploadError("rsync not found in PATH")
        except subprocess.TimeoutExpired:
            raise UploadError("rsync timed out")
        if result.returncode != 0:
            raise UploadError(f"rsync failed:\n{result.stderr[-500:]}")

        if progress_cb:
            size = local_path.stat().st_size
            progress_cb(size, size)

    def disconnect(self) -> None:
        pass
