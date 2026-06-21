import hashlib
from pathlib import Path


def sha1_file(path: str | Path) -> str:
    """Stream-hash a file in 8 MB chunks; returns hex SHA-1 suitable as external_id."""
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()
