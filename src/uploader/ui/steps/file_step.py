from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QPixmap
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from uploader.config import AppConfig
from uploader.draft import apply_draft, load_draft
from uploader.ffmpeg.frame_capture import capture_frame
from uploader.ffmpeg.probe import ProbeResult
from uploader.session import UploadSession
from uploader.ui.steps.base_step import WizardStep
from uploader.workers.probe_worker import ProbeWorker

log = logging.getLogger(__name__)

PREVIEW_W = 320
PREVIEW_H = 180


class FileStep(WizardStep):
    def __init__(self, session: UploadSession, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._session = session
        self._config = config
        self._worker: ProbeWorker | None = None
        self._build_ui()
        self.setAcceptDrops(True)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        title = QLabel("<h2>Шаг 1 — Выбор файла</h2>")
        layout.addWidget(title)

        # Drop zone
        self._drop_zone = QLabel("Перетащите видеофайл сюда\nили")
        self._drop_zone.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._drop_zone.setMinimumHeight(80)
        self._drop_zone.setStyleSheet(
            "border: 2px dashed #555; background: #1e1e1e; border-radius: 6px;"
        )
        layout.addWidget(self._drop_zone)

        btn_row = QHBoxLayout()
        self._choose_btn = QPushButton("Выбрать файл...")
        self._choose_btn.clicked.connect(self._on_choose)
        btn_row.addWidget(self._choose_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        # File path label
        self._path_label = QLabel("<i>Файл не выбран</i>")
        self._path_label.setWordWrap(True)
        layout.addWidget(self._path_label)

        # Status
        self._status_label = QLabel("")
        layout.addWidget(self._status_label)

        # Main content: preview + probe panel
        content = QHBoxLayout()

        # Preview
        self._preview = QLabel()
        self._preview.setFixedSize(PREVIEW_W, PREVIEW_H)
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setStyleSheet("background: #111; border: 1px solid #333;")
        self._preview.setText("Нет превью")
        content.addWidget(self._preview)

        # Probe panel
        probe_frame = QFrame()
        probe_frame.setFrameShape(QFrame.Shape.StyledPanel)
        probe_layout = QFormLayout(probe_frame)
        probe_layout.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        def _lbl() -> QLabel:
            l = QLabel("—")
            return l

        self._lbl_container = _lbl()
        self._lbl_duration = _lbl()
        self._lbl_resolution = _lbl()
        self._lbl_fps = _lbl()
        self._lbl_vcodec = _lbl()
        self._lbl_vbitrate = _lbl()
        self._lbl_acodec = _lbl()
        self._lbl_achannels = _lbl()
        self._lbl_abitrate = _lbl()

        probe_layout.addRow("Контейнер:", self._lbl_container)
        probe_layout.addRow("Длительность:", self._lbl_duration)
        probe_layout.addRow("Разрешение:", self._lbl_resolution)
        probe_layout.addRow("FPS:", self._lbl_fps)
        probe_layout.addRow("Видео-кодек:", self._lbl_vcodec)
        probe_layout.addRow("Видео-битрейт:", self._lbl_vbitrate)
        probe_layout.addRow("Аудио-кодек:", self._lbl_acodec)
        probe_layout.addRow("Аудио-каналы:", self._lbl_achannels)
        probe_layout.addRow("Аудио-битрейт:", self._lbl_abitrate)

        content.addWidget(probe_frame)
        layout.addLayout(content)
        layout.addStretch()

    # ------------------------------------------------------------------ drag-drop

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        if urls:
            self._load_file(urls[0].toLocalFile())

    # ------------------------------------------------------------------ actions

    def _on_choose(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите видеофайл", "",
            "Video files (*.mp4 *.mkv *.avi *.mov *.ts *.mts *.m2ts *.webm *.flv);;All files (*)"
        )
        if path:
            self._load_file(path)

    def _load_file(self, path: str) -> None:
        self._path_label.setText(path)
        self._status_label.setText("Анализ файла...")
        self._session.source_path = path

        if self._worker is not None:
            try:
                if self._worker.isRunning():
                    self._worker.terminate()
                    self._worker.wait(2000)
            except RuntimeError:
                pass  # C++ object already deleted
            self._worker = None

        self._worker = ProbeWorker(path, parent=self)
        self._worker.finished.connect(self._on_probe_done)
        self._worker.error.connect(self._on_probe_error)
        self._worker.progress.connect(self._status_label.setText)
        self._worker.finished.connect(self._on_worker_finished)
        self._worker.start()

    def _on_worker_finished(self, _=None) -> None:
        # Called after _on_probe_done (connection order) — safe to release the worker
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None

    def _on_probe_done(self, result: ProbeResult) -> None:
        self._session.probe_result = result
        self._session.external_id = self._worker.external_id if self._worker else ""
        self._status_label.setText("Анализ завершён")
        self._fill_probe_labels(result)
        self._apply_rendition_defaults(result)
        self._capture_preview()
        self._check_draft()

    def _apply_rendition_defaults(self, probe: ProbeResult) -> None:
        from uploader.constants import MANDATORY_RENDITIONS
        defaults = set(self._config.default_renditions)
        # Filter out resolutions higher than the source to avoid upscaling
        self._session.selected_renditions = (
            {h for h in defaults if h <= probe.height} | MANDATORY_RENDITIONS
        )

    def _on_probe_error(self, msg: str) -> None:
        self._status_label.setText(f"Ошибка: {msg}")

    def _fill_probe_labels(self, r: ProbeResult) -> None:
        def dur_fmt(sec: float) -> str:
            m, s = divmod(int(sec), 60)
            h, m = divmod(m, 60)
            return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

        self._lbl_container.setText(r.container)
        self._lbl_duration.setText(dur_fmt(r.duration))
        self._lbl_resolution.setText(f"{r.width}×{r.height}")
        self._lbl_fps.setText(f"{r.fps:.2f}")
        self._lbl_vcodec.setText(r.video_codec)
        self._lbl_vbitrate.setText(f"{r.video_bitrate // 1000} kbps" if r.video_bitrate else "—")
        self._lbl_acodec.setText(r.audio_codec or "—")
        self._lbl_achannels.setText(str(r.audio_channels) if r.audio_channels else "—")
        self._lbl_abitrate.setText(f"{r.audio_bitrate // 1000} kbps" if r.audio_bitrate else "—")

    def _capture_preview(self) -> None:
        if not self._session.source_path or not self._session.probe_result:
            return
        import tempfile, os
        tmp = tempfile.mktemp(suffix=".png")
        try:
            capture_frame(self._session.source_path, 1.0, tmp, width=PREVIEW_W)
            px = QPixmap(tmp)
            if not px.isNull():
                self._preview.setPixmap(
                    px.scaled(PREVIEW_W, PREVIEW_H,
                               Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
                )
        except Exception:
            pass
        finally:
            try:
                os.unlink(tmp)
            except Exception:
                pass

    def _check_draft(self) -> None:
        ext_id = self._session.external_id
        if not ext_id:
            return
        draft = load_draft(ext_id)
        if not draft:
            return
        from datetime import datetime, timezone
        saved_at = draft.get("saved_at", "")
        try:
            dt = datetime.fromisoformat(saved_at)
            age = (datetime.now(timezone.utc) - dt).total_seconds()
            age_str = f"{int(age // 3600)}ч {int((age % 3600) // 60)}мин назад"
        except Exception:
            age_str = ""

        from PySide6.QtWidgets import QMessageBox
        msg = QMessageBox(self)
        msg.setWindowTitle("Незавершённый прогон")
        msg.setText(
            f"Найден сохранённый черновик для этого файла{' (' + age_str + ')' if age_str else ''}.\n"
            "Восстановить данные (метаданные, теги, категории, актёров, серверы)?"
        )
        msg.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        msg.setDefaultButton(QMessageBox.StandardButton.Yes)
        if msg.exec() == QMessageBox.StandardButton.Yes:
            apply_draft(draft, self._session)
            self._status_label.setText("Черновик восстановлен")

    def is_complete(self) -> bool:
        return bool(self._session.source_path and self._session.probe_result)
