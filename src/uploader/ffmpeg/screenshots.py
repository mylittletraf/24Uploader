from __future__ import annotations

from pathlib import Path

from uploader.ffmpeg.watermark import SAR_NORMALIZE


def build_screenshots_cmd(
    input_path: str,
    output_dir: str,
    count: int,
    duration: float,
    width: int = 1280,
    crop: str = "",
) -> list[tuple[str, list[str]]]:
    """Return list of (label, ffmpeg_cmd) for each screenshot."""
    if count <= 0 or duration <= 0:
        return []

    # crop (coded space) -> SAR normalize -> scale, so anamorphic sources yield
    # correctly-proportioned square-pixel posters (matches the encoded video).
    vf = ",".join(p for p in (crop, SAR_NORMALIZE, f"scale={width}:-2") if p)
    interval = duration / (count + 1)
    cmds: list[tuple[str, list[str]]] = []
    for i in range(1, count + 1):
        t = interval * i
        out = str(Path(output_dir) / f"{i}.webp")
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{t:.3f}",
            "-i", input_path,
            "-frames:v", "1",
            "-vf", vf,
            "-progress", "pipe:1",
            "-nostats",
            out,
        ]
        cmds.append((f"screen_{i}", cmd))
    return cmds
