from __future__ import annotations

import hashlib
import logging
import subprocess
import time
from pathlib import Path

from PySide6.QtCore import QThread, Signal

import uuid as _uuid

from uploader.api.client import ApiClient, ApiError, ConflictError
from uploader.api.models import (
    AssetInfo,
    CompleteUploadRequest,
    RenditionInfo,
    VideoCreateRequest,
)
from uploader.utils.slugify import slugify
from uploader.utils.video_title import ensure_title
from uploader.bulk.queue import (
    VIDEO_STATUS_ENCODED,
    VIDEO_STATUS_ENCODING,
    VIDEO_STATUS_FAILED,
    VIDEO_STATUS_QUEUED,
    VIDEO_STATUS_READY,
    VIDEO_STATUS_UPLOADING,
    BulkQueue,
    BulkVideo,
)
from uploader.config import AppConfig
from uploader.constants import MANDATORY_RENDITIONS, UPLOAD_RETRY_ATTEMPTS, UPLOAD_RETRY_BASE_DELAY
from uploader.ffmpeg.encoder import build_rendition_cmd, filter_renditions
from uploader.ffmpeg.hls import build_master_playlist, build_rendition_hls_cmd
from uploader.ffmpeg.pool import EncodeError, EncodeJob, EncodePool
from uploader.ffmpeg.probe import ProbeError, ProbeResult, run_ffprobe
from uploader.ffmpeg.workspace import clean_encode_artifacts
from uploader.ffmpeg.screenshots import build_screenshots_cmd
from uploader.ffmpeg.trailer import (
    build_concat_cmd,
    build_concat_list,
    build_segment_cmd,
    compute_segment_starts,
)
from uploader.upload.base import UploadError
from uploader.upload.factory import get_uploader
from uploader.utils.size_estimator import estimate_total

log = logging.getLogger(__name__)


class BulkWorker(QThread):
    """
    Processes bulk_videos one at a time from BulkQueue.
    For each video: encode → pick poster → upload → mark ready.
    Emits signals for UI updates.
    """

    # Video lifecycle signals
    video_status_changed = Signal(int, str)       # video_id, new_status
    video_progress = Signal(int, str, float)      # video_id, stage, 0.0–1.0
    video_error = Signal(int, str)                # video_id, message
    video_ready = Signal(int)                     # video_id
    video_published         = Signal(int)          # video_id — emitted after successful publish
    video_screenshots_ready = Signal(int)          # video_id — screenshots generated, ready for enrichment

    # Actor resolution signals — emit to pause queue and ask UI
    actor_conflict = Signal(int, str, int, list)  # local_actor_id, name, api_actor_id, aliases
    batch_finished = Signal()
    log_line = Signal(str)

    def __init__(
        self,
        queue: BulkQueue,
        config: AppConfig,
        api: ApiClient,
        auto_publish: bool = False,
        target_vid_ids: list[int] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._queue = queue
        self._config = config
        self._api = api
        self._auto_publish = auto_publish
        self._target_vid_ids = target_vid_ids
        self._cancelled = False
        self._pool: EncodePool | None = None
        # actor_id → resolved api_actor_id (after conflict resolution)
        self._resolved_actors: dict[int, int] = {}
        # actor_id → True means "waiting for user to resolve conflict"
        self._pending_actor_resolutions: dict[int, bool] = {}
        # actor_ids whose creation failed — skip all their videos
        self._failed_actor_ids: set[int] = set()
        # (kind, value_lower) → tag_id  — avoids repeated GET /admin/tags/ for same attr
        self._attr_tag_cache: dict[tuple[str, str], int] = {}

    def cancel(self) -> None:
        self._cancelled = True
        if self._pool:
            self._pool.cancel_all()

    def resolve_actor_conflict(self, local_actor_id: int, api_actor_id: int) -> None:
        """Called from UI thread when user picks an existing actor."""
        self._resolved_actors[local_actor_id] = api_actor_id
        self._pending_actor_resolutions.pop(local_actor_id, None)

    def retry_actor(self, local_actor_id: int) -> None:
        """Called after actor was renamed — clear pending so next run tries again."""
        self._pending_actor_resolutions.pop(local_actor_id, None)

    def skip_actor(self, local_actor_id: int) -> None:
        """Mark all queued videos for this actor as failed (user chose to skip)."""
        self._pending_actor_resolutions.pop(local_actor_id, None)
        videos = self._queue.list_videos(actor_id=local_actor_id, status="queued")
        for v in videos:
            self._fail(v.id, "Пропущено пользователем (конфликт имени актёра)")

    def run(self) -> None:
        try:
            self._run()
        except Exception:
            log.exception("BulkWorker: unhandled exception")
        finally:
            self.batch_finished.emit()

    def _run(self) -> None:
        if self._target_vid_ids is not None:
            for vid_id in self._target_vid_ids:
                if self._cancelled:
                    break
                video = self._queue.get_video(vid_id)
                if video and video.status == VIDEO_STATUS_QUEUED:
                    self._process_video(video)
        else:
            while not self._cancelled:
                skip_ids = list(self._pending_actor_resolutions.keys()) + list(self._failed_actor_ids)
                video = self._queue.next_queued_video(exclude_actor_ids=skip_ids or None)
                if video is None:
                    break
                self._process_video(video)

    # ------------------------------------------------------------------ per-video

    def _process_video(self, video: BulkVideo) -> None:
        vid_id = video.id

        # 1. Resolve actor
        api_actor_id = self._ensure_actor(video.actor_id)
        if api_actor_id is None:
            # Conflict pending — skip this video for now, it will be retried later
            return

        # 2. Setup temp directory
        temp = Path(self._config.temp_dir) / f"bulk_{vid_id}"
        temp.mkdir(parents=True, exist_ok=True)
        self._queue.update_video(vid_id, temp_dir=str(temp))

        # 3. Probe source
        try:
            probe = run_ffprobe(video.file_path)
        except ProbeError as e:
            self._fail(vid_id, f"ffprobe error: {e}")
            return

        # 4. Generate external_id from file path hash
        ext_id = hashlib.md5(video.file_path.encode()).hexdigest()
        # Store auto-detected orientation (only if not already set by user override)
        video = self._queue.get_video(vid_id)  # reload to pick up any UI-set is_vertical
        if video is None:
            return
        if video.is_vertical is None:
            self._queue.update_video(vid_id, is_vertical=probe.is_vertical, external_id=ext_id)
        else:
            self._queue.update_video(vid_id, external_id=ext_id)

        # Effective is_vertical: user override takes priority, else probe auto-detect
        is_vertical = video.is_vertical if video.is_vertical is not None else probe.is_vertical
        crop = video.crop_filter or ""

        # 5. Screenshots first (fast, from source) — user can pick poster while encoding
        screens_dir = temp / "screens"
        self._generate_screenshots(
            vid_id, video.file_path, probe, screens_dir,
            is_vertical=is_vertical, crop=crop,
        )
        screens = sorted(screens_dir.glob("*.webp")) if screens_dir.exists() else []
        poster_path: Path | None = None
        if screens:
            # Re-capture the middle frame at full source resolution (not the downscaled screenshot)
            count = self._config.screenshot_count or 1
            interval = probe.duration / (count + 1)
            mid_t = interval * (len(screens) // 2 + 1)
            poster_path = temp / "poster.webp"
            try:
                from uploader.ffmpeg.frame_capture import capture_frame
                capture_frame(video.file_path, mid_t, str(poster_path), width=None, crop=crop)
            except Exception:
                import shutil
                shutil.copy(screens[len(screens) // 2], poster_path)
            self._queue.update_video(vid_id, poster_path=str(poster_path))
        self.video_screenshots_ready.emit(vid_id)

        if self._cancelled:
            return

        # 6. Encode (renditions + HLS + trailer)
        self._queue.update_video(vid_id, status=VIDEO_STATUS_ENCODING)
        self.video_status_changed.emit(vid_id, VIDEO_STATUS_ENCODING)

        encode_results = self._encode(
            vid_id, video.file_path, probe, temp,
            is_vertical=is_vertical, crop=crop,
            rendition_heights=video.rendition_heights or [],
        )
        if encode_results is None:
            return

        self._queue.update_video(vid_id, status=VIDEO_STATUS_ENCODED)
        self.video_status_changed.emit(vid_id, VIDEO_STATUS_ENCODED)

        # 7. Encoding complete — stop here unless auto_publish is requested
        self._queue.update_video(vid_id, status=VIDEO_STATUS_ENCODED)
        self.video_status_changed.emit(vid_id, VIDEO_STATUS_ENCODED)

        if not self._auto_publish:
            return

        # 8. Upload + publish immediately (auto_publish=True mode)
        self._queue.update_video(vid_id, status=VIDEO_STATUS_UPLOADING)
        self.video_status_changed.emit(vid_id, VIDEO_STATUS_UPLOADING)

        # Reload to pick up any enrichment (title/description/tags) the operator saved
        # while the (long) encode was running — otherwise `video` here is stale.
        video = self._queue.get_video(vid_id) or video

        ok = self._upload(
            vid_id=vid_id,
            file_path=video.file_path,
            probe=probe,
            temp=temp,
            ext_id=ext_id,
            encode_results=encode_results,
            poster_path=poster_path,
            api_actor_id=api_actor_id,
            tag_ids=video.tag_ids,
            category_ids=video.category_ids,
            studio_ids=video.studio_ids,
            translations=video.translations,
            actor_ids=video.actor_ids,
            publish=True,
            is_vertical=is_vertical,
        )
        if ok:
            self.video_published.emit(vid_id)

    # ------------------------------------------------------------------ screenshots (pre-encode)

    def _generate_screenshots(
        self, vid_id: int, source: str, probe, screens_dir: Path,
        *, is_vertical: bool = False, crop: str = "",
    ) -> None:
        """Generate screenshots from source before encoding so user can pick a poster."""
        cfg = self._config
        screens_dir.mkdir(parents=True, exist_ok=True)
        screenshot_w = 720 if is_vertical else 1280
        screen_cmds = build_screenshots_cmd(
            input_path=source,
            output_dir=str(screens_dir),
            count=cfg.screenshot_count,
            duration=probe.duration,
            width=screenshot_w,
            crop=crop,
        )
        import subprocess as _sp
        for _lbl, cmd in screen_cmds:
            if self._cancelled:
                return
            _sp.run(cmd, capture_output=True)

    # ------------------------------------------------------------------ actor resolution

    def _ensure_actor(self, local_actor_id: int) -> int | None:
        """Return api_actor_id for local actor, handling conflict via UI signal."""
        # Already resolved
        if local_actor_id in self._resolved_actors:
            return self._resolved_actors[local_actor_id]

        # Still waiting for user to resolve conflict
        if local_actor_id in self._pending_actor_resolutions:
            return None

        actor = self._queue.get_actor_by_id(local_actor_id)
        if actor is None:
            return None

        # "No actor" sentinel — skip API creation, return -1 so upload proceeds without actor
        from uploader.constants import BULK_NO_ACTOR_NAME
        if actor.name == BULK_NO_ACTOR_NAME:
            self._resolved_actors[local_actor_id] = -1
            return -1

        # Actor already has an API ID (created in a previous run)
        if actor.api_actor_id is not None:
            self._resolved_actors[local_actor_id] = actor.api_actor_id
            return actor.api_actor_id

        # Search backend for existing actor with same name
        try:
            matches = self._api.get_actors(q=actor.name, limit=10)
        except Exception as e:
            log.warning("Actor search failed: %s", e)
            matches = []

        exact = [m for m in matches if m.name.lower() == actor.name.lower()]
        if exact:
            # Pause and ask UI
            api_match = exact[0]
            aliases = actor.info_attrs.get("aliases", [])
            self._pending_actor_resolutions[local_actor_id] = True
            self.actor_conflict.emit(local_actor_id, actor.name, api_match.id, aliases)
            # Return None — this video will be retried after resolution
            return None

        # No conflict — create actor now
        api_actor_id = self._create_actor(actor.name, actor.info_attrs)
        if api_actor_id is None:
            # Creation failed — mark all queued videos for this actor as failed
            self._failed_actor_ids.add(local_actor_id)
            for v in self._queue.list_videos(actor_id=local_actor_id, status=VIDEO_STATUS_QUEUED):
                self._fail(v.id, f"Не удалось создать актёра «{actor.name}»")
            return None
        self._queue.set_actor_api_id(local_actor_id, api_actor_id)
        self._resolved_actors[local_actor_id] = api_actor_id
        return api_actor_id

    def _create_actor(self, name: str, info_attrs: dict) -> int | None:
        aliases = info_attrs.get("aliases", [])
        payload: dict = {
            "gender": info_attrs.get("gender", "woman"),
            "is_active": True,
            "translations": [{"language": "ru", "name": name, "slug": slugify(name), "aliases": aliases}],
        }

        # Optional scalar fields
        for k in ("birth_date", "weight", "height", "birth_place", "wikidata_id"):
            if info_attrs.get(k):
                payload[k] = info_attrs[k]
        for k in ("career_start_year", "career_end_year"):
            if info_attrs.get(k):
                payload[k] = info_attrs[k]
        if info_attrs.get("external_links"):
            payload["external_links"] = info_attrs["external_links"]
        if "is_indexable" in info_attrs:
            payload["is_indexable"] = info_attrs["is_indexable"]

        # Attribute-type tags: eye_color, hair_color, etc.
        # Support both {kind}_id (direct tag ID from UI pickers) and {kind} (tag name, legacy)
        for attr_key, api_key in {
            "eye_color":  "eye_color_id",
            "hair_color": "hair_color_id",
            "body_type":  "body_type_id",
            "bra_size":   "bra_size_id",
            "boobs_type": "boobs_type_id",
            "country":    "country_id",
            "ethnicity":  "ethnicity_id",
        }.items():
            direct_id = info_attrs.get(f"{attr_key}_id")
            if direct_id is not None:
                payload[api_key] = direct_id
            elif info_attrs.get(attr_key):
                tag_id = self._get_or_create_attr_tag(attr_key, info_attrs[attr_key])
                if tag_id is not None:
                    payload[api_key] = tag_id

        base_slug = slugify(name)
        for attempt in range(3):
            slug = base_slug if attempt == 0 else f"{base_slug}-{_uuid.uuid4().hex[:6]}"
            payload["translations"] = [{"language": "ru", "name": name, "slug": slug, "aliases": aliases}]
            try:
                actor = self._api.create_actor(payload)
                self.log_line.emit(f"Актёр создан: {name} (id={actor.id})")
                return actor.id
            except ApiError as e:
                if e.status_code == 400 and "slug" in str(e).lower() and attempt < 2:
                    continue
                self.log_line.emit(f"Ошибка создания актёра {name}: {e}")
                return None
            except Exception as e:
                self.log_line.emit(f"Ошибка создания актёра {name}: {e}")
                return None
        return None

    def _get_or_create_attr_tag(self, kind: str, value: str) -> int | None:
        """Find existing tag by kind+name or create it. Never duplicates. Results are cached."""
        cache_key = (kind, value.lower())
        if cache_key in self._attr_tag_cache:
            return self._attr_tag_cache[cache_key]
        try:
            matches = self._api.get_tags(q=value, kind=kind, limit=10)
            exact = [t for t in matches if t.name.lower() == value.lower()]
            if exact:
                tag_id = exact[0].id
            else:
                tag_id = self._create_tag(kind, value)
                if tag_id is None:
                    return None
            self._attr_tag_cache[cache_key] = tag_id
            return tag_id
        except Exception as e:
            self.log_line.emit(f"Ошибка тега {kind}={value}: {e}")
            return None

    def _create_tag(self, kind: str, name: str) -> int | None:
        """Create a tag with slug-collision retry."""
        _kind_flags: dict = {
            "is_category": False, "is_country": False, "is_body_type": False,
            "is_bra_size": False, "is_boobs_type": False,
            "is_hair_color": False, "is_eye_color": False,
            "is_ethnicity": False,
        }
        if kind != "content":
            _kind_flags[f"is_{kind}"] = True

        base_slug = slugify(name)
        for attempt in range(3):
            slug = base_slug if attempt == 0 else f"{base_slug}-{_uuid.uuid4().hex[:6]}"
            try:
                tag = self._api.create_tag({
                    **_kind_flags,
                    "is_active": True,
                    "translations": [{"language": "ru", "name": name, "slug": slug, "aliases": []}],
                })
                self.log_line.emit(f"Тег создан: {name} (kind={kind}, id={tag.id})")
                return tag.id
            except ApiError as e:
                if e.status_code == 400 and "slug" in str(e).lower() and attempt < 2:
                    continue  # retry with unique suffix
                self.log_line.emit(f"Ошибка создания тега {kind}={name}: {e}")
                return None
            except Exception as e:
                self.log_line.emit(f"Ошибка создания тега {kind}={name}: {e}")
                return None
        return None

    # ------------------------------------------------------------------ encoding

    def _encode(
        self,
        vid_id: int,
        source: str,
        probe: ProbeResult,
        temp: Path,
        is_vertical: bool = False,
        crop: str = "",
        rendition_heights: list[int] | None = None,
    ) -> dict | None:
        # Wipe encode outputs left over from a previous (possibly crashed) session
        # so a partial/corrupt rendition can never be reused by this run.
        clean_encode_artifacts(temp)

        if rendition_heights:
            renditions = set(rendition_heights) | MANDATORY_RENDITIONS
        else:
            renditions = set(self._config.default_renditions) | MANDATORY_RENDITIONS
        # Never upscale: drop renditions larger than the source's short side.
        short_side = probe.effective_width if is_vertical else probe.effective_height
        renditions = filter_renditions(renditions, short_side)
        cfg = self._config
        wm = cfg.watermark if cfg.watermark.enabled else None
        duration = probe.duration

        self._pool = EncodePool(max_workers=cfg.max_concurrent_encodes)
        encode_results: dict = {}

        # Renditions
        jobs: list[EncodeJob] = []
        for height in sorted(renditions):
            out = str(temp / f"{height}.mp4")
            cmd = build_rendition_cmd(
                input_path=source,
                output_path=out,
                height=height,
                fps=probe.fps,
                preset=cfg.ffmpeg_preset,
                ffmpeg_threads=cfg.ffmpeg_threads,
                watermark=wm,
                use_crf=cfg.use_crf,
                hw_encoder=cfg.hw_encoder,
                nvenc_codec=cfg.nvenc_codec,
                nvenc_multipass=cfg.nvenc_multipass,
                use_nvdec=cfg.use_nvdec,
                is_vertical=is_vertical,
                crop=crop,
            )
            jobs.append(EncodeJob(label=f"{height}p", cmd=cmd, duration_sec=duration))

        try:
            self._pool.run_jobs(
                jobs,
                progress_cb=lambda lbl, pct: self.video_progress.emit(vid_id, "renditions", pct),
            )
        except EncodeError as e:
            if not self._cancelled:
                self._fail(vid_id, f"Encode error: {e}")
            return None

        if self._cancelled:
            return None

        for height in renditions:
            out_path = str(temp / f"{height}.mp4")
            try:
                encode_results[height] = run_ffprobe(out_path)
            except ProbeError:
                pass

        # Persist encode_results before MP4 files are deleted in HLS step
        import json as _json
        er_json: dict = {}
        for h, pr in encode_results.items():
            er_json[str(h)] = {
                "width": pr.width, "height": pr.height,
                "duration": pr.duration,
                "video_bitrate": pr.video_bitrate,
                "file_size": pr.file_size,
            }
        (temp / "encode_results.json").write_text(_json.dumps(er_json), encoding="utf-8")

        # HLS
        for h in sorted(renditions):
            if self._cancelled:
                return None
            mp4 = str(temp / f"{h}.mp4")
            m3u8 = f"{h}.m3u8"
            seg = f"seg_{h}_%03d.ts"
            cmd = build_rendition_hls_cmd(mp4, m3u8, seg)
            result = subprocess.run(cmd, capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", cwd=str(temp))
            if result.returncode != 0 and not self._cancelled:
                log.error("HLS %sp ffmpeg failed (full stderr):\n%s", h, result.stderr)
                self._fail(vid_id, f"HLS {h}p failed: {result.stderr[-1500:]}")
                return None
            p = temp / f"{h}.mp4"
            if p.exists():
                p.unlink()
            self.video_progress.emit(vid_id, "hls", (sorted(renditions).index(h) + 1) / len(renditions))

        master = build_master_playlist(sorted(renditions))
        (temp / "playlist.m3u8").write_text(master, encoding="utf-8")

        # Trailer
        starts = compute_segment_starts(duration, cfg.trailer)
        seg_jobs: list[EncodeJob] = []
        seg_paths: list[str] = []
        for i, start in enumerate(starts):
            seg_out = str(temp / f"seg_trailer_{i}.mp4")
            seg_paths.append(seg_out)
            cmd = build_segment_cmd(
                input_path=source,
                output_path=seg_out,
                start=start,
                duration=cfg.trailer.segment_seconds,
                ffmpeg_threads=cfg.ffmpeg_threads,
                watermark=wm,
                hw_encoder=cfg.hw_encoder,
                nvenc_codec=cfg.nvenc_codec,
                nvenc_multipass=cfg.nvenc_multipass,
                use_nvdec=cfg.use_nvdec,
                is_vertical=is_vertical,
                crop=crop,
            )
            seg_jobs.append(EncodeJob(label=f"trailer_seg_{i}", cmd=cmd, duration_sec=cfg.trailer.segment_seconds))

        try:
            self._pool.run_jobs(seg_jobs, progress_cb=lambda lbl, pct: self.video_progress.emit(vid_id, "trailer", pct))
        except EncodeError as e:
            if not self._cancelled:
                self._fail(vid_id, f"Trailer error: {e}")
            return None

        if self._cancelled:
            return None

        list_txt = temp / "trailer_list.txt"
        list_txt.write_text(build_concat_list(seg_paths))
        concat_result = subprocess.run(
            build_concat_cmd(str(list_txt), str(temp / "trailer.mp4")),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if concat_result.returncode != 0 and not self._cancelled:
            self._fail(vid_id, f"Trailer concat failed: {concat_result.stderr[-300:]}")
            return None

        # Screenshots are generated before encoding in _generate_screenshots()
        return encode_results

    # ------------------------------------------------------------------ upload

    def _upload(
        self,
        vid_id: int,
        file_path: str,
        probe: ProbeResult,
        temp: Path,
        ext_id: str,
        encode_results: dict,
        poster_path: Path | None,
        api_actor_id: int,
        tag_ids: list[int],
        category_ids: list[int],
        studio_ids: list[int] | None = None,
        translations: dict | None = None,
        actor_ids: list[int] | None = None,
        publish: bool = False,
        is_vertical: bool = False,
    ) -> bool:
        cfg = self._config
        renditions_set = set(cfg.default_renditions) | MANDATORY_RENDITIONS
        # Match the no-upscale filtering done at encode time so we reference only
        # the renditions that were actually produced.
        _short = probe.effective_width if is_vertical else probe.effective_height
        renditions_set = filter_renditions(renditions_set, _short)

        from uploader.ffmpeg.trailer import trailer_duration
        t_dur = trailer_duration(cfg.trailer)
        est_video, est_images = estimate_total(
            renditions_set, probe.duration, t_dur, cfg.screenshot_count,
        )

        # Primary (resolved) actor + any additional actors picked in the enrichment panel.
        all_actors: list[int] = [] if api_actor_id < 0 else [api_actor_id]
        for a in (actor_ids or []):
            if a not in all_actors:
                all_actors.append(a)

        # Create video record (minimal — metadata enriched later)
        req = VideoCreateRequest(
            external_id=ext_id,
            duration=int(probe.duration),
            video_storage_id=cfg.default_video_server_id,
            image_storage_id=cfg.default_image_server_id,
            tags=tag_ids,
            categories=category_ids,
            studios=studio_ids or [],
            actors=all_actors,
            estimated_video_size_bytes=est_video,
            estimated_images_size_bytes=est_images,
            translations=ensure_title([
                {
                    "language": lang,
                    "title": tr.get("title", ""),
                    "slug": tr.get("slug", "") or slugify(tr.get("title", "")),
                    "description": tr.get("description", ""),
                }
                for lang, tr in (translations or {}).items()
                if tr.get("title") or tr.get("description")
            ], file_path),
            is_publish=False,
            is_vertical=is_vertical,
        )

        try:
            video_resp = self._api.create_video(req)
        except ConflictError as e:
            # Video already exists — store its ID and mark ready
            self.log_line.emit(f"Video conflict (existing id={e.existing_id}) for {Path(file_path).name}")
            if e.existing_id:
                self._queue.update_video(vid_id, api_video_id=e.existing_id, status=VIDEO_STATUS_READY)
                self.video_status_changed.emit(vid_id, VIDEO_STATUS_READY)
                self.video_ready.emit(vid_id)
            else:
                self._fail(vid_id, f"ConflictError: {e}")
            return False
        except Exception as e:
            self._fail(vid_id, f"Create video error: {e}")
            return False

        api_video_id = video_resp.id
        self._queue.update_video(vid_id, api_video_id=api_video_id)
        storage_path = video_resp.storage_path.strip("/")
        video_storage = video_resp.video_storage
        image_storage = video_resp.image_storage
        expected = video_resp.expected_files

        # API may omit image_storage — resolve from config if needed
        if image_storage is None and cfg.default_image_server_id:
            try:
                servers = self._api.get_storage_servers("image")
                image_storage = next(
                    (s for s in servers if s.id == cfg.default_image_server_id), None
                )
            except Exception as exc:
                self.log_line.emit(f"[warn] Could not resolve image server: {exc}")
        if image_storage is not None and not image_storage.upload_path and cfg.default_image_server_upload_path:
            image_storage = image_storage.model_copy(
                update={"upload_path": cfg.default_image_server_upload_path}
            )

        self.log_line.emit(f"Video created: id={api_video_id}, path={storage_path}")
        if image_storage:
            self.log_line.emit(f"Image server: id={image_storage.id}, path={image_storage.upload_path}")
        else:
            self.log_line.emit("[warn] Image server not resolved — images will go to video server")

        # Build file lists
        files_video: list[tuple[Path, str]] = []
        files_image: list[tuple[Path, str]] = []

        def _add(local_name: str, rel: str, kind: str) -> None:
            local = temp / local_name
            if not local.exists():
                return
            (files_image if kind == "image" else files_video).append((local, rel))

        for fname in expected.video_storage:
            _add(fname, fname, "video")
        for fname in expected.image_storage:
            _add(fname, fname, "image")

        existing_v = {r for _, r in files_video}
        if "playlist.m3u8" not in existing_v:
            _add("playlist.m3u8", "playlist.m3u8", "video")
        for h in sorted(renditions_set):
            rel = f"{h}.m3u8"
            if rel not in existing_v:
                _add(rel, rel, "video")
        existing_v = {r for _, r in files_video}
        for ts in sorted(temp.glob("seg_*.ts")):
            if ts.name not in existing_v:
                files_video.append((ts, ts.name))
        if "trailer.mp4" not in existing_v:
            _add("trailer.mp4", "trailer.mp4", "video")

        existing_i = {r for _, r in files_image}
        screens_dir = temp / "screens"
        if screens_dir.exists():
            for s in sorted(screens_dir.glob("*.webp")):
                rel = f"screens/{s.name}"
                if rel not in existing_i:
                    files_image.append((s, rel))

        # Generate multi-aspect poster variants (16:9, 4:3, 1:1) from source frame
        poster_variants: list[tuple[Path, str, int, int, int]] = []
        if poster_path and poster_path.exists():
            from uploader.bulk.image_uploader import prepare_poster_variants
            try:
                poster_variants = prepare_poster_variants(poster_path, temp)
            except Exception as _pv_err:
                self.log_line.emit(f"Poster variants warning: {_pv_err}")
        for var_path, var_rel, _, _, _ in poster_variants:
            if var_rel not in existing_i:
                files_image.append((var_path, var_rel))

        # Upload
        def _upload_batch(files: list[tuple[Path, str]], storage_info) -> bool:
            if not files or not storage_info:
                return True
            creds = cfg.get_server_creds(storage_info.id)
            uploader = get_uploader(storage_info, creds, mirror_root=cfg.mirror_dir)
            base = storage_info.upload_path.rstrip("/")
            is_local = storage_info.backend.lower() == "local"
            remote_base = base if is_local else f"{base}/{storage_path}"
            try:
                uploader.connect()
                uploader.makedirs(remote_base)
                created_dirs: set[str] = {remote_base}
                for local_path, rel in files:
                    remote = rel if is_local else f"{remote_base}/{rel}"
                    parent = remote.rsplit("/", 1)[0] if "/" in remote else remote_base
                    if parent not in created_dirs:
                        uploader.makedirs(parent)
                        created_dirs.add(parent)
                    self.log_line.emit(f"→ {rel}")
                    self._upload_file_with_retry(uploader, local_path, remote, vid_id)
            finally:
                uploader.disconnect()
            return True

        try:
            _upload_batch(files_video, video_storage)
            _upload_batch(files_image, image_storage or video_storage)
        except (UploadError, Exception) as e:
            self._fail(vid_id, f"Upload error: {e}")
            return False

        # Complete upload
        rendition_list: list[RenditionInfo] = []
        assets: list[AssetInfo] = []
        assets.append(AssetInfo(kind="playlist", filename="playlist.m3u8", relative_path="playlist.m3u8"))
        for h in sorted(renditions_set):
            pr = encode_results.get(h)
            ts_size = sum(ts.stat().st_size for ts in temp.glob(f"seg_{h}_*.ts"))
            rendition_list.append(RenditionInfo(
                quality=str(h), format="hls", filename=f"{h}.m3u8",
                width=pr.width if pr else 0, height=pr.height if pr else h,
                size_bytes=ts_size or (pr.file_size if pr else 0),
                duration=int(pr.duration) if pr else 0,
                bitrate=pr.video_bitrate if pr else 0,
            ))
            assets.append(AssetInfo(kind="hls_stream", filename=f"{h}.m3u8", relative_path=f"{h}.m3u8"))

        trailer_p = temp / "trailer.mp4"
        if trailer_p.exists():
            assets.append(AssetInfo(kind="trailer", filename="trailer.mp4", relative_path="trailer.mp4", size_bytes=trailer_p.stat().st_size))

        for var_path, var_rel, var_w, var_h, sort_order in poster_variants:
            if var_path.exists():
                assets.append(AssetInfo(
                    kind="poster",
                    filename=var_rel,
                    relative_path=var_rel,
                    size_bytes=var_path.stat().st_size,
                    width=var_w,
                    height=var_h,
                    sort_order=sort_order,
                ))

        if screens_dir.exists():
            for i, s in enumerate(sorted(screens_dir.glob("*.webp")), start=1):
                assets.append(AssetInfo(kind="screenshot", filename=s.name, relative_path=f"screens/{s.name}", size_bytes=s.stat().st_size, sort_order=i))

        try:
            self._api.complete_upload(
                api_video_id,
                CompleteUploadRequest(
                    renditions=rendition_list, assets=assets,
                    is_publish=publish, is_vertical=is_vertical,
                ),
            )
        except Exception as e:
            self._fail(vid_id, f"Complete-upload error: {e}")
            return False

        try:
            self._api.verify_files(api_video_id)
        except Exception as e:
            self.log_line.emit(f"Verify warning for video {api_video_id}: {e}")

        return True

    def _upload_file_with_retry(self, uploader, local_path: Path, remote: str, vid_id: int) -> None:
        for attempt in range(1, UPLOAD_RETRY_ATTEMPTS + 1):
            try:
                uploader.upload_file(
                    local_path,
                    remote,
                    progress_cb=lambda sent, total: self.video_progress.emit(vid_id, "upload", sent / max(total, 1)),
                )
                return
            except UploadError as e:
                if attempt >= UPLOAD_RETRY_ATTEMPTS:
                    raise
                delay = UPLOAD_RETRY_BASE_DELAY * (2 ** (attempt - 1))
                time.sleep(delay)

    def _fail(self, vid_id: int, msg: str) -> None:
        log.error("Bulk video %d failed: %s", vid_id, msg)
        self._queue.update_video(vid_id, status=VIDEO_STATUS_FAILED, error=msg)
        self.video_status_changed.emit(vid_id, VIDEO_STATUS_FAILED)
        self.video_error.emit(vid_id, msg)
