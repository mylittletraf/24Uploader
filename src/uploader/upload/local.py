from __future__ import annotations

import shutil
from pathlib import Path

from uploader.upload.base import AbstractUploader, ProgressCallback, UploadError


def _resolve_local_path(path: str) -> Path:
    """Convert WSL path (/mnt/d/foo) to Windows path (D:/foo) if needed."""
    import re
    m = re.match(r"^/mnt/([a-zA-Z])(/.*)$", path)
    if m:
        drive, rest = m.group(1).upper(), m.group(2)
        return Path(f"{drive}:{rest}")
    if not path or path.strip() in ("", "."):
        raise UploadError(
            "upload_path не задан для этого хранилища. "
            "Укажите путь на бэкенде (например /mnt/d/content для WSL или D:/content для Windows)."
        )
    p = Path(path)
    if not p.is_absolute():
        raise UploadError(
            f"upload_path «{path}» — относительный путь. "
            "Укажите абсолютный путь в бэкенде или поле «Upload path» в настройках программы "
            "(например /mnt/d/content/image или D:/content/image)."
        )
    return p


class LocalUploader(AbstractUploader):
    """Copy files to a local directory (STAGE-17 dev mode)."""

    def __init__(self, base_path: str) -> None:
        self._base = _resolve_local_path(base_path)

    def connect(self) -> None:
        try:
            self._base.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise UploadError(f"Не удалось создать папку {self._base}: {e}") from e

    def makedirs(self, remote_dir: str) -> None:
        self._base.mkdir(parents=True, exist_ok=True)

    def upload_file(
        self,
        local_path: Path,
        remote_path: str,
        progress_cb: ProgressCallback | None = None,
    ) -> None:
        dest = self._base / remote_path
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            size = local_path.stat().st_size
            shutil.copy2(local_path, dest)
            if progress_cb:
                progress_cb(size, size)
        except OSError as e:
            raise UploadError(f"Ошибка копирования {local_path.name} → {dest}: {e}") from e

    def disconnect(self) -> None:
        pass
