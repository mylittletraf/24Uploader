from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass


class ProbeError(Exception):
    pass


@dataclass
class ProbeResult:
    duration: float
    width: int
    height: int
    fps: float
    video_codec: str
    video_bitrate: int        # bps
    audio_codec: str | None
    audio_channels: int | None
    audio_bitrate: int | None
    container: str
    file_size: int            # bytes
    effective_width: int = 0
    effective_height: int = 0
    is_vertical: bool = False


def run_ffprobe(path: str) -> ProbeResult:
    cmd = [
        "ffprobe", "-v", "quiet",
        "-print_format", "json",
        "-show_format", "-show_streams",
        path,
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", check=True)
    except FileNotFoundError:
        raise ProbeError("ffprobe not found in PATH")
    except subprocess.CalledProcessError as e:
        raise ProbeError(f"ffprobe failed: {e.stderr[-500:]}")

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as e:
        raise ProbeError(f"ffprobe JSON parse error: {e}")

    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format", {})

    if video is None:
        raise ProbeError("No video stream found")

    duration = float(fmt.get("duration") or video.get("duration", 0))
    if duration <= 0:
        raise ProbeError("Could not determine video duration")

    # fps: avg_frame_rate is a fraction string like "25/1"
    fps_raw = video.get("avg_frame_rate", "25/1")
    try:
        num, den = fps_raw.split("/")
        fps = float(num) / float(den) if float(den) != 0 else 25.0
    except Exception:
        fps = 25.0

    video_bitrate = int(video.get("bit_rate") or fmt.get("bit_rate") or 0)

    audio_codec = audio.get("codec_name") if audio else None
    audio_channels = int(audio.get("channels", 0)) if audio else None
    audio_bitrate = int(audio.get("bit_rate", 0)) if audio else None

    w = int(video.get("width", 0))
    h = int(video.get("height", 0))

    # Correct for non-square pixels (anamorphic video). Some files store a
    # vertical clip inside a landscape coded frame (e.g. 1920x1080) with a
    # sample aspect ratio that squeezes it back to portrait on display. Use the
    # display dimensions (coded size * SAR) so orientation matches what plays.
    sar = video.get("sample_aspect_ratio") or "1:1"
    try:
        sar_num, sar_den = (int(x) for x in sar.split(":"))
    except (ValueError, TypeError):
        sar_num, sar_den = 1, 1
    if sar_num > 0 and sar_den > 0 and sar_num != sar_den:
        disp_w = round(w * sar_num / sar_den)
        disp_h = h
    else:
        disp_w, disp_h = w, h

    # Detect rotation from container tag and Display Matrix side_data
    rotate = 0
    tags = video.get("tags") or {}
    try:
        rotate = int(tags.get("rotate", 0))
    except (ValueError, TypeError):
        pass
    if rotate == 0:
        for sd in video.get("side_data_list") or []:
            if "rotation" in sd:
                try:
                    rotate = int(float(sd["rotation"]))
                except (ValueError, TypeError):
                    pass
                break

    if abs(rotate % 360) in (90, 270):
        effective_w, effective_h = disp_h, disp_w
    else:
        effective_w, effective_h = disp_w, disp_h

    is_vertical = effective_h > effective_w

    return ProbeResult(
        duration=duration,
        width=w,
        height=h,
        fps=fps,
        video_codec=video.get("codec_name", ""),
        video_bitrate=video_bitrate,
        audio_codec=audio_codec,
        audio_channels=audio_channels,
        audio_bitrate=audio_bitrate,
        container=fmt.get("format_name", ""),
        file_size=int(fmt.get("size", 0)),
        effective_width=effective_w,
        effective_height=effective_h,
        is_vertical=is_vertical,
    )
