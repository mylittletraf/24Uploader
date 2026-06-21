from __future__ import annotations

from pathlib import Path

from uploader.api.models import VideoStorageInfo
from uploader.upload.base import AbstractUploader
from uploader.upload.local import LocalUploader
from uploader.upload.rsync import RsyncUploader
from uploader.upload.s3 import S3Uploader
from uploader.upload.sftp import SftpUploader


class UnsupportedBackendError(Exception):
    pass


def get_uploader(
    server_info: VideoStorageInfo,
    creds: dict,
) -> AbstractUploader:
    backend = server_info.backend.lower()

    if backend == "local":
        return LocalUploader(base_path=server_info.upload_path)

    if backend == "sftp":
        return SftpUploader(
            host=server_info.upload_host,
            port=server_info.upload_port,
            username=creds.get("username", ""),
            password=creds.get("password", ""),
            key_path=creds.get("key_path", ""),
        )

    if backend == "rsync":
        return RsyncUploader(
            host=server_info.upload_host,
            username=creds.get("username", ""),
            remote_base=server_info.upload_path,
            port=server_info.upload_port,
            key_path=creds.get("key_path", ""),
        )

    if backend in ("s3", "minio"):
        return S3Uploader(
            bucket=creds.get("bucket", ""),
            access_key=creds.get("access_key", ""),
            secret_key=creds.get("secret_key", ""),
            endpoint_url=creds.get("endpoint_url", ""),
            region=creds.get("region", "us-east-1"),
        )

    if backend == "vds_nginx":
        # nginx static: upload via sftp to its path
        return SftpUploader(
            host=server_info.upload_host,
            port=server_info.upload_port,
            username=creds.get("username", ""),
            password=creds.get("password", ""),
            key_path=creds.get("key_path", ""),
        )

    raise UnsupportedBackendError(f"Unknown backend: {backend!r}")


def upload_single_file(
    local_path: Path,
    rel_path: str,
    server_info,  # VideoStorageInfo | StorageServer (duck-typed)
    creds: dict,
) -> None:
    """Upload one file to storage. Uses rel_path for local backend, full path for remote."""
    uploader = get_uploader(server_info, creds)
    uploader.connect()
    try:
        is_local = server_info.backend.lower() == "local"
        if is_local:
            remote = rel_path
        else:
            remote = f"{server_info.upload_path.rstrip('/')}/{rel_path}"
        uploader.upload_file(local_path, remote)
    finally:
        uploader.disconnect()
