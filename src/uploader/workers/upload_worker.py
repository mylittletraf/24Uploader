from __future__ import annotations

import json as _json
import logging
import time
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QThread, Signal

from uploader.api.client import ApiClient, ConflictError
from uploader.api.models import (
    AssetInfo,
    CompleteUploadRequest,
    RenditionInfo,
    VideoCreateRequest,
)
from uploader.config import AppConfig
from uploader.ffmpeg.probe import ProbeError, run_ffprobe
from uploader.session import UploadSession
from uploader.upload.base import UploadError
from uploader.upload.factory import get_uploader
from uploader.utils.size_estimator import estimate_total
from uploader.utils.slugify import slugify
from uploader.utils.video_title import ensure_title
from uploader.constants import (
    MANDATORY_RENDITIONS,
    UPLOAD_RETRY_ATTEMPTS,
    UPLOAD_RETRY_BASE_DELAY,
)

log = logging.getLogger(__name__)


def _apply_upload_path_override(storage_info, override_base: str):
    """Prepend override_base when upload_path is empty or relative (backend misconfigured)."""
    raw = storage_info.upload_path or ""
    is_abs = raw.startswith("/") or (len(raw) > 1 and raw[1] == ":")
    if not is_abs and override_base:
        base = override_base.rstrip("/")
        new_path = f"{base}/{raw}" if raw else base
        return storage_info.model_copy(update={"upload_path": new_path})
    return storage_info


class UploadWorker(QThread):
    file_started     = Signal(str)
    # qint64: byte counts exceed 32-bit int for files/uploads larger than ~2 GB
    file_progress    = Signal(str, "qint64", "qint64")  # filename, bytes_sent, total
    file_finished    = Signal(str)
    stage_changed    = Signal(str)            # "create" | "upload" | "complete" | "verify"
    upload_speed     = Signal(float)          # bytes/sec
    overall_progress = Signal("qint64", "qint64")       # bytes_done, bytes_total
    all_finished     = Signal(str, str)       # status, message
    error            = Signal(str)
    log_line         = Signal(str)

    def __init__(
        self,
        session: UploadSession,
        config: AppConfig,
        api: ApiClient,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._config = config
        self._api = api

    def run(self) -> None:
        try:
            self._run()
        except Exception:
            log.exception("UploadWorker: unhandled exception")
            self.error.emit("Внутренняя ошибка — подробности в логе")

    def _run(self) -> None:
        session = self._session
        cfg = self._config
        temp = session.temp_dir
        if not temp or not temp.exists():
            self.error.emit(f"Рабочая папка не найдена: {temp}. Запустите шаг «Подготовка» заново.")
            return

        # ---- Estimate sizes ---------------------------------------------------
        from uploader.ffmpeg.trailer import trailer_duration
        t_dur = trailer_duration(cfg.trailer)
        est_video, est_images = estimate_total(
            session.selected_renditions,
            session.probe_result.duration,
            t_dur,
            cfg.screenshot_count,
        )

        # ---- Validate required fields ----------------------------------------
        if not session.video_storage_id:
            self.error.emit("Видео-сервер не выбран. Вернитесь на шаг «Серверы» и выберите хранилище.")
            return

        # ---- Create video record ---------------------------------------------
        self.stage_changed.emit("create")
        self.log_line.emit("Создание записи на сервере...")
        req = VideoCreateRequest(
            external_id=session.external_id,
            duration=int(session.probe_result.duration),
            video_storage_id=session.video_storage_id,
            image_storage_id=session.image_storage_id,
            tags=session.tag_ids,
            categories=session.category_ids,
            actors=session.actor_ids,
            estimated_video_size_bytes=est_video,
            estimated_images_size_bytes=est_images,
            translations=ensure_title(session.translations, session.source_path),
            is_vertical=session.is_vertical,
        )
        try:
            video_resp = self._api.create_video(req)
        except ConflictError as e:
            self.all_finished.emit("conflict", f"Видео уже загружено (id={e.existing_id})")
            return
        except Exception as e:
            self.error.emit(f"Ошибка создания записи: {e}")
            return

        session.api_video_id = video_resp.id
        storage_path = video_resp.storage_path.strip("/")
        self.log_line.emit(f"Запись создана: id={video_resp.id}, storage_path={storage_path}")
        self.log_line.emit(f"Локальная папка: {temp}")

        # ---- Build file list -------------------------------------------------
        video_storage = video_resp.video_storage
        image_storage = video_resp.image_storage

        # Fallback: resolve image_storage from config when API returns null
        if image_storage is None and cfg.default_image_server_id:
            try:
                servers = self._api.get_storage_servers("image")
                image_storage = next(
                    (s for s in servers if s.id == cfg.default_image_server_id), None
                )
            except Exception as exc:
                self.log_line.emit(f"[warn] Не удалось получить image-сервер: {exc}")

        video_storage = _apply_upload_path_override(video_storage, cfg.default_video_server_upload_path)
        if image_storage is not None:
            image_storage = _apply_upload_path_override(image_storage, cfg.default_image_server_upload_path)

        self.log_line.emit(f"Video-сервер: id={video_storage.id}, upload_path={video_storage.upload_path!r}, backend={video_storage.backend}")
        if image_storage:
            self.log_line.emit(f"Image-сервер: id={image_storage.id}, upload_path={image_storage.upload_path!r}, backend={image_storage.backend}")
        else:
            self.log_line.emit("[warn] Image-сервер не определён — скриншоты/постер пойдут на video-сервер")

        expected = video_resp.expected_files
        self.log_line.emit(f"expected_files.video: {expected.video_storage}")
        self.log_line.emit(f"expected_files.image: {expected.image_storage}")

        # Gather files to upload
        files_video: list[tuple[Path, str]] = []
        files_image: list[tuple[Path, str]] = []

        def _add(local_name: str, rel: str, storage: str) -> None:
            local = temp / local_name
            if not local.exists():
                self.log_line.emit(f"⚠ Не найден локально: {local}")
                return
            self.log_line.emit(f"✓ Найден: {local_name} ({local.stat().st_size // 1024} КБ)")
            if storage == "image":
                files_image.append((local, rel))
            else:
                files_video.append((local, rel))

        for fname in expected.video_storage:
            _add(fname, fname, "video")
        for fname in expected.image_storage:
            _add(fname, fname, "image")

        # HLS-only mode: expected_files from server may still list old MP4 names or
        # just playlist.m3u8. Always build the complete HLS file list from local temp.
        # Master playlist + per-quality sub-playlists + all .ts segments + trailer.
        existing_video_rels = {rel for _, rel in files_video}

        # Master playlist
        if "playlist.m3u8" not in existing_video_rels:
            _add("playlist.m3u8", "playlist.m3u8", "video")

        # Per-rendition playlists
        for h in sorted(session.selected_renditions):
            rel = f"{h}.m3u8"
            if rel not in existing_video_rels:
                _add(rel, rel, "video")

        # Trailer (single MP4 preview clip — stays as MP4)
        if "trailer.mp4" not in existing_video_rels:
            _add("trailer.mp4", "trailer.mp4", "video")

        # All HLS .ts segments (names not known to server ahead of time)
        existing_video_rels = {rel for _, rel in files_video}
        ts_count = 0
        for ts in sorted(temp.glob("seg_*.ts")):
            if ts.name not in existing_video_rels:
                files_video.append((ts, ts.name))
                ts_count += 1
        if ts_count:
            self.log_line.emit(f"+ {ts_count} HLS сегментов (.ts)")

        # Screenshots: expected_files may only list a placeholder (screens/1.webp).
        # Always upload ALL screenshots from screens/ directory.
        existing_image_rels = {rel for _, rel in files_image}
        screens_dir = temp / "screens"
        screens_count = 0
        if screens_dir.exists():
            for s in sorted(screens_dir.glob("*.webp")):
                rel = f"screens/{s.name}"
                if rel not in existing_image_rels:
                    files_image.append((s, rel))
                    screens_count += 1
        if screens_count:
            self.log_line.emit(f"+ {screens_count} скриншотов (сверх expected_files)")

        # Poster: if not already in files_image and exists
        if session.poster_path and session.poster_path.exists():
            if "poster.webp" not in existing_image_rels:
                files_image.append((session.poster_path, "poster.webp"))

        # ---- Upload files ----------------------------------------------------
        self.stage_changed.emit("upload")

        total_bytes = (
            sum(f.stat().st_size for f, _ in files_video) +
            sum(f.stat().st_size for f, _ in files_image)
        )
        bytes_completed = [0]

        def _upload_batch(files: list[tuple[Path, str]], storage_info) -> bool:
            if not files or not storage_info:
                return True
            creds = cfg.get_server_creds(storage_info.id)
            uploader = get_uploader(storage_info, creds, mirror_root=cfg.mirror_dir)
            try:
                uploader.connect()
                base = storage_info.upload_path.rstrip("/")
                if storage_path and not base.endswith(storage_path):
                    remote_base = f"{base}/{storage_path}"
                else:
                    remote_base = base
                is_local = storage_info.backend.lower() == "local"
                dest_display = storage_info.upload_path if is_local else remote_base
                self.log_line.emit(f"Загрузка в: {dest_display}  [backend={storage_info.backend}]")
                uploader.makedirs(remote_base)
                created_dirs: set[str] = {remote_base}
                for local_path, rel in files:
                    if is_local:
                        remote = rel
                    else:
                        remote = f"{remote_base}/{rel}"
                        parent = remote.rsplit("/", 1)[0]
                        if parent not in created_dirs:
                            uploader.makedirs(parent)
                            created_dirs.add(parent)
                    fname = local_path.name
                    self.log_line.emit(f"→ {rel}  ({local_path.stat().st_size // 1024} КБ)")
                    self.file_started.emit(fname)
                    t0 = time.monotonic()
                    base_done = bytes_completed[0]

                    def _cb(sent: int, total: int, _t0=t0, _base=base_done, _fname=fname) -> None:
                        self.file_progress.emit(_fname, sent, total)
                        elapsed = time.monotonic() - _t0
                        if elapsed > 0.05:
                            self.upload_speed.emit(sent / elapsed)
                        if total_bytes > 0:
                            self.overall_progress.emit(_base + sent, total_bytes)

                    self._upload_with_retry(uploader, local_path, remote, fname, _cb)
                    bytes_completed[0] += local_path.stat().st_size
                    self.file_finished.emit(fname)
            finally:
                uploader.disconnect()
            return True

        try:
            _upload_batch(files_video, video_storage)
            _upload_batch(files_image, image_storage or video_storage)
        except UploadError as e:
            self.error.emit(f"Ошибка загрузки: {e}")
            return
        except Exception as e:
            self.error.emit(f"Неожиданная ошибка загрузки: {e}")
            return

        # ---- Complete upload -------------------------------------------------
        self.stage_changed.emit("complete")
        self.log_line.emit("Подтверждение загрузки...")

        renditions: list[RenditionInfo] = []
        assets: list[AssetInfo] = []

        # Master playlist asset
        assets.append(AssetInfo(kind="playlist", filename="playlist.m3u8", relative_path="playlist.m3u8"))

        for h in sorted(session.selected_renditions):
            pr = session.encode_results.get(h)
            # Size = sum of all .ts segments for this quality
            ts_size = sum(
                ts.stat().st_size for ts in temp.glob(f"seg_{h}_*.ts")
            )
            renditions.append(RenditionInfo(
                quality=str(h),
                format="hls",
                filename=f"{h}.m3u8",
                width=pr.width if pr else 0,
                height=pr.height if pr else h,
                size_bytes=ts_size or (pr.file_size if pr else 0),
                duration=int(pr.duration) if pr else 0,
                bitrate=pr.video_bitrate if pr else 0,
            ))
            # Per-rendition sub-playlist as asset
            assets.append(AssetInfo(
                kind="hls_stream",
                filename=f"{h}.m3u8",
                relative_path=f"{h}.m3u8",
            ))

        trailer_path = temp / "trailer.mp4"
        if trailer_path.exists():
            assets.append(AssetInfo(
                kind="trailer",
                filename="trailer.mp4",
                relative_path="trailer.mp4",
                size_bytes=trailer_path.stat().st_size,
            ))

        if session.poster_path and session.poster_path.exists():
            from uploader.ffmpeg.probe import run_ffprobe as probe_img
            try:
                pi = probe_img(str(session.poster_path))
                assets.append(AssetInfo(
                    kind="poster",
                    filename="poster.webp",
                    relative_path="poster.webp",
                    size_bytes=session.poster_path.stat().st_size,
                    width=pi.width,
                    height=pi.height,
                ))
            except Exception:
                assets.append(AssetInfo(
                    kind="poster",
                    filename="poster.webp",
                    relative_path="poster.webp",
                    size_bytes=session.poster_path.stat().st_size,
                ))

        screens_dir = temp / "screens"
        if screens_dir.exists():
            for i, s in enumerate(sorted(screens_dir.glob("*.webp")), start=1):
                assets.append(AssetInfo(
                    kind="screenshot",
                    filename=s.name,
                    relative_path=f"screens/{s.name}",
                    size_bytes=s.stat().st_size,
                    sort_order=i,
                ))

        try:
            complete_resp = self._api.complete_upload(
                video_resp.id,
                CompleteUploadRequest(
                    renditions=renditions,
                    assets=assets,
                    is_publish=cfg.auto_publish,
                    is_vertical=session.is_vertical,
                ),
            )
        except Exception as e:
            self.error.emit(f"Ошибка complete-upload: {e}")
            return

        if complete_resp.status == "upload_failed":
            missing = ", ".join(complete_resp.missing_files)
            self.all_finished.emit("upload_failed", f"Не хватает файлов: {missing}")
            return

        # ---- Verify ---------------------------------------------------------
        self.stage_changed.emit("verify")
        try:
            verify_resp = self._api.verify_files(video_resp.id)
        except Exception as e:
            self.error.emit(f"Ошибка verify-files: {e}")
            return

        session.final_status = verify_resp.status
        if verify_resp.status in ("ready", "published"):
            label = "опубликовано" if verify_resp.status == "published" else "готово к публикации"
            self.all_finished.emit(verify_resp.status, f"✓ Видео {label}")
        else:
            missing = ", ".join(verify_resp.missing_files)
            if missing:
                self.all_finished.emit(verify_resp.status, f"Статус: {verify_resp.status}. Отсутствуют: {missing}")
            else:
                self.all_finished.emit(verify_resp.status, f"Статус: {verify_resp.status}")

    def _upload_with_retry(self, uploader, local_path: Path, remote_path: str, label: str, progress_cb=None) -> None:
        for attempt in range(1, UPLOAD_RETRY_ATTEMPTS + 1):
            try:
                uploader.upload_file(local_path, remote_path, progress_cb=progress_cb)
                return
            except UploadError as e:
                if attempt >= UPLOAD_RETRY_ATTEMPTS:
                    raise
                delay = UPLOAD_RETRY_BASE_DELAY * (2 ** (attempt - 1))
                self.log_line.emit(f"Retry {attempt}/{UPLOAD_RETRY_ATTEMPTS} for {label}: {e}. Wait {delay}s")
                time.sleep(delay)


# ── Bulk upload worker (used by BulkPanel and EnrichmentPanel) ─────────────

def _load_encode_results(temp: Path) -> dict:
    """Read encode_results.json saved by BulkWorker after encoding."""
    path = temp / "encode_results.json"
    if not path.exists():
        return {}
    data = _json.loads(path.read_text(encoding="utf-8"))
    return {int(h): SimpleNamespace(**d) for h, d in data.items()}


class BulkUploadWorker(QThread):
    """
    Uploads and publishes a single bulk-encoded video.
    Reads all required info from BulkQueue DB + temp dir (encode_results.json).
    Poster used is taken from video.poster_path (the one the user selected).
    """

    progress         = Signal(str, float)   # stage, pct
    upload_speed     = Signal(float)        # bytes/sec
    # qint64: byte counts exceed 32-bit int for uploads larger than ~2 GB
    overall_progress = Signal("qint64", "qint64")     # bytes_done, bytes_total
    log_line         = Signal(str)
    video_published  = Signal(int)          # local queue video_id on success
    error            = Signal(int, str)     # local queue video_id, message

    def __init__(
        self,
        video_id: int,
        queue,           # BulkQueue — import lazily to avoid circular
        config: AppConfig,
        api: ApiClient,
        publish: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._video_id = video_id
        self._queue    = queue
        self._config   = config
        self._api      = api
        self._publish  = publish
        self.succeeded = False   # set to True in run() on success; readable after wait()

    def run(self) -> None:
        try:
            self._do_run()
        except Exception:
            log.exception("BulkUploadWorker: unhandled exception for video %s", self._video_id)
            self.error.emit(self._video_id, "Внутренняя ошибка — подробности в логе")

    def _do_run(self) -> None:
        from uploader.bulk.queue import VIDEO_STATUS_FAILED, VIDEO_STATUS_UPLOADING
        vid_id = self._video_id
        video  = self._queue.get_video(vid_id)
        if not video:
            self.error.emit(vid_id, "Видео не найдено в очереди")
            return

        if not video.temp_dir or not Path(video.temp_dir).exists():
            self.error.emit(vid_id, "Временная папка не найдена — перекодируйте видео")
            return

        actor = self._queue.get_actor_by_id(video.actor_id)
        api_actor_id: int | None = actor.api_actor_id if actor else None

        temp = Path(video.temp_dir)

        try:
            probe = run_ffprobe(video.file_path)
        except ProbeError as exc:
            self.error.emit(vid_id, f"ffprobe error: {exc}")
            return

        encode_results = _load_encode_results(temp)
        ext_id = video.external_id or ""

        # Use the user's chosen poster; fallback to auto-selected middle screenshot
        poster_path: Path | None = None
        if video.poster_path and Path(video.poster_path).exists():
            poster_path = Path(video.poster_path)
        else:
            screens_dir = temp / "screens"
            screens = sorted(screens_dir.glob("*.webp")) if screens_dir.exists() else []
            if screens:
                import shutil
                mid = screens[len(screens) // 2]
                poster_path = temp / "poster.webp"
                shutil.copy(mid, poster_path)
                self._queue.update_video(vid_id, poster_path=str(poster_path))

        self._queue.update_video(vid_id, status=VIDEO_STATUS_UPLOADING)
        self.progress.emit("upload", 0.0)

        ok = self._do_upload(
            vid_id        = vid_id,
            file_path     = video.file_path,
            probe         = probe,
            temp          = temp,
            ext_id        = ext_id,
            encode_results= encode_results,
            poster_path   = poster_path,
            api_actor_id  = api_actor_id,
            tag_ids       = video.tag_ids,
            category_ids  = video.category_ids,
            studio_ids    = video.studio_ids,
            translations  = video.translations,
            actor_ids     = video.actor_ids,
            is_vertical   = bool(video.is_vertical),
        )

        if ok:
            self.succeeded = True
            if self._publish:
                self.video_published.emit(vid_id)

    # ------------------------------------------------------------------ core upload

    def _do_upload(
        self,
        vid_id: int,
        file_path: str,
        probe,
        temp: Path,
        ext_id: str,
        encode_results: dict,
        poster_path: Path | None,
        api_actor_id: int | None,
        tag_ids: list[int],
        category_ids: list[int],
        translations: dict,
        actor_ids: list[int] | None = None,
        studio_ids: list[int] | None = None,
        is_vertical: bool = False,
    ) -> bool:
        from uploader.bulk.queue import VIDEO_STATUS_FAILED
        from uploader.ffmpeg.trailer import trailer_duration

        cfg = self._config
        renditions_set = set(cfg.default_renditions) | MANDATORY_RENDITIONS
        # Never upscale: keep only renditions the encode step actually produced
        # (those not larger than the source's short side).
        from uploader.ffmpeg.encoder import filter_renditions
        _short = probe.effective_width if is_vertical else probe.effective_height
        renditions_set = filter_renditions(renditions_set, _short)
        t_dur = trailer_duration(cfg.trailer)
        est_video, est_images = estimate_total(
            renditions_set, probe.duration, t_dur, cfg.screenshot_count,
        )

        req = VideoCreateRequest(
            external_id=ext_id,
            duration=int(probe.duration),
            video_storage_id=cfg.default_video_server_id,
            image_storage_id=cfg.default_image_server_id,
            tags=tag_ids,
            categories=category_ids,
            studios=studio_ids or [],
            actors=(
                ([api_actor_id] if api_actor_id is not None else [])
                + [a for a in (actor_ids or []) if a != api_actor_id]
            ),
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
        except ConflictError as exc:
            self.log_line.emit(f"Конфликт (id={exc.existing_id}) для {Path(file_path).name}")
            if exc.existing_id:
                self._queue.update_video(vid_id, api_video_id=exc.existing_id)
                return True
            self._fail(vid_id, f"ConflictError: {exc}")
            return False
        except Exception as exc:
            self._fail(vid_id, f"Ошибка создания записи: {exc}")
            return False

        api_video_id  = video_resp.id
        storage_path  = video_resp.storage_path.strip("/")
        video_storage = video_resp.video_storage
        image_storage = video_resp.image_storage
        expected      = video_resp.expected_files
        self._queue.update_video(vid_id, api_video_id=api_video_id)

        # API may omit image_storage — resolve from config if needed
        if image_storage is None and cfg.default_image_server_id:
            try:
                servers = self._api.get_storage_servers("image")
                image_storage = next(
                    (s for s in servers if s.id == cfg.default_image_server_id), None
                )
            except Exception as exc:
                self.log_line.emit(f"[warn] Could not resolve image server: {exc}")

        video_storage = _apply_upload_path_override(video_storage, cfg.default_video_server_upload_path)
        if image_storage is not None:
            image_storage = _apply_upload_path_override(image_storage, cfg.default_image_server_upload_path)

        self.log_line.emit(f"Video created: id={api_video_id}, video upload_path={video_storage.upload_path!r}")
        if image_storage:
            self.log_line.emit(f"Image server: id={image_storage.id}, upload_path={image_storage.upload_path!r}")
        else:
            self.log_line.emit("[warn] Image server not resolved — images will go to video server")

        files_video: list[tuple[Path, str]] = []
        files_image: list[tuple[Path, str]] = []

        def _add(local_name: str, rel: str, kind: str) -> None:
            local = temp / local_name
            if local.exists():
                (files_image if kind == "image" else files_video).append((local, rel))

        for fname in expected.video_storage:
            _add(fname, fname, "video")
        for fname in expected.image_storage:
            _add(fname, fname, "image")

        existing_v = {r for _, r in files_video}
        if "playlist.m3u8" not in existing_v:
            _add("playlist.m3u8", "playlist.m3u8", "video")
        for h in sorted(renditions_set):
            if f"{h}.m3u8" not in existing_v:
                _add(f"{h}.m3u8", f"{h}.m3u8", "video")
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
        if poster_path and poster_path.exists() and "poster.webp" not in existing_i:
            files_image.append((poster_path, "poster.webp"))

        total_files = max(len(files_video) + len(files_image), 1)
        total_bytes = (
            sum(f.stat().st_size for f, _ in files_video) +
            sum(f.stat().st_size for f, _ in files_image)
        )
        done = [0]
        bytes_completed = [0]

        def _upload_batch(files: list[tuple[Path, str]], storage_info) -> None:
            if not files or not storage_info:
                return
            creds    = cfg.get_server_creds(storage_info.id)
            uploader = get_uploader(storage_info, creds, mirror_root=cfg.mirror_dir)
            base     = storage_info.upload_path.rstrip("/")
            is_local = storage_info.backend.lower() == "local"
            if is_local:
                remote_base = base
            elif storage_path and not base.endswith(storage_path):
                remote_base = f"{base}/{storage_path}"
            else:
                remote_base = base
            uploader.connect()
            try:
                uploader.makedirs(remote_base)
                created_dirs: set[str] = {remote_base}
                for local_path, rel in files:
                    remote = rel if is_local else f"{remote_base}/{rel}"
                    parent = remote.rsplit("/", 1)[0] if "/" in remote else remote_base
                    if parent not in created_dirs:
                        uploader.makedirs(parent)
                        created_dirs.add(parent)
                    self.log_line.emit(f"→ {rel}")
                    t0 = time.monotonic()
                    base_done = bytes_completed[0]

                    def _cb(sent: int, total: int, _t0=t0, _base=base_done) -> None:
                        elapsed = time.monotonic() - _t0
                        if elapsed > 0.05:
                            self.upload_speed.emit(sent / elapsed)
                        if total_bytes > 0:
                            self.overall_progress.emit(_base + sent, total_bytes)
                        self.progress.emit("upload", (_base + sent) / max(total_bytes, 1))

                    self._upload_file(uploader, local_path, remote, _cb)
                    bytes_completed[0] += local_path.stat().st_size
                    done[0] += 1
                    self.progress.emit("upload", done[0] / total_files)
            finally:
                uploader.disconnect()

        try:
            _upload_batch(files_video, video_storage)
            _upload_batch(files_image, image_storage or video_storage)
        except (UploadError, Exception) as exc:
            self._fail(vid_id, f"Upload error: {exc}")
            return False

        rendition_list: list[RenditionInfo] = []
        assets: list[AssetInfo] = []
        assets.append(AssetInfo(kind="playlist", filename="playlist.m3u8", relative_path="playlist.m3u8"))

        for h in sorted(renditions_set):
            pr = encode_results.get(h)
            ts_size = sum(ts.stat().st_size for ts in temp.glob(f"seg_{h}_*.ts"))
            rendition_list.append(RenditionInfo(
                quality=str(h), format="hls", filename=f"{h}.m3u8",
                width=pr.width if pr else 0, height=pr.height if pr else h,
                size_bytes=ts_size or (getattr(pr, "file_size", 0) if pr else 0),
                duration=int(pr.duration) if pr else 0,
                bitrate=pr.video_bitrate if pr else 0,
            ))
            assets.append(AssetInfo(kind="hls_stream", filename=f"{h}.m3u8", relative_path=f"{h}.m3u8"))

        trailer_p = temp / "trailer.mp4"
        if trailer_p.exists():
            assets.append(AssetInfo(kind="trailer", filename="trailer.mp4",
                                    relative_path="trailer.mp4", size_bytes=trailer_p.stat().st_size))

        if poster_path and poster_path.exists():
            assets.append(AssetInfo(kind="poster", filename="poster.webp",
                                    relative_path="poster.webp", size_bytes=poster_path.stat().st_size))

        if screens_dir.exists():
            for i, s in enumerate(sorted(screens_dir.glob("*.webp")), start=1):
                assets.append(AssetInfo(kind="screenshot", filename=s.name,
                                        relative_path=f"screens/{s.name}",
                                        size_bytes=s.stat().st_size, sort_order=i))

        try:
            complete_resp = self._api.complete_upload(
                api_video_id,
                CompleteUploadRequest(renditions=rendition_list, assets=assets,
                                      is_publish=self._publish, is_vertical=is_vertical),
            )
        except Exception as exc:
            self._fail(vid_id, f"Complete-upload error: {exc}")
            return False

        # The server returns status="upload_failed" (HTTP 200) when files are missing —
        # don't treat that as success, or the video is silently left unpublished.
        if complete_resp.status == "upload_failed":
            missing = ", ".join(complete_resp.missing_files[:10]) or "?"
            self._fail(vid_id, f"Сервер: не хватает файлов: {missing}")
            return False

        try:
            verify_resp = self._api.verify_files(api_video_id)
        except Exception as exc:
            self.log_line.emit(f"Verify warning: {exc}")
        else:
            if verify_resp.status not in ("ready", "published") and verify_resp.missing_files:
                missing = ", ".join(verify_resp.missing_files[:10])
                self._fail(vid_id, f"Проверка файлов не пройдена: не хватает: {missing}")
                return False

        return True

    def _upload_file(self, uploader, local_path: Path, remote: str, progress_cb=None) -> None:
        for attempt in range(1, UPLOAD_RETRY_ATTEMPTS + 1):
            try:
                uploader.upload_file(local_path, remote, progress_cb=progress_cb)
                return
            except UploadError:
                if attempt >= UPLOAD_RETRY_ATTEMPTS:
                    raise
                time.sleep(UPLOAD_RETRY_BASE_DELAY * (2 ** (attempt - 1)))

    def _fail(self, vid_id: int, msg: str) -> None:
        log.error("BulkUploadWorker video %d failed: %s", vid_id, msg)
        from uploader.bulk.queue import VIDEO_STATUS_FAILED
        self._queue.update_video(vid_id, status=VIDEO_STATUS_FAILED, error=msg)
        self.error.emit(vid_id, msg)
