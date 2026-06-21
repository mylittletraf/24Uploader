from __future__ import annotations

import logging
from pathlib import Path

from uploader.upload.base import AbstractUploader, ProgressCallback, UploadError

log = logging.getLogger(__name__)


class S3Uploader(AbstractUploader):
    """Handles both S3 and MinIO (via custom endpoint_url)."""

    def __init__(
        self,
        bucket: str,
        access_key: str,
        secret_key: str,
        endpoint_url: str = "",
        region: str = "us-east-1",
    ) -> None:
        self._bucket = bucket
        self._access_key = access_key
        self._secret_key = secret_key
        self._endpoint_url = endpoint_url or None
        self._region = region
        self._client = None

    def connect(self) -> None:
        try:
            import boto3
        except ImportError:
            raise UploadError("boto3 not installed")
        self._client = boto3.client(
            "s3",
            aws_access_key_id=self._access_key,
            aws_secret_access_key=self._secret_key,
            endpoint_url=self._endpoint_url,
            region_name=self._region,
        )

    def makedirs(self, remote_dir: str) -> None:
        pass  # S3 is flat

    def upload_file(
        self,
        local_path: Path,
        remote_path: str,
        progress_cb: ProgressCallback | None = None,
    ) -> None:
        if self._client is None:
            raise UploadError("Not connected")

        size = local_path.stat().st_size

        class _CB:
            def __init__(self):
                self.sent = 0

            def __call__(self, bytes_amount: int):
                self.sent += bytes_amount
                if progress_cb:
                    progress_cb(self.sent, size)

        cb = _CB() if progress_cb else None

        try:
            self._client.upload_file(
                str(local_path),
                self._bucket,
                remote_path,
                Callback=cb,
            )
        except Exception as e:
            raise UploadError(f"S3 upload failed: {e}") from e

    def disconnect(self) -> None:
        self._client = None
