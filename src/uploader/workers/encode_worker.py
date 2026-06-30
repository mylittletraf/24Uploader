from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from uploader.config import AppConfig
from uploader.ffmpeg.encoder import build_rendition_cmd
from uploader.ffmpeg.frame_capture import FrameCaptureError, capture_frame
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
from uploader.session import UploadSession

log = logging.getLogger(__name__)

STAGES = ["renditions", "hls", "trailer", "screenshots"]


class EncodeWorker(QThread):
    stage_started = Signal(str)          # stage name
    stage_progress = Signal(str, float)  # stage name, 0.0-1.0
    stage_finished = Signal(str)
    all_finished = Signal(object)        # encode_results: {height: ProbeResult, ...}
    error = Signal(str, str)             # stage, message
    log_line = Signal(str)

    def __init__(self, session: UploadSession, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._session = session
        self._config = config
        self._pool: EncodePool | None = None
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        if self._pool:
            self._pool.cancel_all()

    def run(self) -> None:
        try:
            self._run()
        except Exception:
            log.exception("EncodeWorker: unhandled exception")
            self.error.emit("init", "Внутренняя ошибка кодировщика — подробности в логе")

    def _run(self) -> None:
        session = self._session
        cfg = self._config
        temp = session.temp_dir
        if not temp or not temp.exists():
            self.error.emit("init", f"Рабочая папка не найдена: {temp}\nОткройте настройки и проверьте путь к Temp-папке.")
            return

        wm = cfg.watermark if cfg.watermark.enabled else None
        probe: ProbeResult = session.probe_result
        duration = probe.duration
        is_vertical = session.is_vertical
        crop = session.crop_filter

        self._pool = EncodePool(max_workers=cfg.max_concurrent_encodes)
        encode_results: dict = {}

        # ---- Stage: renditions ------------------------------------------------
        # Wipe encode outputs left over from a previous (possibly crashed) session
        # so a partial/corrupt rendition can never be reused by this run. Source,
        # screenshots and poster the user already picked are left untouched.
        clean_encode_artifacts(temp)

        self.stage_started.emit("renditions")
        jobs: list[EncodeJob] = []
        for height in sorted(session.selected_renditions):
            out = str(temp / f"{height}.mp4")
            cmd = build_rendition_cmd(
                input_path=session.source_path,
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
            self._pool.run_jobs(jobs, progress_cb=self._progress_cb)
        except EncodeError as e:
            if not self._cancelled:
                self.error.emit("renditions", str(e))
            return

        if self._cancelled:
            return

        # Probe output files to get actual metadata
        for height in session.selected_renditions:
            out = str(temp / f"{height}.mp4")
            try:
                encode_results[height] = run_ffprobe(out)
            except ProbeError as e:
                self.log_line.emit(f"Warning: cannot probe {height}.mp4: {e}")

        self.stage_finished.emit("renditions")

        # ---- Stage: HLS (per-rendition ABR) ------------------------------------
        self.stage_started.emit("hls")
        import subprocess

        heights = sorted(session.selected_renditions)
        for i, h in enumerate(heights):
            if self._cancelled:
                return
            # Use only filenames (no dir) so ffmpeg writes relative paths inside .m3u8.
            # cwd=temp makes ffmpeg create all files in the temp directory.
            mp4_path = str(temp / f"{h}.mp4")   # input: absolute path needed
            m3u8_path = f"{h}.m3u8"             # output: relative to cwd
            seg_pattern = f"seg_{h}_%03d.ts"    # segments: relative to cwd
            hls_cmd = build_rendition_hls_cmd(mp4_path, m3u8_path, seg_pattern)
            result = subprocess.run(hls_cmd, capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", cwd=str(temp))
            if result.returncode != 0 and not self._cancelled:
                log.error("HLS %sp ffmpeg failed (full stderr):\n%s", h, result.stderr)
                self.error.emit("hls", f"HLS {h}p failed:\n{result.stderr[-1500:]}")
                return
            self.log_line.emit(f"HLS {h}p готов")
            self.stage_progress.emit("hls", (i + 1) / len(heights))

            # Remove intermediate MP4 — not needed after HLS conversion
            mp4 = temp / f"{h}.mp4"
            if mp4.exists():
                mp4.unlink()

        master = build_master_playlist(heights)
        (temp / "playlist.m3u8").write_text(master, encoding="utf-8")
        self.log_line.emit("Мастер-плейлист создан")

        self.stage_finished.emit("hls")

        if self._cancelled:
            return

        # ---- Stage: trailer ---------------------------------------------------
        self.stage_started.emit("trailer")
        starts = compute_segment_starts(duration, cfg.trailer)
        seg_jobs: list[EncodeJob] = []
        seg_paths: list[str] = []

        for i, start in enumerate(starts):
            seg_out = str(temp / f"seg_trailer_{i}.mp4")
            seg_paths.append(seg_out)
            seg_cmd = build_segment_cmd(
                input_path=session.source_path,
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
            seg_jobs.append(EncodeJob(
                label=f"trailer_seg_{i}",
                cmd=seg_cmd,
                duration_sec=cfg.trailer.segment_seconds,
            ))

        try:
            self._pool.run_jobs(seg_jobs, progress_cb=self._progress_cb)
        except EncodeError as e:
            if not self._cancelled:
                self.error.emit("trailer", str(e))
            return

        if self._cancelled:
            return

        # Concat segments
        list_txt = temp / "trailer_list.txt"
        list_txt.write_text(build_concat_list(seg_paths))
        concat_cmd = build_concat_cmd(str(list_txt), str(temp / "trailer.mp4"))
        result = subprocess.run(concat_cmd, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace")
        if result.returncode != 0 and not self._cancelled:
            self.error.emit("trailer", f"Concat failed:\n{result.stderr[-500:]}")
            return
        self.stage_progress.emit("trailer", 1.0)
        self.stage_finished.emit("trailer")

        if self._cancelled:
            return

        # ---- Stage: screenshots -----------------------------------------------
        self.stage_started.emit("screenshots")
        screens_dir = temp / "screens"
        screens_dir.mkdir(exist_ok=True)
        max_h = max(session.selected_renditions, default=720)
        from uploader.constants import RENDITION_PRESETS
        if is_vertical:
            max_w = max_h
        else:
            max_w = RENDITION_PRESETS[max_h].width if max_h in RENDITION_PRESETS else 1280
        screen_jobs_raw = build_screenshots_cmd(
            input_path=session.source_path,
            output_dir=str(screens_dir),
            count=cfg.screenshot_count,
            duration=duration,
            width=max_w,
            crop=crop,
        )
        screen_jobs = [EncodeJob(label=lbl, cmd=cmd, duration_sec=1.0) for lbl, cmd in screen_jobs_raw]

        try:
            self._pool.run_jobs(screen_jobs, progress_cb=self._progress_cb)
        except EncodeError as e:
            if not self._cancelled:
                self.error.emit("screenshots", str(e))
            return

        if self._cancelled:
            return

        self.stage_finished.emit("screenshots")
        self.all_finished.emit(encode_results)

    def _progress_cb(self, label: str, fraction: float) -> None:
        stage = "renditions"
        if label.startswith("trailer"):
            stage = "trailer"
        elif label.startswith("screen"):
            stage = "screenshots"
        self.stage_progress.emit(stage, fraction)
        self.log_line.emit(f"[{label}] {fraction * 100:.1f}%")
