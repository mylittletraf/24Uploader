from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import keyring

from uploader.constants import (
    APP_NAME,
    DEFAULT_FFMPEG_THREADS,
    DEFAULT_MAX_CONCURRENT_ENCODES,
    DEFAULT_SCREENSHOT_COUNT,
    DEFAULT_TRAILER_PERCENTS,
    DEFAULT_TRAILER_SEGMENT_SECONDS,
    KEYRING_SERVICE,
)

log = logging.getLogger(__name__)


def _config_dir() -> Path:
    base = os.environ.get("APPDATA", os.path.expanduser("~"))
    d = Path(base) / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class TrailerConfig:
    mode: str = "percent"                                  # "percent" | "even"
    percents: list[int] = field(default_factory=lambda: list(DEFAULT_TRAILER_PERCENTS))
    trailer_count: int = 5
    offset_start_pct: float = 5.0
    offset_end_pct: float = 5.0
    segment_seconds: float = DEFAULT_TRAILER_SEGMENT_SECONDS


@dataclass
class WatermarkConfig:
    enabled: bool = False
    path: str = ""
    corner: str = "bottom-right"                           # top-left|top-right|bottom-left|bottom-right
    offset_x: int = 20
    offset_y: int = 20
    scale_pct: float = 0.0                                 # 0 = native size
    opacity: float = 1.0


@dataclass
class RenditionBitrates:
    """Override bitrates for a single resolution; empty string = use default."""
    video_bitrate: str = ""
    maxrate: str = ""
    bufsize: str = ""
    audio_bitrate: str = ""


@dataclass
class AppConfig:
    base_url: str = ""
    username: str = ""
    temp_dir: str = ""
    max_concurrent_encodes: int = DEFAULT_MAX_CONCURRENT_ENCODES
    ffmpeg_threads: int = DEFAULT_FFMPEG_THREADS
    screenshot_count: int = DEFAULT_SCREENSHOT_COUNT
    ffmpeg_preset: str = "medium"                          # veryfast..slow
    use_crf: bool = False
    auto_publish: bool = True                               # is_publish in complete-upload
    hw_encoder: str = "cpu"                                # "cpu" | "nvenc"
    nvenc_codec: str = "h264"                              # "h264" | "hevc"
    nvenc_multipass: bool = True                           # -tune hq -multipass fullres
    use_nvdec: bool = False                                # -hwaccel cuda для декодирования
    trailer: TrailerConfig = field(default_factory=TrailerConfig)
    watermark: WatermarkConfig = field(default_factory=WatermarkConfig)
    rendition_overrides: dict[str, RenditionBitrates] = field(default_factory=dict)
    # server_credentials[server_id] stored in keyring; this dict holds non-secret fields
    server_backends: dict[str, str] = field(default_factory=dict)  # server_id -> backend type
    default_renditions: list[int] = field(default_factory=lambda: [1080, 720, 480])
    default_video_server_id: int | None = None
    default_video_server_upload_path: str = ""
    default_image_server_id: int | None = None
    default_image_server_upload_path: str = ""
    mirror_dir: str = ""

    _path: Path = field(default_factory=lambda: _config_dir() / "config.json", init=False, repr=False)

    # ------------------------------------------------------------------ persistence

    def save(self) -> None:
        data = asdict(self)
        data.pop("_path", None)
        try:
            self._path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError as e:
            log.error("Cannot save config: %s", e)

    @classmethod
    def load(cls) -> AppConfig:
        path = _config_dir() / "config.json"
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            cfg = cls()
            cfg.base_url = data.get("base_url", "")
            cfg.username = data.get("username", "")
            cfg.temp_dir = data.get("temp_dir", "")
            cfg.max_concurrent_encodes = int(data.get("max_concurrent_encodes", DEFAULT_MAX_CONCURRENT_ENCODES))
            cfg.ffmpeg_threads = int(data.get("ffmpeg_threads", DEFAULT_FFMPEG_THREADS))
            cfg.screenshot_count = int(data.get("screenshot_count", DEFAULT_SCREENSHOT_COUNT))
            cfg.ffmpeg_preset = data.get("ffmpeg_preset", "medium")
            cfg.use_crf = bool(data.get("use_crf", False))
            cfg.auto_publish = bool(data.get("auto_publish", True))
            cfg.hw_encoder = data.get("hw_encoder", "cpu")
            cfg.nvenc_codec = data.get("nvenc_codec", "h264")
            cfg.nvenc_multipass = bool(data.get("nvenc_multipass", True))
            cfg.use_nvdec = bool(data.get("use_nvdec", False))
            if "trailer" in data:
                t = data["trailer"]
                cfg.trailer = TrailerConfig(
                    mode=t.get("mode", "percent"),
                    percents=t.get("percents", list(DEFAULT_TRAILER_PERCENTS)),
                    trailer_count=int(t.get("trailer_count", 5)),
                    offset_start_pct=float(t.get("offset_start_pct", 5.0)),
                    offset_end_pct=float(t.get("offset_end_pct", 5.0)),
                    segment_seconds=float(t.get("segment_seconds", DEFAULT_TRAILER_SEGMENT_SECONDS)),
                )
            if "watermark" in data:
                w = data["watermark"]
                cfg.watermark = WatermarkConfig(
                    enabled=bool(w.get("enabled", False)),
                    path=w.get("path", ""),
                    corner=w.get("corner", "bottom-right"),
                    offset_x=int(w.get("offset_x", 20)),
                    offset_y=int(w.get("offset_y", 20)),
                    scale_pct=float(w.get("scale_pct", 0.0)),
                    opacity=float(w.get("opacity", 1.0)),
                )
            cfg.rendition_overrides = {
                k: RenditionBitrates(**v)
                for k, v in data.get("rendition_overrides", {}).items()
            }
            cfg.server_backends = data.get("server_backends", {})
            cfg.default_renditions = data.get("default_renditions", [1080, 720, 480])
            raw_vs = data.get("default_video_server_id")
            cfg.default_video_server_id = int(raw_vs) if raw_vs is not None else None
            cfg.default_video_server_upload_path = data.get("default_video_server_upload_path", "")
            raw_is = data.get("default_image_server_id")
            cfg.default_image_server_id = int(raw_is) if raw_is is not None else None
            cfg.default_image_server_upload_path = data.get("default_image_server_upload_path", "")
            cfg.mirror_dir = data.get("mirror_dir", "")
            return cfg
        except Exception as e:
            log.warning("Config load error (%s), using defaults", e)
            return cls()

    # ------------------------------------------------------------------ secrets

    def get_password(self) -> str:
        return keyring.get_password(KEYRING_SERVICE, "api_password") or ""

    def set_password(self, password: str) -> None:
        if password:
            keyring.set_password(KEYRING_SERVICE, "api_password", password)

    def get_server_creds(self, server_id: int | str) -> dict[str, Any]:
        raw = keyring.get_password(KEYRING_SERVICE, f"server_{server_id}")
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def set_server_creds(self, server_id: int | str, creds: dict[str, Any]) -> None:
        keyring.set_password(KEYRING_SERVICE, f"server_{server_id}", json.dumps(creds))

    # ------------------------------------------------------------------ helpers

    def get_temp_dir(self) -> Path:
        if self.temp_dir:
            return Path(self.temp_dir)
        return _config_dir() / "temp"
