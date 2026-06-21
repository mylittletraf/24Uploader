from uploader.constants import (
    RENDITION_AUDIO_BPS,
    RENDITION_VIDEO_BPS,
    TRAILER_AUDIO_BPS,
    TRAILER_VIDEO_BPS,
)


def estimate_rendition_bytes(height: int, duration_sec: float) -> int:
    """Estimate encoded file size: (video_bps + audio_bps) * duration / 8."""
    video_bps = RENDITION_VIDEO_BPS.get(height, 1_800_000)
    audio_bps = RENDITION_AUDIO_BPS.get(height, 128_000)
    return int((video_bps + audio_bps) * duration_sec / 8)


def estimate_trailer_bytes(trailer_duration_sec: float) -> int:
    return int((TRAILER_VIDEO_BPS + TRAILER_AUDIO_BPS) * trailer_duration_sec / 8)


def estimate_hls_bytes(duration_sec: float) -> int:
    """HLS ≈ same as 720p rendition (copy mux)."""
    return estimate_rendition_bytes(720, duration_sec)


def estimate_total(
    selected_renditions: set[int],
    duration_sec: float,
    trailer_duration_sec: float,
    screenshot_count: int = 10,
) -> tuple[int, int]:
    """Return (estimated_video_size_bytes, estimated_images_size_bytes)."""
    renditions_bytes = sum(
        estimate_rendition_bytes(h, duration_sec) for h in selected_renditions
    )
    trailer_bytes = estimate_trailer_bytes(trailer_duration_sec)
    hls_bytes = estimate_hls_bytes(duration_sec)
    video_total = renditions_bytes + trailer_bytes + hls_bytes

    # screenshots: ~150 KB each + poster ~200 KB
    images_total = screenshot_count * 150_000 + 200_000

    return video_total, images_total
