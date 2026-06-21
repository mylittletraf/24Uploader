from __future__ import annotations

from uploader.constants import HLS_SEGMENT_SECONDS, RENDITION_PRESETS


def build_rendition_hls_cmd(
    input_mp4: str,
    output_playlist: str,   # e.g. temp/720.m3u8
    segment_filename: str,  # e.g. temp/seg_720_%03d.ts
    segment_seconds: int = HLS_SEGMENT_SECONDS,
) -> list[str]:
    return [
        "ffmpeg", "-y",
        "-i", input_mp4,
        "-c", "copy",
        "-f", "hls",
        "-hls_time", str(segment_seconds),
        "-hls_playlist_type", "vod",
        "-hls_flags", "independent_segments",
        "-hls_segment_filename", segment_filename,
        output_playlist,
    ]


def _kbps(bitrate_str: str) -> int:
    """Parse '1800k' or '1800000' to bps."""
    s = bitrate_str.strip()
    if s.endswith("k"):
        return int(s[:-1]) * 1000
    if s.endswith("m"):
        return int(s[:-1]) * 1_000_000
    return int(s)


def build_master_playlist(renditions: list[int]) -> str:
    """Generate HLS master playlist referencing per-quality sub-playlists."""
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", ""]
    for h in sorted(renditions, reverse=True):
        p = RENDITION_PRESETS[h]
        bw = _kbps(p.video_bitrate) + _kbps(p.audio_bitrate)
        lines.append(
            f'#EXT-X-STREAM-INF:BANDWIDTH={bw},'
            f'RESOLUTION={p.width}x{p.height},'
            f'CODECS="avc1.640028,mp4a.40.2"'
        )
        lines.append(f"{h}.m3u8")
        lines.append("")
    return "\n".join(lines)
