from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath

import paramiko

from uploader.upload.base import AbstractUploader, ProgressCallback, UploadError

log = logging.getLogger(__name__)

_CHUNK = 32 * 1024


class SftpUploader(AbstractUploader):
    def __init__(
        self,
        host: str,
        port: int = 22,
        username: str = "",
        password: str = "",
        key_path: str = "",
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._key_path = key_path
        self._ssh: paramiko.SSHClient | None = None
        self._sftp: paramiko.SFTPClient | None = None

    def connect(self) -> None:
        self._ssh = paramiko.SSHClient()
        self._ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        kwargs: dict = {"hostname": self._host, "port": self._port, "username": self._username}
        if self._key_path:
            kwargs["key_filename"] = self._key_path
        else:
            kwargs["password"] = self._password
        try:
            self._ssh.connect(**kwargs)
            self._sftp = self._ssh.open_sftp()
        except paramiko.AuthenticationException as e:
            raise UploadError(f"SFTP auth failed: {e}") from e
        except Exception as e:
            raise UploadError(f"SFTP connect failed: {e}") from e

    def makedirs(self, remote_dir: str) -> None:
        assert self._sftp
        parts = PurePosixPath(remote_dir).parts
        current = ""
        for part in parts:
            current = f"{current}/{part}" if current else part
            try:
                self._sftp.stat(current)
            except FileNotFoundError:
                self._sftp.mkdir(current)

    def upload_file(
        self,
        local_path: Path,
        remote_path: str,
        progress_cb: ProgressCallback | None = None,
    ) -> None:
        assert self._sftp
        size = local_path.stat().st_size

        def _cb(sent: int, total: int) -> None:
            if progress_cb:
                progress_cb(sent, total)

        try:
            self._sftp.put(str(local_path), remote_path, callback=_cb if progress_cb else None)
        except Exception as e:
            raise UploadError(f"SFTP upload failed: {e}") from e

    def disconnect(self) -> None:
        if self._sftp:
            self._sftp.close()
        if self._ssh:
            self._ssh.close()
