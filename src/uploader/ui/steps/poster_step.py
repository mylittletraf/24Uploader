from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, QObject, QRunnable, QThreadPool, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSlider,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from uploader.config import AppConfig
from uploader.ffmpeg.frame_capture import FrameCaptureError, capture_frame
from uploader.session import UploadSession
from uploader.ui.steps.base_step import WizardStep

log = logging.getLogger(__name__)

THUMB_SIZE = 160
FRAME_PREVIEW_W = 480
FRAME_PREVIEW_H = 270
FRAME_DEBOUNCE_MS = 400


class _CaptureSignals(QObject):
    done = Signal(str)   # path to captured temp file
    error = Signal(str)


class _CaptureTask(QRunnable):
    def __init__(self, source: str, time_sec: float, output: str) -> None:
        super().__init__()
        self.signals = _CaptureSignals()
        self._source = source
        self._time = time_sec
        self._output = output

    def run(self) -> None:
        try:
            capture_frame(self._source, self._time, self._output, width=FRAME_PREVIEW_W)
            self.signals.done.emit(self._output)
        except Exception as e:
            self.signals.error.emit(str(e))


class PosterStep(WizardStep):
    def __init__(self, session: UploadSession, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._session = session
        self._config = config
        self._frame_temp: str | None = None      # temp file for slider preview
        self._captured_frame: str | None = None  # last successfully captured preview
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(FRAME_DEBOUNCE_MS)
        self._debounce.timeout.connect(self._do_capture_preview)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QHBoxLayout(self)

        # Left: sources
        left = QVBoxLayout()
        left.addWidget(QLabel("<h2>Шаг 5 — Выбор обложки</h2>"))

        tabs = QTabWidget()

        # Tab 1: from screenshots
        screen_tab = QWidget()
        st_layout = QVBoxLayout(screen_tab)
        self._screen_list = QListWidget()
        self._screen_list.setViewMode(QListWidget.ViewMode.IconMode)
        self._screen_list.setIconSize(self._screen_list.iconSize().__class__(THUMB_SIZE, THUMB_SIZE // 2))
        self._screen_list.setGridSize(self._screen_list.iconSize().__class__(THUMB_SIZE + 10, THUMB_SIZE // 2 + 20))
        self._screen_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self._screen_list.currentItemChanged.connect(self._on_screen_selected)
        st_layout.addWidget(self._screen_list)
        tabs.addTab(screen_tab, "Из скриншотов")

        # Tab 2: arbitrary frame
        frame_tab = QWidget()
        ft_layout = QVBoxLayout(frame_tab)

        self._frame_slider = QSlider(Qt.Orientation.Horizontal)
        self._frame_slider.setRange(0, 1000)
        self._frame_slider.valueChanged.connect(self._on_slider_changed)
        ft_layout.addWidget(self._frame_slider)

        self._frame_time_label = QLabel("00:00")
        ft_layout.addWidget(self._frame_time_label)

        # Inline frame preview
        self._frame_inline_preview = QLabel("Переместите слайдер для предпросмотра")
        self._frame_inline_preview.setFixedSize(FRAME_PREVIEW_W, FRAME_PREVIEW_H)
        self._frame_inline_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._frame_inline_preview.setStyleSheet(
            "background: #111; border: 1px solid #444; color: #666;"
        )
        ft_layout.addWidget(self._frame_inline_preview, alignment=Qt.AlignmentFlag.AlignHCenter)

        self._frame_capture_status = QLabel("")
        ft_layout.addWidget(self._frame_capture_status)

        capture_btn = QPushButton("Использовать этот кадр как обложку")
        capture_btn.clicked.connect(self._on_capture_frame)
        ft_layout.addWidget(capture_btn)
        ft_layout.addStretch()
        tabs.addTab(frame_tab, "Произвольный кадр")

        # Tab 3: custom image
        custom_tab = QWidget()
        ct_layout = QVBoxLayout(custom_tab)
        self._custom_path_label = QLabel("Не выбрано")
        choose_btn = QPushButton("Выбрать изображение...")
        choose_btn.clicked.connect(self._on_choose_image)
        ct_layout.addWidget(choose_btn)
        ct_layout.addWidget(self._custom_path_label)
        ct_layout.addStretch()
        tabs.addTab(custom_tab, "Своя картинка")

        left.addWidget(tabs)
        layout.addLayout(left)

        # Right: large preview
        right = QVBoxLayout()
        right.addWidget(QLabel("<b>Предпросмотр обложки:</b>"))
        self._preview = QLabel("Не выбрано")
        self._preview.setFixedSize(320, 200)
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setStyleSheet("background: #111; border: 1px solid #333;")
        right.addWidget(self._preview)
        self._poster_status = QLabel("")
        right.addWidget(self._poster_status)
        right.addStretch()
        layout.addLayout(right)

    def _max_poster_size(self) -> tuple[int, int]:
        from uploader.constants import RENDITION_PRESETS
        renditions = self._session.selected_renditions
        if renditions:
            h = max(renditions)
            p = RENDITION_PRESETS.get(h)
            if p:
                return p.width, p.height
        return 1280, 720

    def on_enter(self) -> None:
        self._load_screenshots()
        if self._session.probe_result:
            dur = int(self._session.probe_result.duration)
            self._frame_slider.setRange(0, max(1, dur))

    def _load_screenshots(self) -> None:
        self._screen_list.clear()
        temp = self._session.temp_dir
        if not temp:
            return
        screens_dir = temp / "screens"
        if not screens_dir.exists():
            return
        for path in sorted(screens_dir.glob("*.webp")):
            item = QListWidgetItem(path.stem)
            px = QPixmap(str(path))
            if not px.isNull():
                from PySide6.QtGui import QIcon
                item.setIcon(QIcon(px.scaled(THUMB_SIZE, THUMB_SIZE // 2, Qt.AspectRatioMode.KeepAspectRatio)))
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            self._screen_list.addItem(item)

    def _on_screen_selected(self, item: QListWidgetItem | None) -> None:
        if not item:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        self._set_poster_from(path)

    def _on_slider_changed(self, value: int) -> None:
        mins, secs = divmod(value, 60)
        self._frame_time_label.setText(f"{mins:02d}:{secs:02d}")
        # Restart debounce timer — capture preview after user stops dragging
        if self._session.source_path:
            self._frame_capture_status.setText("...")
            self._debounce.start()

    def _do_capture_preview(self) -> None:
        if not self._session.source_path:
            return
        # Reuse fixed temp file path (overwritten each time)
        if not self._frame_temp:
            self._frame_temp = tempfile.mktemp(suffix=".png")
        t = float(self._frame_slider.value())
        task = _CaptureTask(self._session.source_path, t, self._frame_temp)
        task.signals.done.connect(self._on_preview_ready)
        task.signals.error.connect(self._on_preview_error)
        from uploader.utils.qt_guard import retain
        retain(self, task)
        QThreadPool.globalInstance().start(task)

    def _on_preview_ready(self, path: str) -> None:
        px = QPixmap(path)
        if not px.isNull():
            self._frame_inline_preview.setPixmap(
                px.scaled(
                    FRAME_PREVIEW_W, FRAME_PREVIEW_H,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            self._captured_frame = path
            self._frame_capture_status.setText("")

    def _on_preview_error(self, msg: str) -> None:
        self._frame_capture_status.setText(f"⚠ {msg[:60]}")

    def _on_capture_frame(self) -> None:
        if not self._session.source_path or not self._session.temp_dir:
            return
        # Always capture at full poster resolution (inline preview is only 480px)
        w, _ = self._max_poster_size()
        t = float(self._frame_slider.value())
        tmp = tempfile.mktemp(suffix=".png")
        try:
            capture_frame(self._session.source_path, t, tmp, width=w)
        except FrameCaptureError as e:
            self._poster_status.setText(f"Ошибка: {e}")
            return
        self._poster_status.setText("Конвертация...")
        self._convert_and_set(tmp)

    def _on_choose_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите изображение", "",
            "Images (*.jpg *.jpeg *.png *.webp *.bmp)"
        )
        if path:
            self._custom_path_label.setText(path)
            self._convert_and_set(path)

    def _convert_and_set(self, src: str) -> None:
        temp = self._session.temp_dir
        if not temp:
            return
        dest = temp / "poster.webp"
        try:
            from uploader.bulk.image_uploader import _open_source
            img = _open_source(src)
            img.save(str(dest), "WEBP", quality=100)
            self._session.poster_path = dest
            self._show_preview(str(dest))
            self._poster_status.setText(f"✓ poster.webp создан ({img.width}×{img.height})")
        except Exception as e:
            self._poster_status.setText(f"Ошибка конвертации: {e}")

    def _set_poster_from(self, src_path: str) -> None:
        temp = self._session.temp_dir
        if not temp:
            return
        dest = temp / "poster.webp"
        try:
            from uploader.bulk.image_uploader import _open_source
            img = _open_source(src_path)
            img.save(str(dest), "WEBP", quality=100)
            self._session.poster_path = dest
            self._show_preview(str(dest))
            self._poster_status.setText(f"✓ Обложка выбрана ({img.width}×{img.height})")
        except Exception as e:
            self._poster_status.setText(f"Ошибка: {e}")

    def _show_preview(self, path: str) -> None:
        px = QPixmap(path)
        if not px.isNull():
            self._preview.setPixmap(
                px.scaled(320, 200, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            )

    def is_complete(self) -> bool:
        return bool(self._session.poster_path and self._session.poster_path.exists())
