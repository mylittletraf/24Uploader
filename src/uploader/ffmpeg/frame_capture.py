from __future__ import annotations

import subprocess
from pathlib import Path


class FrameCaptureError(Exception):
    pass


def capture_frame(
    input_path: str,
    time_sec: float,
    output_path: str,
    width: int | None = 1280,
    crop: str = "",
) -> None:
    """Extract a single frame at time_sec. Pass width=None to keep source resolution."""
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{time_sec:.3f}",
        "-i", input_path,
        "-frames:v", "1",
    ]
    if width is not None:
        vf = f"{crop},scale={width}:-2" if crop else f"scale={width}:-2"
        cmd += ["-vf", vf]
    elif crop:
        cmd += ["-vf", crop]
    cmd.append(output_path)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=30)
    except FileNotFoundError:
        raise FrameCaptureError("ffmpeg not found in PATH")
    except subprocess.TimeoutExpired:
        raise FrameCaptureError("ffmpeg timed out capturing frame")
    if result.returncode != 0:
        raise FrameCaptureError(f"ffmpeg error:\n{result.stderr[-500:]}")
