from dataclasses import dataclass

HLS_SEGMENT_SECONDS = 6
DEFAULT_SCREENSHOT_COUNT = 10
DEFAULT_MAX_CONCURRENT_ENCODES = 3
MAX_CONCURRENT_ENCODES = 10
DEFAULT_FFMPEG_THREADS = 0  # 0 = auto

MANDATORY_RENDITIONS = {720, 480}
SUPPORTED_LANGUAGES = ["ru", "en"]
DEFAULT_LANGUAGE = "ru"

DEFAULT_TRAILER_PERCENTS = [10, 25, 50, 75, 90]
DEFAULT_TRAILER_SEGMENT_SECONDS = 5

APP_NAME = "24Uploader"
APP_ORG = "24Uploader"
KEYRING_SERVICE = "24uploader"

# Sentinel actor name used when importing videos without linking to a real actor
BULK_NO_ACTOR_NAME = "Без актёра"
BULK_NO_ACTOR_FOLDER = "__no_actor__"


@dataclass(frozen=True)
class RenditionPreset:
    height: int
    width: int
    video_bitrate: str
    maxrate: str
    bufsize: str
    audio_bitrate: str
    size_mb_per_min: float


RENDITION_PRESETS: dict[int, RenditionPreset] = {
    1080: RenditionPreset(
        height=1080, width=1920,
        video_bitrate="3000k",
        maxrate="4500k",
        bufsize="6000k",
        audio_bitrate="128k",
        size_mb_per_min=23.0,
    ),
    720: RenditionPreset(
        height=720, width=1280,
        video_bitrate="1800k",
        maxrate="2700k",
        bufsize="3600k",
        audio_bitrate="128k",
        size_mb_per_min=14.0,
    ),
    480: RenditionPreset(
        height=480, width=854,
        video_bitrate="900k",
        maxrate="1400k",
        bufsize="1800k",
        audio_bitrate="96k",
        size_mb_per_min=7.5,
    ),
}

# Vertical (9:16) presets — quality key = short side (width).
# Bitrates are intentionally identical to horizontal equivalents.
VERTICAL_RENDITION_PRESETS: dict[int, RenditionPreset] = {
    1080: RenditionPreset(
        height=1920, width=1080,
        video_bitrate="3000k",
        maxrate="4500k",
        bufsize="6000k",
        audio_bitrate="128k",
        size_mb_per_min=23.0,
    ),
    720: RenditionPreset(
        height=1280, width=720,
        video_bitrate="1800k",
        maxrate="2700k",
        bufsize="3600k",
        audio_bitrate="128k",
        size_mb_per_min=14.0,
    ),
    480: RenditionPreset(
        height=854, width=480,
        video_bitrate="900k",
        maxrate="1400k",
        bufsize="1800k",
        audio_bitrate="96k",
        size_mb_per_min=7.5,
    ),
}

# Video bitrate in bps (for size estimation)
RENDITION_VIDEO_BPS: dict[int, int] = {
    1080: 3_000_000,
    720: 1_800_000,
    480: 900_000,
}
RENDITION_AUDIO_BPS: dict[int, int] = {
    1080: 128_000,
    720: 128_000,
    480: 96_000,
}

TRAILER_VIDEO_BPS = 1_800_000
TRAILER_AUDIO_BPS = 128_000

UPLOAD_RETRY_ATTEMPTS = 3
UPLOAD_RETRY_BASE_DELAY = 2.0  # seconds
