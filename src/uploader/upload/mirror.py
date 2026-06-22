from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path

from uploader.upload.base import AbstractUploader, ProgressCallback

log = logging.getLogger(__name__)


def server_slug(name: str) -> str:
    slug = re.sub(r'[<>:"/\\|?*\s]+', '-', name).strip('-')
    return slug or "server"


def _do_copy(local_path: Path, mirror_root: str, server_name: str, rel: str) -> None:
    dest = Path(mirror_root) / server_slug(server_name) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(local_path, dest)


class MirrorUploader(AbstractUploader):
    """Wraps any uploader, copying each uploaded file to a local mirror directory.

    Mirror path: <mirror_root>/<server_slug>/<remote_path stripped of upload_base>
    """

    def __init__(
        self,
        inner: AbstractUploader,
        mirror_root: str,
        server_name: str,
        upload_base: str,
    ) -> None:
        self._inner = inner
        self._mirror_root = mirror_root
        self._server_name = server_name
        self._upload_base = upload_base.rstrip("/")

    def connect(self) -> None:
        self._inner.connect()

    def makedirs(self, remote_dir: str) -> None:
        self._inner.makedirs(remote_dir)

    def upload_file(
        self,
        local_path: Path,
        remote_path: str,
        progress_cb: ProgressCallback | None = None,
    ) -> None:
        self._inner.upload_file(local_path, remote_path, progress_cb)
        rel = remote_path
        if self._upload_base and rel.startswith(self._upload_base):
            rel = rel[len(self._upload_base):].lstrip("/")
        try:
            _do_copy(local_path, self._mirror_root, self._server_name, rel)
        except Exception as exc:
            log.warning("mirror copy failed for %s: %s", rel, exc)

    def disconnect(self) -> None:
        self._inner.disconnect()
