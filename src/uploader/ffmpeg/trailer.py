from __future__ import annotations

import math

from uploader.config import TrailerConfig
from uploader.ffmpeg.watermark import WatermarkConfig, build_filter_complex, vf_scale

TARGET_HEIGHT = 720
TARGET_VIDEO_BR = "1800k"
TARGET_MAX_BR = "2700k"
TARGET_BUF_SIZE = "3600k"
TARGET_AUDIO_BR = "128k"


def compute_segment_starts(duration: float, cfg: TrailerConfig) -> list[float]:
    """Return start timestamps (seconds) for each trailer segment."""
    seg = cfg.segment_seconds
    starts: list[float] = []

    if cfg.mode == "percent":
        for pct in cfg.percents:
            t = duration * pct / 100.0
            t = min(t, max(0.0, duration - seg))
            starts.append(t)
    else:  # even
        n = cfg.trailer_count
        off_s = duration * cfg.offset_start_pct / 100.0
        off_e = duration * cfg.offset_end_pct / 100.0
        span = duration - off_s - off_e
        if n <= 1:
            starts.append(off_s + span / 2.0)
        else:
            step = span / (n - 1)
            for i in range(n):
                t = off_s + step * i
                t = min(t, max(0.0, duration - seg))
                starts.append(t)

    return starts


def trailer_duration(cfg: TrailerConfig) -> float:
    n = len(cfg.percents) if cfg.mode == "percent" else cfg.trailer_count
    return n * cfg.segment_seconds


def build_segment_cmd(
    input_path: str,
    output_path: str,
    start: float,
    duration: float,
    ffmpeg_threads: int = 0,
    watermark: WatermarkConfig | None = None,
    hw_encoder: str = "cpu",
    nvenc_codec: str = "h264",
    nvenc_multipass: bool = True,
    use_nvdec: bool = False,
    is_vertical: bool = False,
    crop: str = "",
) -> list[str]:
    use_nvenc = hw_encoder == "nvenc"
    video_codec = ("h264_nvenc" if nvenc_codec == "h264" else "hevc_nvenc") if use_nvenc else "libx264"

    cmd = ["ffmpeg", "-y"]

    if use_nvdec and use_nvenc:
        cmd += ["-hwaccel", "cuda"]

    cmd += [
        "-ss", f"{start:.3f}",
        "-i", input_path,
    ]

    wm_filter = build_filter_complex(TARGET_HEIGHT, watermark, is_vertical, crop) if watermark else None
    if wm_filter:
        cmd += ["-i", watermark.path, "-filter_complex", wm_filter]
    else:
        cmd += ["-vf", vf_scale(TARGET_HEIGHT, is_vertical, crop)]

    # -t must come AFTER all -i inputs so ffmpeg treats it as an output option
    cmd += ["-t", f"{duration:.3f}", "-c:v", video_codec]

    if use_nvenc:
        cmd += ["-preset", "p3", "-rc:v", "vbr"]
        if nvenc_multipass:
            cmd += ["-tune", "hq", "-multipass", "fullres"]
        cmd += ["-b:v", TARGET_VIDEO_BR, "-maxrate", TARGET_MAX_BR, "-bufsize", TARGET_BUF_SIZE]
    else:
        cmd += ["-preset", "veryfast",
                "-b:v", TARGET_VIDEO_BR, "-maxrate", TARGET_MAX_BR, "-bufsize", TARGET_BUF_SIZE]

    cmd += [
        "-profile:v", "high",
        "-pix_fmt", "yuv420p",
        "-an",                  # no audio in trailer
        "-movflags", "+faststart",
        "-progress", "pipe:1",
        "-nostats",
    ]

    if not use_nvenc:
        cmd += ["-threads", str(ffmpeg_threads)]

    cmd.append(output_path)
    return cmd


def build_concat_list(segment_paths: list[str]) -> str:
    """Return the text content of concat list.txt."""
    return "\n".join(f"file '{p}'" for p in segment_paths)


def build_concat_cmd(list_txt_path: str, output_path: str) -> list[str]:
    return [
        "ffmpeg", "-y",
        "-f", "concat",
        "-safe", "0",
        "-i", list_txt_path,
        "-c", "copy",
        # Move the moov atom to the front so the concatenated trailer starts
        # playing/streaming immediately (segments are faststart, copy is not).
        "-movflags", "+faststart",
        output_path,
    ]
