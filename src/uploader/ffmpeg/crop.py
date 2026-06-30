from __future__ import annotations

import re
import subprocess
from collections import Counter


def detect_crop(path: str, skip_sec: float = 5.0, frames: int = 50) -> str | None:
    """Run ffmpeg cropdetect to find black-bar crop parameters.

    Samples *frames* frames starting at *skip_sec* (to skip intros/fades).
    Returns a filter string like ``'crop=W:H:X:Y'``, or None if detection
    fails or the result equals the full frame (no bars found).
    """
    cmd = [
        "ffmpeg", "-hide_banner",
        "-ss", str(skip_sec),
        "-i", path,
        "-vf", "cropdetect=limit=24:round=2:reset=0",
        "-frames:v", str(frames),
        "-f", "null", "-",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=60)
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return None

    matches = re.findall(r"crop=(\d+:\d+:\d+:\d+)", result.stderr)
    if not matches:
        return None

    crop_val = Counter(matches).most_common(1)[0][0]
    return f"crop={crop_val}"
