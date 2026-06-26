from __future__ import annotations

import math

from uploader.constants import HLS_SEGMENT_SECONDS, RENDITION_PRESETS
from uploader.ffmpeg.watermark import WatermarkConfig, build_filter_complex, vf_scale

_NVENC_PRESET = {
    "veryfast": "p1", "faster": "p2", "fast": "p3",
    "medium": "p4", "slow": "p5", "slower": "p6", "veryslow": "p7",
}


def _keyint(fps: float) -> int:
    return max(1, math.ceil(fps * HLS_SEGMENT_SECONDS))


def filter_renditions(requested, short_side: int) -> set[int]:
    """Drop renditions that would upscale the source — encode only downscales.

    *short_side* is the source's shorter dimension (height for horizontal video,
    width for vertical). A rendition key (480/720/1080) is the target short side, so a
    key larger than *short_side* would mean upscaling and is removed. At least one
    rendition is always returned so there is some output even for tiny sources.
    """
    requested = set(requested)
    if not requested or short_side <= 0:
        return requested
    fitting = {h for h in requested if h <= short_side}
    return fitting or {min(requested)}


def build_rendition_cmd(
    input_path: str,
    output_path: str,
    height: int,
    fps: float,
    preset: str = "medium",
    ffmpeg_threads: int = 0,
    watermark: WatermarkConfig | None = None,
    use_crf: bool = False,
    crf_value: int = 23,
    hw_encoder: str = "cpu",
    nvenc_codec: str = "h264",        # "h264" | "hevc"
    nvenc_multipass: bool = True,      # -tune hq -multipass fullres
    use_nvdec: bool = False,           # -hwaccel cuda for decode
    is_vertical: bool = False,         # vertical (9:16) output
    crop: str = "",                    # crop filter string, e.g. 'crop=608:1080:656:0'
) -> list[str]:
    p = RENDITION_PRESETS[height]
    keyint = _keyint(fps)
    use_nvenc = hw_encoder == "nvenc"
    video_codec = ("h264_nvenc" if nvenc_codec == "h264" else "hevc_nvenc") if use_nvenc else "libx264"

    cmd: list[str] = ["ffmpeg", "-y"]

    # Hardware decode — works with CPU-side filters (frames are downloaded to RAM)
    if use_nvdec and use_nvenc:
        cmd += ["-hwaccel", "cuda"]

    cmd += ["-i", input_path]

    wm_filter: str | None = None
    if watermark:
        wm_filter = build_filter_complex(height, watermark, is_vertical, crop)

    if wm_filter:
        cmd += ["-i", watermark.path]
        cmd += ["-filter_complex", wm_filter]
    else:
        cmd += ["-vf", vf_scale(height, is_vertical, crop)]

    cmd += ["-c:v", video_codec]

    if use_nvenc:
        cmd += ["-preset", _NVENC_PRESET.get(preset, "p4")]
        if nvenc_multipass:
            cmd += ["-tune", "hq", "-multipass", "fullres"]
        if use_crf:
            cmd += ["-rc:v", "vbr", "-cq", str(crf_value), "-maxrate", p.maxrate, "-bufsize", p.bufsize]
        else:
            cmd += ["-rc:v", "vbr", "-b:v", p.video_bitrate, "-maxrate", p.maxrate, "-bufsize", p.bufsize]
    else:
        cmd += ["-preset", preset]
        if use_crf:
            cmd += ["-crf", str(crf_value), "-maxrate", p.maxrate, "-bufsize", p.bufsize]
        else:
            cmd += ["-b:v", p.video_bitrate, "-maxrate", p.maxrate, "-bufsize", p.bufsize]

    cmd += [
        "-profile:v", "high",
        "-pix_fmt", "yuv420p",
        "-g", str(keyint),
        "-c:a", "aac",
        "-b:a", p.audio_bitrate,
        "-movflags", "+faststart",
        "-progress", "pipe:1",
        "-nostats",
    ]

    if not use_nvenc:
        cmd += ["-threads", str(ffmpeg_threads)]

    cmd.append(output_path)
    return cmd
