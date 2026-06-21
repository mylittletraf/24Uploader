from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ProgressCallback = Callable[[int, int], None]  # (bytes_sent, total_bytes)


@dataclass
class UploadFile:
    local_path: Path
    remote_relative_path: str
    size_bytes: int = 0

    def __post_init__(self) -> None:
        if self.size_bytes == 0 and self.local_path.exists():
            self.size_bytes = self.local_path.stat().st_size


class UploadError(Exception):
    pass


class AbstractUploader(ABC):
    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def makedirs(self, remote_dir: str) -> None: ...

    @abstractmethod
    def upload_file(
        self,
        local_path: Path,
        remote_path: str,
        progress_cb: ProgressCallback | None = None,
    ) -> None: ...

    @abstractmethod
    def disconnect(self) -> None: ...

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *_):
        self.disconnect()
