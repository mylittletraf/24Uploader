from __future__ import annotations

from pathlib import Path

from uploader.api.models import VideoStorageInfo
from uploader.upload.base import AbstractUploader
from uploader.upload.local import LocalUploader
from uploader.upload.mirror import MirrorUploader
from uploader.upload.rsync import RsyncUploader
from uploader.upload.s3 import S3Uploader
from uploader.upload.sftp import SftpUploader


class UnsupportedBackendError(Exception):
    pass


def get_uploader(
    server_info: VideoStorageInfo,
    creds: dict,
    mirror_root: str = "",
) -> AbstractUploader:
    backend = server_info.backend.lower()

    if backend == "local":
        uploader: AbstractUploader = LocalUploader(base_path=server_info.upload_path)

    elif backend == "sftp":
        uploader = SftpUploader(
            host=server_info.upload_host,
            port=server_info.upload_port,
            username=creds.get("username", ""),
            password=creds.get("password", ""),
            key_path=creds.get("key_path", ""),
        )

    elif backend == "rsync":
        uploader = RsyncUploader(
            host=server_info.upload_host,
            username=creds.get("username", ""),
            remote_base=server_info.upload_path,
            port=server_info.upload_port,
            key_path=creds.get("key_path", ""),
        )

    elif backend in ("s3", "minio"):
        uploader = S3Uploader(
            bucket=creds.get("bucket", ""),
            access_key=creds.get("access_key", ""),
            secret_key=creds.get("secret_key", ""),
            endpoint_url=creds.get("endpoint_url", ""),
            region=creds.get("region", "us-east-1"),
        )

    elif backend == "vds_nginx":
        uploader = SftpUploader(
            host=server_info.upload_host,
            port=server_info.upload_port,
            username=creds.get("username", ""),
            password=creds.get("password", ""),
            key_path=creds.get("key_path", ""),
        )

    else:
        raise UnsupportedBackendError(f"Unknown backend: {backend!r}")

    if mirror_root:
        # VideoStorageInfo (video/image upload responses) has no `name`, so fall
        # back to a stable folder derived from backend+id — otherwise videos were
        # never mirrored while named entity-image servers were.
        server_name = getattr(server_info, "name", "") or f"{backend}-{getattr(server_info, 'id', '')}"
        uploader = MirrorUploader(
            uploader,
            mirror_root=mirror_root,
            server_name=server_name,
            upload_base=server_info.upload_path,
        )

    return uploader


def upload_single_file(
    local_path: Path,
    rel_path: str,
    server_info,  # VideoStorageInfo | StorageServer (duck-typed)
    creds: dict,
    mirror_root: str = "",
) -> None:
    """Upload one file to storage. Uses rel_path for local backend, full path for remote."""
    uploader = get_uploader(server_info, creds, mirror_root=mirror_root)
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
