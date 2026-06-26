from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class UploadSession:
    """Mutable state shared across all wizard steps for one upload run."""

    source_path: str = ""
    probe_result: object = None          # ffmpeg.probe.ProbeResult (avoid circular import)
    external_id: str = ""
    selected_renditions: set[int] = field(default_factory=lambda: {720, 480})
    translations: list[dict] = field(default_factory=list)
    tag_ids: list[int] = field(default_factory=list)
    category_ids: list[int] = field(default_factory=list)
    actor_ids: list[int] = field(default_factory=list)
    video_storage_id: int | None = None
    image_storage_id: int | None = None
    temp_dir: Path | None = None
    encode_results: dict = field(default_factory=dict)   # height -> ProbeResult of output
    poster_path: Path | None = None
    api_video_id: int | None = None
    final_status: str = ""
    is_vertical: bool = False
    crop_filter: str = ""          # e.g. 'crop=608:1080:656:0'; empty = no crop

    def reset(self) -> None:
        self.__init__()
