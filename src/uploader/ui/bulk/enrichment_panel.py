from __future__ import annotations

import logging
import re
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, QObject, QRunnable, QSize, QThread, QThreadPool, QTimer, Signal

_AUTOSAVE_INTERVAL_MS = 30_000  # save unsaved text every 30 seconds
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from uploader.api.client import ApiClient
from uploader.bulk.queue import BulkQueue, BulkVideo
from uploader.config import AppConfig
from uploader.constants import BULK_NO_ACTOR_NAME
from uploader.ui.widgets.actor_attr_widget import ATTR_FIELDS, AttrLoader, AttrPicker
from uploader.ui.widgets.multiselect_widget import SearchableMultiSelect
from uploader.utils.slugify import slugify

log = logging.getLogger(__name__)

_TLD_RE = re.compile(r'\.(com|net|org|xxx|tv|pro|club|me|biz|info|adult)\b', re.I)
_NON_ALNUM = re.compile(r'[^a-z0-9а-яё]')


def _norm(s: str) -> str:
    """Normalise a string for studio matching: lowercase, strip TLDs, keep only alphanumeric."""
    s = s.lower()
    s = _TLD_RE.sub('', s)
    return _NON_ALNUM.sub('', s)

_THUMB_W = 200
_THUMB_H = 112   # 16:9
_PREVIEW_W = 480
_PREVIEW_H = 270

_VIDEO_PREVIEW_W = 720
_VIDEO_PREVIEW_H = 405   # 16:9
# Responsive preview bounds — the 16:9 frame stretches to the panel width within these.
_VIDEO_PREVIEW_MIN_W = 320
_VIDEO_PREVIEW_MAX_W = 1600


# ── Async frame capture helpers ─────────────────────────────────────────────

class _CaptureSignals(QObject):
    done  = Signal(str)
    error = Signal(str)


class _CaptureTask(QRunnable):
    def __init__(self, source: str, time_sec: float, output: str, width: int = _PREVIEW_W) -> None:
        super().__init__()
        self.signals = _CaptureSignals()
        self._source = source
        self._time   = time_sec
        self._output = output
        self._width  = width

    def run(self) -> None:
        try:
            from uploader.ffmpeg.frame_capture import capture_frame
            capture_frame(self._source, self._time, self._output, width=self._width)
            self.signals.done.emit(self._output)
        except Exception as e:
            self.signals.error.emit(str(e))


class _CropDetectTask(QRunnable):
    def __init__(self, path: str) -> None:
        super().__init__()
        self.signals = _CaptureSignals()  # reuse done/error Signal pair
        self._path = path

    def run(self) -> None:
        try:
            from uploader.ffmpeg.crop import detect_crop
            self.signals.done.emit(detect_crop(self._path) or "")
        except Exception as exc:
            self.signals.error.emit(str(exc))


def _fmt_bytes(b: int) -> str:
    if b >= 1_073_741_824:
        return f"{b / 1_073_741_824:.1f} ГБ"
    return f"{b / 1_048_576:.0f} МБ"


class _ProbeSignals(QObject):
    done = Signal(object)  # ProbeResult | None


class _ProbeTask(QRunnable):
    def __init__(self, path: str, token: int) -> None:
        super().__init__()
        self.signals = _ProbeSignals()
        self._path = path
        self.token = token

    def run(self) -> None:
        try:
            from uploader.ffmpeg.probe import run_ffprobe
            self.signals.done.emit(run_ffprobe(self._path))
        except Exception:
            self.signals.done.emit(None)


# ── Poster picker dialog ─────────────────────────────────────────────────────

class PosterPickerDialog(QDialog):
    """
    Three-tab poster picker:
      • Screenshots — thumbnail grid of existing screens/*.webp
      • Frame       — slider + live ffmpeg preview, then capture at full res
      • Custom      — pick any image file, auto-converted to poster.webp
    """

    def __init__(
        self,
        video_path: str,
        temp_dir: Path,
        duration: float,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Выбрать обложку")
        self.setMinimumSize(640, 480)
        self._video_path = video_path
        self._temp_dir   = temp_dir
        self._duration   = max(duration, 1.0)
        self._result_path: Path | None = None

        self._frame_temp: str | None = None
        self._tasks: set = set()  # retain capture runnables until their signal fires
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(400)
        self._debounce.timeout.connect(self._do_capture_preview)

        self._build_ui()
        self._load_screenshots()

    # ── property ────────────────────────────────────────────────────────────

    @property
    def result_path(self) -> Path | None:
        return self._result_path

    # ── build ────────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        tabs = QTabWidget()

        # ── Tab 1: Screenshots ──────────────────────────────────────────────
        screen_tab = QWidget()
        sl = QVBoxLayout(screen_tab)
        self._screen_list = QListWidget()
        self._screen_list.setViewMode(QListWidget.ViewMode.IconMode)
        self._screen_list.setIconSize(self._screen_list.iconSize().__class__(_THUMB_W, _THUMB_H))
        self._screen_list.setGridSize(self._screen_list.iconSize().__class__(_THUMB_W + 8, _THUMB_H + 24))
        self._screen_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self._screen_list.itemDoubleClicked.connect(self._on_screen_dbl)
        sl.addWidget(QLabel("Двойной клик — выбрать скриншот как обложку"))
        sl.addWidget(self._screen_list)
        tabs.addTab(screen_tab, "Скриншоты")

        # ── Tab 2: Frame slider ─────────────────────────────────────────────
        frame_tab = QWidget()
        fl = QVBoxLayout(frame_tab)
        fl.addWidget(QLabel("Перетащите слайдер, затем нажмите «Использовать кадр»"))

        self._slider = QSlider(Qt.Orientation.Horizontal)
        self._slider.setRange(0, int(self._duration))
        self._slider.valueChanged.connect(self._on_slider)
        fl.addWidget(self._slider)

        self._time_lbl = QLabel("00:00")
        fl.addWidget(self._time_lbl)

        self._frame_preview = QLabel("Переместите слайдер для предпросмотра")
        self._frame_preview.setFixedSize(_PREVIEW_W, _PREVIEW_H)
        self._frame_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._frame_preview.setStyleSheet("background:#111; border:1px solid #444; color:#666;")
        fl.addWidget(self._frame_preview, alignment=Qt.AlignmentFlag.AlignHCenter)

        self._frame_status = QLabel("")
        fl.addWidget(self._frame_status)

        use_btn = QPushButton("Использовать кадр как обложку")
        use_btn.clicked.connect(self._on_use_frame)
        fl.addWidget(use_btn)
        fl.addStretch()
        tabs.addTab(frame_tab, "Произвольный кадр")

        # ── Tab 3: Custom image ─────────────────────────────────────────────
        custom_tab = QWidget()
        cl = QVBoxLayout(custom_tab)
        cl.addWidget(QLabel("Выберите любое изображение — оно будет конвертировано в poster.webp"))
        self._custom_path_lbl = QLabel("Не выбрано")
        choose_btn = QPushButton("Выбрать изображение...")
        choose_btn.clicked.connect(self._on_choose_image)
        cl.addWidget(choose_btn)
        cl.addWidget(self._custom_path_lbl)
        cl.addStretch()
        tabs.addTab(custom_tab, "Своя картинка")

        root.addWidget(tabs)

        # ── Preview + status ────────────────────────────────────────────────
        bottom = QHBoxLayout()
        self._big_preview = QLabel("Обложка не выбрана")
        self._big_preview.setFixedSize(320, 180)
        self._big_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._big_preview.setStyleSheet("background:#111; border:1px solid #333; color:#666;")
        bottom.addWidget(self._big_preview)

        right_col = QVBoxLayout()
        self._status_lbl = QLabel("")
        right_col.addWidget(self._status_lbl)
        right_col.addStretch()
        bottom.addLayout(right_col)
        root.addLayout(bottom)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    # ── Screenshots ──────────────────────────────────────────────────────────

    def _load_screenshots(self) -> None:
        screens_dir = self._temp_dir / "screens"
        if not screens_dir.exists():
            return
        for path in sorted(screens_dir.glob("*.webp")):
            px = QPixmap(str(path))
            item = QListWidgetItem(path.stem)
            if not px.isNull():
                item.setIcon(QIcon(px.scaled(_THUMB_W, _THUMB_H, Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation)))
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            self._screen_list.addItem(item)

    def _on_screen_dbl(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        self._write_poster_from(path)

    # ── Frame slider ─────────────────────────────────────────────────────────

    def _on_slider(self, value: int) -> None:
        m, s = divmod(value, 60)
        self._time_lbl.setText(f"{m:02d}:{s:02d}")
        self._frame_status.setText("...")
        self._debounce.start()

    def _do_capture_preview(self) -> None:
        if not self._frame_temp:
            self._frame_temp = tempfile.mktemp(suffix=".png")
        t = float(self._slider.value())
        task = _CaptureTask(self._video_path, t, self._frame_temp, width=_PREVIEW_W)
        task.signals.done.connect(self._on_preview_ready)
        task.signals.error.connect(lambda msg: self._frame_status.setText(f"⚠ {msg[:60]}"))
        self._retain(task)
        QThreadPool.globalInstance().start(task)

    def _retain(self, task) -> None:
        self._tasks.add(task)
        for _name in ("done", "error"):
            s = getattr(task.signals, _name, None)
            if s is not None:
                s.connect(lambda *_a, _t=task: self._tasks.discard(_t))

    def _on_preview_ready(self, path: str) -> None:
        px = QPixmap(path)
        if not px.isNull():
            self._frame_preview.setPixmap(
                px.scaled(_PREVIEW_W, _PREVIEW_H, Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
            )
        self._frame_status.setText("")

    def _on_use_frame(self) -> None:
        tmp = tempfile.mktemp(suffix=".png")
        self._frame_status.setText("Захват кадра...")
        task = _CaptureTask(self._video_path, float(self._slider.value()), tmp, width=None)
        task.signals.done.connect(lambda p: self._write_poster_from(p))
        task.signals.error.connect(lambda msg: self._frame_status.setText(f"Ошибка: {msg}"))
        self._retain(task)
        QThreadPool.globalInstance().start(task)

    # ── Custom image ─────────────────────────────────────────────────────────

    def _on_choose_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Выбрать изображение", "",
            "Images (*.jpg *.jpeg *.png *.webp *.bmp)"
        )
        if path:
            self._custom_path_lbl.setText(Path(path).name)
            self._write_poster_from(path)

    # ── Common ───────────────────────────────────────────────────────────────

    def _write_poster_from(self, src: str) -> None:
        dest = self._temp_dir / "poster.webp"
        try:
            from uploader.bulk.image_uploader import _open_source
            img = _open_source(src)
            img.save(str(dest), "WEBP", quality=100)
            self._result_path = dest
            px = QPixmap(str(dest))
            if not px.isNull():
                self._big_preview.setPixmap(
                    px.scaled(320, 180, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
                )
            self._status_lbl.setText(f"✓ {Path(src).name} → poster.webp")
        except Exception as e:
            self._status_lbl.setText(f"Ошибка: {e}")

class _LocalVideoPreview(QWidget):
    """
    VLC-based video preview (hardware-accelerated via DXVA2/D3D11 on Windows).
    VLC renders directly into a native HWND — zero Qt CPU overhead during playback.
    Falls back to a static poster label if python-vlc is unavailable.
    """

    _VLC_AVAILABLE: bool | None = None  # cached import result
    _saved_speed: int = 1               # persists across video switches

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._file_path: str = ""
        self._current_poster: str | None = None
        self._vlc_instance = None
        self._player = None
        self._seeking = False
        self._muted = False
        self._poll_timer = None
        self._build()
        self._init_vlc()

    # ------------------------------------------------------------------ build

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(3)

        from PySide6.QtWidgets import QSizePolicy, QStackedWidget
        self._stack = QStackedWidget()
        # Responsive 16:9: fill the width (Expanding) within [min, max]; only the HEIGHT
        # is driven from the actual width in resizeEvent. Crucially we never pin a fixed
        # WIDTH — that would raise the minimum width and stop the panel shrinking when the
        # central splitter is dragged narrower. Pages auto-fill the stack.
        self._stack.setMinimumWidth(_VIDEO_PREVIEW_MIN_W)
        self._stack.setMaximumWidth(_VIDEO_PREVIEW_MAX_W)
        self._stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._stack.setFixedHeight(round(_VIDEO_PREVIEW_MIN_W * 9 / 16))
        self._poster_px: QPixmap | None = None
        self._poster_target: tuple[int, int] = (
            _VIDEO_PREVIEW_MIN_W, round(_VIDEO_PREVIEW_MIN_W * 9 / 16)
        )

        # Index 0 — poster / placeholder (shown when not playing)
        self._poster_lbl = QLabel("нет обложки")
        self._poster_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._poster_lbl.setStyleSheet(
            "background:#111; border:1px solid #30363d; color:#666; font-size:11px;"
        )
        self._stack.addWidget(self._poster_lbl)  # index 0

        # Index 1 — VLC render target (native window, no Qt painting)
        self._video_frame = QFrame()
        self._video_frame.setStyleSheet("background:#000;")
        # WA_NativeWindow gives a stable HWND for VLC's set_hwnd().
        # WA_PaintOnScreen is deliberately NOT set: it disables Qt double-buffering
        # for this widget and requires a custom paintEngine(); without one, force-repaints
        # during QScrollArea scrolling dereference an invalid paint engine and crash the
        # process with an access violation (0xC0000005). VLC renders into the HWND directly,
        # so it does not need this flag.
        self._video_frame.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self._stack.addWidget(self._video_frame)  # index 1

        # No alignment → the stack fills the panel width (alignment would pin it to its
        # sizeHint instead). Height tracks width via resizeEvent to keep 16:9.
        root.addWidget(self._stack)
        # Fill the panel width; height follows from the 16:9 frame (set in resizeEvent).
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)

        # Seek slider
        self._slider = QSlider(Qt.Orientation.Horizontal)
        self._slider.setRange(0, 1000)
        self._slider.setEnabled(False)
        self._slider.sliderPressed.connect(self._on_slider_pressed)
        self._slider.sliderReleased.connect(self._on_slider_released)
        self._slider.sliderMoved.connect(self._on_slider_moved)
        root.addWidget(self._slider)

        # Controls row 1: play / stop / time
        ctrl = QHBoxLayout()
        self._play_btn = QPushButton("▶ Воспроизвести")
        self._play_btn.setEnabled(False)
        self._play_btn.clicked.connect(self._toggle)
        ctrl.addWidget(self._play_btn)

        self._stop_btn = QPushButton("■")
        self._stop_btn.setFixedWidth(28)
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self.stop)
        ctrl.addWidget(self._stop_btn)

        self._time_lbl = QLabel("0:00 / 0:00")
        self._time_lbl.setStyleSheet("font-size:10px; color:#8b949e;")
        ctrl.addWidget(self._time_lbl)
        root.addLayout(ctrl)

        # Controls row 2: mute / speed
        row2 = QHBoxLayout()
        self._mute_btn = QPushButton("🔊")
        self._mute_btn.setFixedWidth(32)
        self._mute_btn.setToolTip("Выкл. звук")
        self._mute_btn.clicked.connect(self._toggle_mute)
        row2.addWidget(self._mute_btn)

        self._speed_slider = QSlider(Qt.Orientation.Horizontal)
        self._speed_slider.setRange(1, 100)
        self._speed_slider.setValue(_LocalVideoPreview._saved_speed)
        self._speed_slider.setToolTip("Скорость воспроизведения: 1× – 100×")
        self._speed_slider.valueChanged.connect(self._on_speed_changed)
        row2.addWidget(self._speed_slider, stretch=1)

        self._speed_lbl = QLabel(f"{_LocalVideoPreview._saved_speed}×")
        self._speed_lbl.setFixedWidth(38)
        self._speed_lbl.setStyleSheet("font-size:10px; color:#8b949e;")
        row2.addWidget(self._speed_lbl)
        root.addLayout(row2)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_preview()

    def _fit_preview(self) -> None:
        """Keep the video frame at 16:9, stretched to the panel width (within bounds).

        Only the height is fixed — width is left to the layout (Expanding within
        [min, max]) so the frame both grows AND shrinks with the central splitter.

        IMPORTANT: never resize the native frame while VLC is actively rendering into
        it (stack page 1). Resizing the HWND mid-playback reconfigures libvlc's video
        output and can hang the UI thread on the next stop() and then crash with a
        native access violation. The poster (a plain QLabel) is always safe to rescale;
        the deferred frame size is applied from stop() once playback ends.
        """
        w = min(max(self.width(), _VIDEO_PREVIEW_MIN_W), _VIDEO_PREVIEW_MAX_W)
        h = round(w * 9 / 16)
        self._poster_target = (w, h)
        self._rescale_poster()
        if self._stack.currentIndex() == 1:  # VLC frame visible → playing
            return
        if self._stack.maximumHeight() != h:
            self._stack.setFixedHeight(h)

    def _rescale_poster(self) -> None:
        if self._poster_px is not None and not self._poster_px.isNull():
            w, h = self._poster_target
            self._poster_lbl.setPixmap(
                self._poster_px.scaled(
                    QSize(w, h),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    def _init_vlc(self) -> None:
        if _LocalVideoPreview._VLC_AVAILABLE is False:
            return
        try:
            import vlc  # type: ignore[import]
            # --no-xlib avoids X11 init on non-Linux; harmless on Windows
            self._vlc_instance = vlc.Instance("--no-xlib", "--quiet")
            self._player = self._vlc_instance.media_player_new()
            # Attach to native HWND — VLC draws directly here (DXVA2/D3D11)
            self._player.set_hwnd(int(self._video_frame.winId()))
            # Poll timer for position updates (VLC has no Qt signals)
            from PySide6.QtCore import QTimer
            self._poll_timer = QTimer(self)
            self._poll_timer.setInterval(400)
            self._poll_timer.timeout.connect(self._poll_vlc)
            _LocalVideoPreview._VLC_AVAILABLE = True
        except Exception as exc:
            log.warning("python-vlc not available, preview disabled: %s", exc)
            _LocalVideoPreview._VLC_AVAILABLE = False
            self._play_btn.setText("VLC не найден")

    # ------------------------------------------------------------------ public API

    def load_poster(self, poster_path: str | None) -> None:
        self._current_poster = poster_path
        if poster_path and Path(poster_path).exists():
            px = QPixmap(poster_path)
            if not px.isNull():
                self._poster_px = px
                self._rescale_poster()
                return
        self._poster_px = None
        self._poster_lbl.clear()
        self._poster_lbl.setText("нет обложки")

    def load_file(self, file_path: str) -> None:
        self.stop()
        self._file_path = file_path
        self._play_btn.setEnabled(bool(file_path) and bool(self._player))

    def _request_stop(self) -> None:
        """Stop playback WITHOUT blocking the GUI thread.

        libvlc's synchronous media_player_stop() waits for the video-output thread to
        finish. With VLC embedded in a Qt HWND that teardown needs the GUI message loop
        — so calling stop() ON the GUI thread deadlocks it (the UI thread waits for the
        vout, the vout waits for the message pump): the window freezes ("Python не
        отвечает") and then crashes. Prefer stop_async(); otherwise run the blocking
        stop on a daemon thread so the GUI keeps pumping and the vout can tear down.
        """
        p = self._player
        if p is None:
            return
        stop_async = getattr(p, "stop_async", None)
        if callable(stop_async):
            try:
                stop_async()
                return
            except Exception:
                log.warning("VLC stop_async failed, using threaded stop", exc_info=True)
        import threading

        def _worker(pl=p):
            try:
                pl.stop()
            except Exception:
                log.warning("VLC stop failed", exc_info=True)

        self._stop_thread = threading.Thread(target=_worker, name="vlc-stop", daemon=True)
        self._stop_thread.start()

    def stop(self) -> None:
        # Stop polling FIRST: an already-queued 400 ms tick must not call into a player
        # that is being torn down (switching videos) — that race trips a native access
        # violation (0xC0000005) inside libvlc.
        if self._poll_timer:
            self._poll_timer.stop()
        self._request_stop()
        self._stack.setCurrentIndex(0)  # show poster
        self._play_btn.setText("▶ Воспроизвести")
        self._play_btn.setEnabled(bool(self._file_path) and bool(self._player))
        self._stop_btn.setEnabled(False)
        self._slider.setValue(0)
        self._slider.setEnabled(False)
        self._time_lbl.setText("0:00 / 0:00")
        # Now idle (poster shown): apply any size change deferred during playback.
        self._fit_preview()

    # ------------------------------------------------------------------ playback

    def _toggle(self) -> None:
        if not self._player:
            return
        import vlc  # type: ignore[import]
        state = self._player.get_state()
        if state == vlc.State.Playing:
            self._player.pause()
            self._play_btn.setText("▶ Продолжить")
        elif state == vlc.State.Paused:
            self._player.play()
            self._play_btn.setText("⏸ Пауза")
        else:
            self._start_play()

    def _start_play(self) -> None:
        if not self._player or not self._file_path:
            return
        import vlc  # type: ignore[import]
        media = self._vlc_instance.media_new(self._file_path)
        self._player.set_media(media)
        self._player.audio_set_mute(self._muted)
        self._player.set_rate(float(self._speed_slider.value()))
        # Re-bind hwnd — winId() may have changed after window resizes
        self._player.set_hwnd(int(self._video_frame.winId()))
        self._player.play()
        self._stack.setCurrentIndex(1)  # show VLC frame
        self._play_btn.setText("⏸ Пауза")
        self._stop_btn.setEnabled(True)
        self._slider.setEnabled(True)
        if self._poll_timer:
            self._poll_timer.start()

    def _poll_vlc(self) -> None:
        # Bail if the player is gone or polling was stopped (e.g. mid-teardown).
        if not self._player or self._poll_timer is None or not self._poll_timer.isActive():
            return
        try:
            import vlc  # type: ignore[import]
            state = self._player.get_state()
            if state == vlc.State.Ended:
                self.stop()
                return
            if self._seeking:
                return
            length = self._player.get_length()
            pos_ms = self._player.get_time()
            if length > 0 and pos_ms >= 0:
                self._slider.blockSignals(True)
                self._slider.setValue(int(pos_ms * 1000 / length))
                self._slider.blockSignals(False)
                self._time_lbl.setText(f"{self._fmt(pos_ms)} / {self._fmt(length)}")
        except Exception:
            log.warning("VLC poll failed", exc_info=True)

    @staticmethod
    def _fmt(ms: int) -> str:
        s = max(ms, 0) // 1000
        m, s = divmod(s, 60)
        return f"{m}:{s:02d}"

    # ------------------------------------------------------------------ controls

    def _on_slider_pressed(self) -> None:
        self._seeking = True

    def _on_slider_released(self) -> None:
        self._seeking = False
        if self._player:
            length = self._player.get_length()
            if length > 0:
                self._player.set_time(self._slider.value() * length // 1000)

    def _on_slider_moved(self, val: int) -> None:
        if self._player:
            length = self._player.get_length()
            if length > 0:
                self._player.set_time(val * length // 1000)

    def _toggle_mute(self) -> None:
        self._muted = not self._muted
        if self._player:
            self._player.audio_set_mute(self._muted)
        self._mute_btn.setText("🔇" if self._muted else "🔊")

    def _on_speed_changed(self, val: int) -> None:
        _LocalVideoPreview._saved_speed = val
        self._speed_lbl.setText(f"{val}×")
        if self._player:
            self._player.set_rate(float(val))


class _PosterUploadWorker(QThread):
    """Uploads poster variants (16:9, 4:3, 1:1) to the storage server for an already-uploaded video."""

    done = Signal(str)  # status message (success or error)

    def __init__(
        self,
        api: ApiClient,
        config: AppConfig,
        api_video_id: int,
        poster_path: Path,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._api          = api
        self._config       = config
        self._api_video_id = api_video_id
        self._poster_path  = poster_path

    def run(self) -> None:
        try:
            import tempfile as _tempfile
            from pathlib import Path as _Path
            from uploader.upload.factory import get_uploader
            from uploader.bulk.image_uploader import prepare_poster_variants
            from uploader.api.models import AssetInfo

            detail        = self._api.get_video(self._api_video_id)
            storage_path  = detail.storage_path.strip("/")
            server        = None

            if detail.image_storage_id:
                servers = self._api.get_storage_servers("image")
                server  = next((s for s in servers if s.id == detail.image_storage_id), None)
            if server is None and detail.video_storage_id:
                servers = self._api.get_storage_servers("video")
                server  = next((s for s in servers if s.id == detail.video_storage_id), None)
            if server is None:
                self.done.emit("Ошибка: сервер хранения не найден")
                return

            # Generate all 3 poster variants into a temp dir
            tmp_dir = _Path(_tempfile.mkdtemp())
            try:
                variants = prepare_poster_variants(self._poster_path, tmp_dir)

                creds      = self._config.get_server_creds(server.id)
                uploader   = get_uploader(server, creds, mirror_root=self._config.mirror_dir)
                base       = server.upload_path.rstrip("/")
                is_local   = server.backend.lower() == "local"
                remote_dir = base if is_local else f"{base}/{storage_path}"

                uploader.connect()
                try:
                    uploader.makedirs(remote_dir)
                    for var_path, var_rel, _, _, _ in variants:
                        remote = f"{remote_dir}/{var_rel}"
                        uploader.upload_file(var_path, remote)
                finally:
                    uploader.disconnect()

                # Register new poster assets via complete-upload (additive)
                from uploader.api.models import CompleteUploadRequest
                new_assets = [
                    AssetInfo(
                        kind="poster",
                        filename=var_rel,
                        relative_path=var_rel,
                        size_bytes=var_path.stat().st_size if var_path.exists() else 0,
                        width=var_w,
                        height=var_h,
                        sort_order=sort_order,
                    )
                    for var_path, var_rel, var_w, var_h, sort_order in variants
                ]
                self._api.complete_upload(
                    self._api_video_id,
                    CompleteUploadRequest(assets=new_assets),
                )
            finally:
                import shutil as _shutil
                _shutil.rmtree(str(tmp_dir), ignore_errors=True)

            self.done.emit("✓ Постеры загружены на сервер")
        except Exception as exc:
            self.done.emit(f"Ошибка загрузки постера: {exc}")


class _CollapsibleSection(QWidget):
    """Accordion pane: header toggle button + collapsible SearchableMultiSelect content."""

    def __init__(self, title: str, content: SearchableMultiSelect, parent=None, *,
                 header_btn: QPushButton | None = None) -> None:
        super().__init__(parent)
        self._title = title
        self._content = content
        self._peers: list[_CollapsibleSection] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 1, 0, 1)
        root.setSpacing(0)

        self._btn = QPushButton()
        self._btn.setCheckable(True)
        self._btn.setFlat(True)
        self._btn.setStyleSheet(
            "QPushButton { text-align: left; font-weight: bold; padding: 5px 6px; "
            "border-bottom: 1px solid #555; border-radius: 0; } "
            "QPushButton:checked { color: #4a9eff; }"
        )
        self._btn.toggled.connect(self._on_toggled)

        if header_btn is not None:
            hdr = QWidget()
            hdr_row = QHBoxLayout(hdr)
            hdr_row.setContentsMargins(0, 0, 0, 0)
            hdr_row.setSpacing(2)
            hdr_row.addWidget(self._btn, stretch=1)
            header_btn.setFixedWidth(28)
            header_btn.setFlat(True)
            hdr_row.addWidget(header_btn)
            root.addWidget(hdr)
        else:
            root.addWidget(self._btn)

        content.setVisible(False)
        root.addWidget(content)

        content.selection_changed.connect(lambda _: self._refresh_label())
        self._refresh_label()
        self._apply_size_policy(False)

    def _apply_size_policy(self, expanded: bool) -> None:
        # Expanded section grabs all spare vertical space (tall list); collapsed
        # sections shrink to their header so the open one dominates the column.
        from PySide6.QtWidgets import QSizePolicy
        self.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Expanding if expanded else QSizePolicy.Policy.Maximum,
        )

    def set_peers(self, all_sections: list[_CollapsibleSection]) -> None:
        self._peers = [s for s in all_sections if s is not self]

    def collapse(self) -> None:
        self._btn.blockSignals(True)
        self._btn.setChecked(False)
        self._btn.blockSignals(False)
        self._content.setVisible(False)
        self._apply_size_policy(False)
        self._refresh_label()

    def _on_toggled(self, checked: bool) -> None:
        self._content.setVisible(checked)
        self._apply_size_policy(checked)
        self._refresh_label()
        if checked:
            for peer in self._peers:
                peer.collapse()

    def _refresh_label(self) -> None:
        n = len(self._content.selected_ids())
        arrow = "▼" if self._btn.isChecked() else "▶"
        count = f"  ({n})" if n else ""
        self._btn.setText(f"{arrow}  {self._title}{count}")


_LANGUAGES = [
    ("ru", "Русский"),
    ("en", "English"),
    ("es", "Español"),
    ("fr", "Français"),
    ("de", "Deutsch"),
    ("zh", "中文"),
]


# Only content tags are selectable per-video; actor attribute tags (country, body_type, etc.)
# are filled via the actor attributes section, not here.
_TAG_KINDS: list[tuple[str, str]] = [
    ("content", "Теги"),
]


class EnrichmentPanel(QWidget):
    """
    Editor panel for enriching a single bulk video:
    - Poster selection from screenshots
    - Title / description per language
    - Tags / categories / actors
    - Save to DB | Publish as-is
    """

    video_saved             = Signal(int)  # video_id
    video_published         = Signal(int)  # video_id — emitted after successful publish from panel
    video_delete_requested  = Signal(int)  # video_id — caller handles DB delete + UI removal

    def __init__(self, config: AppConfig, api: ApiClient, queue: BulkQueue, parent=None,
                 external_taxonomy: bool = False) -> None:
        super().__init__(parent)
        self._config = config
        self._api = api
        self._queue = queue
        # When True, the tags/categories/studios/actors accordion is hosted by the parent
        # (BulkPanel bottom-left area) instead of inside this editor panel — see
        # taxonomy_widget(). All widget references and logic stay owned by this panel.
        self._external_taxonomy = external_taxonomy
        self._tax_container: QWidget | None = None
        self._current_video: BulkVideo | None = None
        self._attr_pickers: dict[str, AttrPicker] = {}
        self._pending_api_attrs: dict = {}
        self._loaded_actor_id: int | None = None   # track last-loaded actor to skip reload
        self._actor_api_cache: dict[int, object] = {}  # api_actor_id → ActorItem
        self._tag_id_kind: dict[int, str] = {}  # tag_id → api_kind (built after taxonomy loads)
        self._tag_kind_widgets: dict[str, SearchableMultiSelect] = {}
        self._studio_items: list = []  # TagItem list, kept for studio auto-detection
        self._current_crop_filter: str = ""
        # Holds QRunnable tasks alive until their cross-thread signal is delivered.
        # Without this, PySide6 GCs the runnable's `signals` QObject (sometimes on the
        # pool thread) while a queued QMetaCallEvent still references it → use-after-free
        # → access violation (0xC0000005) in app.exec().
        self._running_tasks: set = set()
        self._build_ui()

        self._autosave_timer = QTimer(self)
        self._autosave_timer.setInterval(_AUTOSAVE_INTERVAL_MS)
        self._autosave_timer.timeout.connect(self.save_current)
        self._autosave_timer.start()

    # ------------------------------------------------------------------ task lifetime

    def _keep(self, task) -> None:
        """Retain a one-shot QRunnable until any of its result signals fires.

        The release slot is connected last and runs in the *main* thread (the signal is
        queued across threads), so the task — and its `signals` QObject — stay alive until
        the event is safely processed here, then are dropped on the main thread.
        """
        self._running_tasks.add(task)

        def _release(*_a, _t=task) -> None:
            self._running_tasks.discard(_t)

        sig = getattr(task, "signals", None)
        for _name in ("done", "error", "loaded"):
            s = getattr(sig, _name, None)
            if s is not None:
                try:
                    s.connect(_release)
                except Exception:
                    pass

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        self._root = QVBoxLayout(content)
        self._root.setContentsMargins(8, 8, 8, 8)
        self._root.setSpacing(8)

        # Title
        self._title_lbl = QLabel("<b>Редактирование видео</b>")
        self._title_lbl.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._title_lbl.customContextMenuRequested.connect(
            lambda pos: self._show_studio_context_menu(self._title_lbl.mapToGlobal(pos))
        )
        self._root.addWidget(self._title_lbl)

        # File info (resolution/duration) is shown in the queue list, not here.
        # Renditions are configured globally in Settings, not per-video.

        # Actor attributes — collapsible section
        self._actor_attrs_container = QWidget()
        actor_outer = QVBoxLayout(self._actor_attrs_container)
        actor_outer.setContentsMargins(0, 0, 0, 0)
        actor_outer.setSpacing(2)

        # Header: actor name + toggle button
        header_widget = QWidget()
        header_row = QHBoxLayout(header_widget)
        header_row.setContentsMargins(0, 0, 0, 0)
        self._actor_name_lbl = QLabel()
        self._actor_name_lbl.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._actor_name_lbl.customContextMenuRequested.connect(
            lambda pos: self._show_studio_context_menu(self._actor_name_lbl.mapToGlobal(pos))
        )
        header_row.addWidget(self._actor_name_lbl, stretch=1)
        self._actor_attr_toggle = QPushButton("▶ Атрибуты актёра")
        self._actor_attr_toggle.setFlat(True)
        self._actor_attr_toggle.setCheckable(True)
        self._actor_attr_toggle.clicked.connect(self._toggle_actor_attrs)
        header_row.addWidget(self._actor_attr_toggle)
        actor_outer.addWidget(header_widget)

        # Collapsible content
        self._actor_attr_content = QGroupBox()
        actor_attr_layout = QVBoxLayout(self._actor_attr_content)
        actor_attr_layout.setSpacing(4)
        attr_form = QFormLayout()
        attr_form.setVerticalSpacing(4)
        for kind, label in ATTR_FIELDS:
            picker = AttrPicker(kind, self._api)
            self._attr_pickers[kind] = picker
            attr_form.addRow(f"{label}:", picker)
        actor_attr_layout.addLayout(attr_form)
        save_actor_btn = QPushButton("💾 Сохранить атрибуты актёра")
        save_actor_btn.clicked.connect(self._on_save_actor_attrs)
        actor_attr_layout.addWidget(save_actor_btn)
        self._actor_attr_content.setVisible(False)
        actor_outer.addWidget(self._actor_attr_content)

        self._actor_attrs_container.setVisible(False)
        self._root.addWidget(self._actor_attrs_container)

        # Preview (poster + local video player)
        self._preview = _LocalVideoPreview()
        self._root.addWidget(self._preview)

        # Poster actions
        poster_group = QGroupBox("Обложка")
        pg = QHBoxLayout(poster_group)
        self._poster_status = QLabel("Нет обложки")
        pg.addWidget(self._poster_status, stretch=1)
        pick_btn = QPushButton("Выбрать обложку...")
        pick_btn.clicked.connect(self._on_pick_poster)
        pg.addWidget(pick_btn)
        self._root.addWidget(poster_group)

        # Vertical video flag + crop detection
        self._vertical_cb = QCheckBox("Вертикальное видео (Shorts / 9:16)")
        self._vertical_cb.stateChanged.connect(self._on_vertical_changed)
        self._root.addWidget(self._vertical_cb)

        self._crop_cb = QCheckBox("Убрать чёрные полосы (pillarbox/letterbox)")
        self._crop_cb.setEnabled(False)
        self._crop_cb.stateChanged.connect(self._on_crop_changed)
        self._root.addWidget(self._crop_cb)

        self._crop_lbl = QLabel("")
        self._crop_lbl.setStyleSheet("color: #8b949e; font-size: 11px; padding-left: 20px;")
        self._root.addWidget(self._crop_lbl)

        # Metadata tabs per language
        meta_group = QGroupBox("Метаданные")
        mg = QVBoxLayout(meta_group)
        self._lang_tabs = QTabWidget()
        self._title_edits: dict[str, QLineEdit] = {}
        self._slug_edits: dict[str, QLineEdit] = {}
        self._slug_manual: dict[str, bool] = {}
        self._desc_edits: dict[str, QTextEdit] = {}
        for code, label in _LANGUAGES:
            tab = QWidget()
            fl = QFormLayout(tab)
            title_edit = QLineEdit()
            fl.addRow("Название:", title_edit)
            slug_edit = QLineEdit()
            slug_edit.setPlaceholderText("авто из названия")
            fl.addRow("Slug:", slug_edit)
            desc_edit = QTextEdit()
            desc_edit.setMaximumHeight(80)
            fl.addRow("Описание:", desc_edit)
            self._title_edits[code] = title_edit
            self._slug_edits[code] = slug_edit
            self._slug_manual[code] = False
            self._desc_edits[code] = desc_edit
            self._lang_tabs.addTab(tab, label)
            title_edit.textChanged.connect(lambda text, c=code: self._auto_slug(c, text))
            slug_edit.textEdited.connect(lambda text, c=code: self._slug_manual.__setitem__(c, bool(text.strip())))
        mg.addWidget(self._lang_tabs)
        self._root.addWidget(meta_group)

        # Tags by kind / Categories / Studios / Actors — accordion (one open at a time)
        for api_kind, label in _TAG_KINDS:
            w = SearchableMultiSelect(
                add_label="Тег" if api_kind == "content" else ""
            )
            if api_kind == "content":
                w.set_add_callback(self._on_add_tag)
            w.set_expand(item_width=160)
            self._tag_kind_widgets[api_kind] = w
        self._tags_widget = self._tag_kind_widgets["content"]  # compat alias

        self._cats_widget = SearchableMultiSelect(add_label="Категорию")
        self._cats_widget.set_add_callback(self._on_add_category)
        self._cats_widget.set_expand(item_width=160)

        self._studios_widget = SearchableMultiSelect(add_label="Студию")
        self._studios_widget.set_add_callback(self._on_add_studio)
        self._studios_widget.set_expand(item_width=160)

        self._actors_widget = SearchableMultiSelect()
        self._actors_widget.set_expand(item_width=160)

        _studio_match_btn = QPushButton("🔍")
        _studio_match_btn.setToolTip("Определить студию по названию файла")
        _studio_match_btn.clicked.connect(lambda: self._auto_match_studios(force=True))

        _accordion: list[_CollapsibleSection] = [
            _CollapsibleSection(label, self._tag_kind_widgets[api_kind], self)
            for api_kind, label in _TAG_KINDS
        ] + [
            _CollapsibleSection("Категории", self._cats_widget, self),
            _CollapsibleSection("Студии", self._studios_widget, self,
                                header_btn=_studio_match_btn),
            _CollapsibleSection("Доп. актёры", self._actors_widget, self),
        ]
        for sec in _accordion:
            sec.set_peers(_accordion)

        if self._external_taxonomy:
            # Host the accordion in a standalone container so the parent (BulkPanel)
            # can place it in the bottom-left area, giving tags much more room.
            self._tax_container = QWidget()
            tax_l = QVBoxLayout(self._tax_container)
            tax_l.setContentsMargins(6, 6, 6, 6)
            tax_l.setSpacing(2)
            for sec in _accordion:
                tax_l.addWidget(sec)
            # No trailing stretch: the expanded section (Expanding policy) fills the
            # available height so long tag lists are visible.
        else:
            for sec in _accordion:
                self._root.addWidget(sec)

        # Publish flag
        self._publish_cb = QCheckBox("Опубликовать сразу после загрузки")
        self._root.addWidget(self._publish_cb)

        # Buttons
        btn_row = QHBoxLayout()
        save_btn = QPushButton("💾 Сохранить")
        save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(save_btn)

        publish_btn = QPushButton("🚀 Опубликовать как есть")
        publish_btn.clicked.connect(self._on_publish_as_is)
        btn_row.addWidget(publish_btn)

        next_btn = QPushButton("Следующее ▶")
        next_btn.clicked.connect(self._on_next)
        btn_row.addWidget(next_btn)

        btn_row.addStretch()
        del_btn = QPushButton("🗑 Удалить")
        del_btn.setToolTip("Удалить видео из очереди")
        del_btn.setStyleSheet("color: #ff6b6b;")
        del_btn.clicked.connect(self._on_delete)
        btn_row.addWidget(del_btn)

        self._root.addLayout(btn_row)
        self._root.addStretch()

        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        # Load taxonomy + attribute tag lists once at startup
        self._load_taxonomy()
        self._load_attr_tag_lists()

    def get_taxonomy_pools(self) -> dict[str, list[tuple[int, str]]]:
        """Return the loaded (id, name) pools for tags/categories/studios so a
        parent can populate a bulk-assignment dialog without re-fetching the API."""
        return {
            "tags": self._tags_widget.items(),
            "categories": self._cats_widget.items(),
            "studios": self._studios_widget.items(),
        }

    def taxonomy_widget(self) -> QWidget | None:
        """Return the tags/categories/studios/actors accordion container so a parent
        can host it (e.g. bottom-left area in BulkPanel) when constructed with
        external_taxonomy=True. Returns None otherwise."""
        return self._tax_container

    # ------------------------------------------------------------------ load

    def _auto_slug(self, code: str, text: str) -> None:
        if not self._slug_manual.get(code):
            se = self._slug_edits[code]
            se.blockSignals(True)
            se.setText(slugify(text))
            se.blockSignals(False)

    def load_video(self, video: BulkVideo) -> None:
        self._current_video = video
        name = Path(video.file_path).name
        self._title_lbl.setText(f"<b>{name}</b><br><small>Актёр: {video.actor_name}</small>")
        self._pending_api_attrs = {}
        self._load_actor_section(video)

        self._set_poster_preview(video.poster_path)
        self._preview.load_file(video.file_path)

        # Vertical flag: use stored value if set, else auto-detect from probe
        iv = video.is_vertical
        if iv is None:
            try:
                from uploader.ffmpeg.probe import run_ffprobe as _probe
                iv = _probe(video.file_path).is_vertical
            except Exception:
                iv = False
        self._vertical_cb.blockSignals(True)
        self._vertical_cb.setChecked(bool(iv))
        self._vertical_cb.blockSignals(False)

        # Crop filter
        self._current_crop_filter = video.crop_filter or ""
        self._crop_cb.setEnabled(bool(iv))
        self._crop_cb.blockSignals(True)
        self._crop_cb.setChecked(bool(self._current_crop_filter))
        self._crop_cb.blockSignals(False)
        self._crop_lbl.setText(
            f"Обнаружено: {self._current_crop_filter}" if self._current_crop_filter else ""
        )

        for code, _ in _LANGUAGES:
            tr = video.translations.get(code, {})
            existing_slug = tr.get("slug", "")
            self._slug_manual[code] = bool(existing_slug)
            self._title_edits[code].setText(tr.get("title", ""))  # fires auto_slug if not manual
            if existing_slug:
                self._slug_edits[code].setText(existing_slug)
            self._desc_edits[code].setPlainText(tr.get("description", ""))

        # Distribute tag_ids to the correct kind widgets using the lookup map
        kind_ids: dict[str, list[int]] = {k: [] for k, _ in _TAG_KINDS}
        for tag_id in video.tag_ids:
            kind = self._tag_id_kind.get(tag_id, "content")
            kind_ids[kind].append(tag_id)
        for api_kind, widget in self._tag_kind_widgets.items():
            widget.set_selected_ids(kind_ids.get(api_kind, []))
        self._cats_widget.set_selected_ids(video.category_ids)
        self._studios_widget.set_selected_ids(video.studio_ids)
        self._actors_widget.set_selected_ids(video.actor_ids)
        self._publish_cb.setChecked(False)
        # Auto-match studios only when none saved yet
        self._auto_match_studios()

    # ------------------------------------------------------------------ actor attrs

    def _attrs_all_set(self, info_attrs: dict) -> bool:
        return bool(info_attrs) and all(
            info_attrs.get(f"{kind}_id") for kind, _ in ATTR_FIELDS
        )

    def _set_actor_attrs_expanded(self, expanded: bool) -> None:
        self._actor_attr_content.setVisible(expanded)
        self._actor_attr_toggle.setChecked(expanded)
        self._actor_attr_toggle.setText(
            "▼ Атрибуты актёра" if expanded else "▶ Атрибуты актёра"
        )

    def _toggle_actor_attrs(self, checked: bool) -> None:
        self._set_actor_attrs_expanded(checked)

    def _load_actor_section(self, video: BulkVideo) -> None:
        actor = self._queue.get_actor_by_id(video.actor_id) if video.actor_id else None
        is_real_actor = actor and actor.name != BULK_NO_ACTOR_NAME
        self._actor_attrs_container.setVisible(bool(is_real_actor))
        if not is_real_actor:
            self._loaded_actor_id = None
            return

        self._actor_name_lbl.setText(f"<b>{actor.name}</b>")

        # Same actor as before — just update picker values, keep current expand state
        if actor.id == self._loaded_actor_id:
            self._apply_actor_values(actor)
            return

        self._loaded_actor_id = actor.id
        self._pending_api_attrs = {}

        # Pre-fill from local info_attrs immediately (no lag)
        self._apply_actor_values(actor)

        # Expand if any attribute is missing; collapse if all are set
        self._set_actor_attrs_expanded(not self._attrs_all_set(actor.info_attrs))

        # If actor already on API, load fresh attribute IDs — but use cache first
        if actor.api_actor_id:
            cached = self._actor_api_cache.get(actor.api_actor_id)
            if cached:
                self._on_api_actor_loaded(cached)
            else:
                self._fetch_api_actor(actor.api_actor_id)

    # ------------------------------------------------------------------ vertical / crop

    def _on_vertical_changed(self) -> None:
        is_v = self._vertical_cb.isChecked()
        self._crop_cb.setEnabled(is_v)
        if not is_v:
            self._crop_cb.setChecked(False)
            self._current_crop_filter = ""
            self._crop_lbl.setText("")

    def _on_crop_changed(self) -> None:
        if not self._crop_cb.isChecked():
            self._current_crop_filter = ""
            self._crop_lbl.setText("")
            return
        vid = self._current_video
        if not vid:
            return
        self._crop_lbl.setText("Обнаружение чёрных полос…")
        self._crop_cb.setEnabled(False)
        task = _CropDetectTask(vid.file_path)
        task.signals.done.connect(self._on_crop_detected)
        task.signals.error.connect(self._on_crop_error)
        self._keep(task)
        QThreadPool.globalInstance().start(task)

    def _on_crop_detected(self, crop: str) -> None:
        self._crop_cb.setEnabled(True)
        if crop:
            self._current_crop_filter = crop
            self._crop_lbl.setText(f"Обнаружено: {crop}")
        else:
            self._current_crop_filter = ""
            self._crop_lbl.setText("Чёрные полосы не обнаружены")
            self._crop_cb.blockSignals(True)
            self._crop_cb.setChecked(False)
            self._crop_cb.blockSignals(False)

    def _on_crop_error(self, msg: str) -> None:
        self._crop_cb.setEnabled(True)
        self._crop_lbl.setText(f"Ошибка: {msg[:80]}")

    def _apply_actor_values(self, actor) -> None:
        src = self._pending_api_attrs if self._pending_api_attrs else actor.info_attrs
        for kind, _ in ATTR_FIELDS:
            picker = self._attr_pickers.get(kind)
            if picker:
                picker.set_value(src.get(f"{kind}_id"))

    def _fetch_api_actor(self, api_actor_id: int) -> None:
        from PySide6.QtCore import QRunnable, QObject, QThreadPool, Signal

        class _Sig(QObject):
            done = Signal(object)

        class _Task(QRunnable):
            def __init__(self, api, aid):
                super().__init__()
                self.signals = _Sig()
                self._api = api
                self._aid = aid

            def run(self):
                try:
                    # Single-actor lookup — avoids fetching 500 actors
                    actors = self._api.get_actors(limit=500)
                    actor = next((a for a in actors if a.id == self._aid), None)
                    self.signals.done.emit(actor)
                except Exception:
                    self.signals.done.emit(None)

        task = _Task(self._api, api_actor_id)
        task.signals.done.connect(self._on_api_actor_loaded)
        self._keep(task)
        QThreadPool.globalInstance().start(task)

    def _on_api_actor_loaded(self, actor) -> None:
        if actor is None:
            return
        self._actor_api_cache[actor.id] = actor
        self._pending_api_attrs = {
            f"{kind}_id": getattr(actor, f"{kind}_id", None)
            for kind, _ in ATTR_FIELDS
        }
        # Apply only if this is still the current actor
        video = self._current_video
        if video and video.actor_id:
            local_actor = self._queue.get_actor_by_id(video.actor_id)
            if local_actor and local_actor.api_actor_id == actor.id:
                self._apply_actor_values(local_actor)
                # Re-evaluate collapse after fresh API data
                self._set_actor_attrs_expanded(not self._attrs_all_set(self._pending_api_attrs))

    def _on_attr_kind_loaded(self, kind: str, tags) -> None:
        picker = self._attr_pickers.get(kind)
        if picker:
            picker.load_items(tags)
            if picker:
                picker.set_value(self._pending_api_attrs.get(f"{kind}_id"))

    def _on_save_actor_attrs(self) -> None:
        if not self._current_video:
            return
        actor = self._queue.get_actor_by_id(self._current_video.actor_id)
        if not actor:
            return

        # Collect new attr IDs
        new_attrs = dict(actor.info_attrs)
        attr_payload: dict = {}
        for kind, _ in ATTR_FIELDS:
            picker = self._attr_pickers.get(kind)
            val = picker.value() if picker else None
            new_attrs[f"{kind}_id"] = val
            attr_payload[f"{kind}_id"] = val

        # Persist to local BulkActor
        self._queue.update_actor_attrs(actor.id, new_attrs)

        # If actor already on server, patch immediately
        if actor.api_actor_id:
            try:
                self._api.patch_actor(actor.api_actor_id, attr_payload)
                QMessageBox.information(self, "Сохранено", "Атрибуты актёра обновлены.")
            except Exception as exc:
                QMessageBox.warning(self, "Ошибка", f"Не удалось обновить актёра: {exc}")
        else:
            QMessageBox.information(
                self, "Сохранено",
                "Атрибуты сохранены локально и будут применены при создании актёра на сервере."
            )

    def _load_taxonomy(self) -> None:
        from PySide6.QtCore import QThread

        class _Loader(QThread):
            def __init__(self, api, parent=None):
                super().__init__(parent)
                self.api = api
                self.tag_items: dict[str, list] = {}  # api_kind → list[TagItem]
                self.categories = []
                self.studios = []
                self.actors = []

            def run(self):
                for api_kind, _ in _TAG_KINDS:
                    try:
                        self.tag_items[api_kind] = self.api.get_tags(kind=api_kind)
                    except Exception:
                        self.tag_items[api_kind] = []
                try:
                    self.categories = self.api.get_tags(is_category=True)
                except Exception:
                    pass
                try:
                    self.studios = self.api.get_studios(limit=500)
                except Exception:
                    pass
                try:
                    self.actors = self.api.get_actors(limit=500)
                except Exception:
                    pass

        self._tax_loader = _Loader(self._api)
        self._tax_loader.finished.connect(self._on_taxonomy_loaded)
        self._tax_loader.start()

    def reload_actors(self) -> None:
        """Re-fetch the actor list from the server (e.g. after new actors were
        added via the in-app editor) and refresh the «Доп. актёры» selector.
        Current selection is preserved because the widget keeps checked ids on
        reload."""
        from PySide6.QtCore import QThread

        class _ActorReloader(QThread):
            def __init__(self, api, parent=None):
                super().__init__(parent)
                self.api = api
                self.actors = []

            def run(self):
                try:
                    self.actors = self.api.get_actors(limit=500)
                except Exception:
                    self.actors = []

        def _on_done():
            self._actors_widget.set_items(
                [(a.id, a.name) for a in self._actor_reload_thread.actors]
            )

        self._actor_reload_thread = _ActorReloader(self._api)  # pin for thread lifetime
        self._actor_reload_thread.finished.connect(_on_done)
        self._actor_reload_thread.start()

    def _load_attr_tag_lists(self) -> None:
        from PySide6.QtCore import QThreadPool
        # AttrLoader emits `done` 6 times (once per kind), so it can't be released on first
        # emit; created once at startup, so just pin it to the panel for its whole lifetime.
        loader = AttrLoader(self._api)
        loader.signals.done.connect(self._on_attr_kind_loaded)
        self._attr_loader = loader
        QThreadPool.globalInstance().start(loader)

    def _on_taxonomy_loaded(self) -> None:
        loader = self._tax_loader
        self._tag_id_kind.clear()
        for api_kind, _ in _TAG_KINDS:
            items = loader.tag_items.get(api_kind, [])
            self._tag_kind_widgets[api_kind].set_items([(t.id, t.name) for t in items])
            for t in items:
                self._tag_id_kind[t.id] = api_kind
        self._cats_widget.set_items([(t.id, t.name) for t in loader.categories])
        self._studio_items = loader.studios
        self._studios_widget.set_items([(t.id, t.name) for t in loader.studios])
        self._actors_widget.set_items([(a.id, a.name) for a in loader.actors])
        # Auto-match studios for already-loaded video
        self._auto_match_studios()

    # ------------------------------------------------------------------ studio auto-match

    def _find_studio_matches(self) -> list[int]:
        """Return IDs of studios whose name/slug/aliases appear in the current video filename or folder."""
        if not self._current_video or not self._studio_items:
            return []
        p = Path(self._current_video.file_path)
        # Combine stem + immediate parent folder name as search corpus
        search_norm = _norm(p.stem + " " + p.parent.name)
        if not search_norm:
            return []

        matched: list[int] = []
        for studio in self._studio_items:
            candidates: list[str] = [studio.name, studio.slug]
            # Aliases from top-level field or from translations
            for alias in getattr(studio, "aliases", []):
                candidates.append(alias)
            for tr in getattr(studio, "translations", []):
                for alias in getattr(tr, "aliases", []):
                    candidates.append(alias)
                if getattr(tr, "name", ""):
                    candidates.append(tr.name)
                if getattr(tr, "slug", ""):
                    candidates.append(tr.slug)

            for candidate in candidates:
                if not candidate:
                    continue
                norm_candidate = _norm(candidate)
                if norm_candidate and norm_candidate in search_norm:
                    matched.append(studio.id)
                    break  # one match per studio is enough
        return matched

    def _auto_match_studios(self, *, force: bool = False) -> None:
        """Pre-select studios matching the current video filename.
        force=True always re-runs (used by manual button); otherwise skips if already selected.
        """
        if not force and self._studios_widget.selected_ids():
            return
        matched = self._find_studio_matches()
        if matched:
            self._studios_widget.set_selected_ids(matched)
            log.debug("Auto-matched studio IDs %s for %s",
                      matched, self._current_video and self._current_video.file_path)

    def _show_studio_context_menu(self, global_pos) -> None:
        """Right-click context menu for studio matching."""
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        act = menu.addAction("🔍 Определить студии по названию файла")
        act.triggered.connect(lambda: self._auto_match_studios(force=True))
        menu.exec(global_pos)

    # ------------------------------------------------------------------ helpers

    def _set_poster_preview(self, poster_path: str | None) -> None:
        self._preview.load_poster(poster_path)
        if poster_path and Path(poster_path).exists():
            self._poster_status.setText(f"✓ {Path(poster_path).name}")
        else:
            self._poster_status.setText("Нет обложки")

    # ------------------------------------------------------------------ actions

    def _on_pick_poster(self) -> None:
        if not self._current_video or not self._current_video.temp_dir:
            QMessageBox.information(self, "Нет данных", "Видео ещё не обработано.")
            return
        vid = self._current_video
        temp_dir = Path(vid.temp_dir)

        # Probe duration for slider range
        duration = 60.0
        try:
            from uploader.ffmpeg.probe import run_ffprobe
            probe = run_ffprobe(vid.file_path)
            duration = probe.duration
        except Exception:
            pass

        dlg = PosterPickerDialog(
            video_path=vid.file_path,
            temp_dir=temp_dir,
            duration=duration,
            parent=self,
        )
        if dlg.exec() and dlg.result_path:
            dest = dlg.result_path
            self._queue.update_video(vid.id, poster_path=str(dest))
            vid.poster_path = str(dest)
            self._set_poster_preview(str(dest))

            if vid.api_video_id:
                self._poster_status.setText("Загрузка постера на сервер...")
                self._poster_worker = _PosterUploadWorker(
                    self._api, self._config, vid.api_video_id, dest, parent=self
                )
                self._poster_worker.done.connect(self._poster_status.setText)
                self._poster_worker.start()

    def save_current(self) -> None:
        """Persist current form fields to DB. No-op when no video is loaded.
        Does NOT emit video_saved — use for auto-save before reload or worker start.
        """
        if self._current_video:
            self._write_to_db(self._current_video)

    def _write_to_db(self, vid: BulkVideo) -> None:
        translations = {}
        for code, _ in _LANGUAGES:
            title = self._title_edits[code].text().strip()
            slug  = self._slug_edits[code].text().strip() or slugify(title)
            desc  = self._desc_edits[code].toPlainText().strip()
            if title or desc:
                tr: dict = {"title": title, "slug": slug, "description": desc}
                translations[code] = tr
        crop_filter = self._current_crop_filter if self._crop_cb.isChecked() else ""
        self._queue.update_video(
            vid.id,
            translations=translations,
            tag_ids=[tid for w in self._tag_kind_widgets.values() for tid in w.selected_ids()],
            category_ids=self._cats_widget.selected_ids(),
            studio_ids=self._studios_widget.selected_ids(),
            actor_ids=self._actors_widget.selected_ids(),
            is_vertical=self._vertical_cb.isChecked(),
            crop_filter=crop_filter,
        )
        if vid.api_video_id:
            self._patch_api(vid.api_video_id)

    def _on_save(self) -> None:
        if not self._current_video:
            return
        vid = self._current_video
        self._write_to_db(vid)
        self.video_saved.emit(vid.id)

    def _on_publish_as_is(self) -> None:
        if not self._current_video:
            return
        vid = self._current_video
        if not vid.temp_dir:
            QMessageBox.warning(self, "Не готово", "Видео ещё не закодировано.")
            return
        self._on_save()
        from uploader.workers.upload_worker import BulkUploadWorker
        self._upload_worker = BulkUploadWorker(
            video_id=vid.id,
            queue=self._queue,
            config=self._config,
            api=self._api,
            publish=True,
            parent=self,
        )
        self._upload_worker.progress.connect(
            lambda stage, pct: self._poster_status.setText(f"Загрузка {int(pct * 100)}%…")
        )
        self._upload_worker.log_line.connect(
            lambda msg: self._poster_status.setText(msg[:80])
        )
        self._upload_worker.video_published.connect(self._on_upload_done)
        self._upload_worker.error.connect(
            lambda vid_id, msg: QMessageBox.critical(self, "Ошибка загрузки", msg)
        )
        self._upload_worker.start()
        self._poster_status.setText("Загрузка на сервер…")

    def _on_upload_done(self, vid_id: int) -> None:
        self.video_published.emit(vid_id)
        self._current_video = None
        self._title_lbl.setText("<b>Редактирование видео</b>")

    def _on_next(self) -> None:
        self._on_save()
        # Signal caller to move to next ready video
        self.video_saved.emit(self._current_video.id if self._current_video else 0)

    def _on_delete(self) -> None:
        if not self._current_video:
            return
        from PySide6.QtWidgets import QMessageBox
        vid = self._current_video
        name = Path(vid.file_path).name
        if QMessageBox.question(
            self, "Удалить видео",
            f"Удалить «{name}» из очереди?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        vid_id = vid.id
        # Clear state before emitting so that any downstream save_current() is a no-op
        # (the video is being deleted — nothing to preserve).
        self._current_video = None
        self._title_lbl.setText("<b>Редактирование видео</b>")
        self.video_delete_requested.emit(vid_id)

    def _on_add_tag(self) -> None:
        from uploader.ui.dialogs.add_tag_dialog import AddTagDialog
        dlg = AddTagDialog(self._api, kind="content", config=self._config, parent=self)
        if dlg.exec() and dlg.created_tag:
            self._tags_widget.add_item(dlg.created_tag.id, dlg.created_tag.name)

    def _on_add_category(self) -> None:
        from uploader.ui.dialogs.add_tag_dialog import AddTagDialog
        dlg = AddTagDialog(self._api, kind="category", config=self._config, parent=self)
        if dlg.exec() and dlg.created_tag:
            self._cats_widget.add_item(dlg.created_tag.id, dlg.created_tag.name)

    def _on_add_studio(self) -> None:
        from uploader.ui.dialogs.add_tag_dialog import AddTagDialog
        dlg = AddTagDialog(self._api, kind="studio", config=self._config, parent=self)
        if dlg.exec() and dlg.created_tag:
            self._studios_widget.add_item(dlg.created_tag.id, dlg.created_tag.name)

    def _patch_api(self, api_video_id: int) -> None:
        vid = self._current_video
        translations = []
        for code, _ in _LANGUAGES:
            title = self._title_edits[code].text().strip()
            desc = self._desc_edits[code].toPlainText().strip()
            if title or desc:
                tr: dict = {"language": code, "title": title, "description": desc}
                translations.append(tr)
        # Always send the full lists (even when empty) so that de-selecting everything
        # actually clears tags/categories/studios/actors on the server.
        payload: dict = {
            "translations": translations,
            "tags": [tid for w in self._tag_kind_widgets.values() for tid in w.selected_ids()],
            "categories": self._cats_widget.selected_ids(),
            "studios": self._studios_widget.selected_ids(),
            "actors": self._actors_widget.selected_ids(),
        }
        try:
            self._api.patch_video(api_video_id, payload)
        except Exception as e:
            log.warning("patch_video failed: %s", e)
