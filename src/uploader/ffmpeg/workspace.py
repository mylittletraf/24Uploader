from __future__ import annotations

import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

# Files produced by the encode pipeline. A leftover partial/corrupt rendition
# from a crashed (or concurrently-overwritten) session would otherwise be picked
# up by the next run and segmented as-is, so these are wiped before encoding.
# Source video, screenshots (screens/) and poster.webp are intentionally NOT
# matched here — they are inputs / user selections that must survive.
_RENDITION_MP4 = re.compile(r"^\d+\.mp4$")     # 480.mp4, 720.mp4, 1080.mp4
_RENDITION_M3U8 = re.compile(r"^\d+\.m3u8$")    # 480.m3u8, 720.m3u8 ...
_ARTIFACT_GLOBS = ("seg_*.ts", "seg_trailer_*.mp4")
_ARTIFACT_NAMES = {
    "playlist.m3u8", "trailer.mp4", "trailer_list.txt", "encode_results.json",
}


def _is_artifact(entry: Path) -> bool:
    name = entry.name
    return bool(
        name in _ARTIFACT_NAMES
        or _RENDITION_MP4.match(name)
        or _RENDITION_M3U8.match(name)
        or any(entry.match(g) for g in _ARTIFACT_GLOBS)
    )


def clean_encode_artifacts(temp: Path | None) -> int:
    """Delete leftover encode outputs from a previous session in *temp*.

    Removes rendition MP4s, HLS playlists/segments and trailer artifacts so a new
    encode never builds on top of a partial file left behind by a crash. The
    source, screenshots and poster are left intact. Returns the number of files
    removed.
    """
    if not temp or not temp.exists():
        return 0
    removed = 0
    for entry in temp.iterdir():
        if entry.is_file() and _is_artifact(entry):
            try:
                entry.unlink()
                removed += 1
            except OSError as e:
                log.warning("Could not remove stale artifact %s: %s", entry, e)
    if removed:
        log.info("Removed %d stale encode artifact(s) from %s", removed, temp)
    return removed
