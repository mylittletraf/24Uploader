from __future__ import annotations

from math import gcd
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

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

STATUS_ICONS = {
    VIDEO_STATUS_QUEUED:   "⏳",
    VIDEO_STATUS_ENCODING: "⚙",
    VIDEO_STATUS_UPLOADING:"⬆",
    VIDEO_STATUS_ENCODED:  "✔",
    VIDEO_STATUS_READY:    "✅",
    VIDEO_STATUS_FAILED:   "✗",
}
STATUS_LABELS = {
    VIDEO_STATUS_QUEUED:   "В очереди",
    VIDEO_STATUS_ENCODING: "Кодирование",
    VIDEO_STATUS_ENCODED:  "Закодировано",
    VIDEO_STATUS_UPLOADING:"Загрузка",
    VIDEO_STATUS_READY:    "Готово",
    VIDEO_STATUS_FAILED:   "Ошибка",
}

# Status → (button label, tooltip)
_ACTION_BTN: dict[str, tuple[str, str]] = {
    VIDEO_STATUS_QUEUED:   ("▶", "Кодировать"),
    VIDEO_STATUS_FAILED:   ("↺", "Повторить"),
    VIDEO_STATUS_ENCODED:  ("⬆", "Загрузить на сервер"),
    VIDEO_STATUS_READY:    ("✔", "Опубликовать"),
}

# ── Dark palette ────────────────────────────────────────────────────────────
D_BG        = "#1e2228"
D_ROW       = "#252a33"
D_ROW_HOVER = "#2d3748"
D_ROW_SEL   = "#1a4db5"
D_HDR       = "#161b22"
D_TEXT      = "#e2e8f0"
D_MUTED     = "#8b949e"
D_ACCENT    = "#58a6ff"
D_BORDER    = "#30363d"
D_BTN       = "#30363d"
D_BTN_H     = "#444c56"
D_PROG_BG   = "#30363d"
D_PROG_FG   = "#238636"
D_PROG_SEL  = "#58a6ff"
D_FAIL      = "#f85149"

_SHARED_CSS = f"""
    QScrollArea, QScrollArea > QWidget > QWidget {{
        background-color: {D_BG};
    }}
    QScrollBar:vertical {{
        background: {D_BG}; width: 8px; border: none;
    }}
    QScrollBar::handle:vertical {{
        background: {D_BTN}; border-radius: 4px; min-height: 24px;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0;
    }}
"""


def _lbl_css(fg: str) -> str:
    return f"color: {fg}; background-color: transparent;"


# ── Video-info formatting (resolution · aspect · duration) ────────────────────

_COMMON_ASPECTS = [(16, 9), (9, 16), (4, 3), (3, 4), (1, 1), (21, 9), (3, 2), (2, 3)]


def _aspect_label(w: int, h: int) -> str:
    if not w or not h:
        return ""
    ratio = w / h
    aw, ah = min(_COMMON_ASPECTS, key=lambda a: abs(a[0] / a[1] - ratio))
    if abs(aw / ah - ratio) <= 0.04:
        return f"{aw}:{ah}"
    g = gcd(w, h) or 1
    return f"{w // g}:{h // g}"


def _fmt_duration(sec: float) -> str:
    total = int(sec or 0)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _info_text(width: int | None, height: int | None, duration: float | None) -> str:
    if not width or not height:
        return "…"
    parts = [f"{width}×{height}"]
    asp = _aspect_label(width, height)
    if asp:
        parts.append(asp)
    if duration:
        parts.append(_fmt_duration(duration))
    return "  ·  ".join(parts)


# ── Background ffprobe for a single row ───────────────────────────────────────

class _RowProbeSignals(QObject):
    done = Signal(int, int, int, float)  # vid_id, width, height, duration


class _RowProbeTask(QRunnable):
    def __init__(self, vid_id: int, path: str) -> None:
        super().__init__()
        self.signals = _RowProbeSignals()
        self._vid_id = vid_id
        self._path = path

    def run(self) -> None:
        try:
            from uploader.ffmpeg.probe import run_ffprobe
            pr = run_ffprobe(self._path)
            # Store display (rotation-corrected) dimensions.
            self.signals.done.emit(self._vid_id, pr.effective_width, pr.effective_height, pr.duration)
        except Exception:
            pass


def _btn_css(fg: str = D_TEXT, bg: str = D_BTN, bg_h: str = D_BTN_H) -> str:
    return (
        f"QPushButton {{ color: {fg}; background-color: {bg};"
        f" border: 1px solid {D_BORDER}; border-radius: 3px; padding: 1px 4px; }}"
        f"QPushButton:hover {{ background-color: {bg_h}; }}"
        f"QPushButton:disabled {{ color: {D_MUTED}; }}"
    )


def _prog_css(chunk: str = D_PROG_FG) -> str:
    return (
        f"QProgressBar {{ background-color: {D_PROG_BG}; border: none; border-radius: 3px; }}"
        f"QProgressBar::chunk {{ background-color: {chunk}; border-radius: 3px; }}"
    )


# ── Video row ────────────────────────────────────────────────────────────────

class _VideoRow(QWidget):
    clicked         = Signal(int)           # left-click, no modifier
    shift_clicked   = Signal(int)           # left-click + Shift
    context_request = Signal(int, str, object)  # right-click: (vid_id, status, QPoint)
    action_clicked  = Signal(int, str)      # quick-action btn: (vid_id, status)

    def __init__(self, video: BulkVideo, parent=None) -> None:
        super().__init__(parent)
        self._video_id = video.id
        self._status   = video.status
        self._selected = False
        self.setObjectName("VideoRow")
        self.setAutoFillBackground(True)
        self._build(video)
        self._paint(D_ROW)

    def _build(self, video: BulkVideo) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(6)

        self._sel_bar = QFrame()
        self._sel_bar.setFixedWidth(3)
        self._sel_bar.setFrameShape(QFrame.Shape.NoFrame)
        self._sel_bar.setStyleSheet("background-color: transparent;")
        layout.addWidget(self._sel_bar)

        self._icon_lbl = QLabel(STATUS_ICONS.get(video.status, "?"))
        self._icon_lbl.setFixedWidth(18)
        layout.addWidget(self._icon_lbl)

        # Orientation marker — shows a badge for vertical (Shorts / 9:16) videos
        self._db_vertical = video.is_vertical
        self._orient_lbl = QLabel("")
        self._orient_lbl.setFixedWidth(18)
        self._orient_lbl.setToolTip("Вертикальное видео (9:16)")
        layout.addWidget(self._orient_lbl)

        name = Path(video.file_path).name
        self._name_lbl = QLabel(name)
        self._name_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._name_lbl.setToolTip(video.file_path)
        layout.addWidget(self._name_lbl)

        # Resolution · aspect · duration (filled lazily by a background ffprobe).
        # Fixed width so the values line up as a column across all rows.
        self._info_lbl = QLabel(_info_text(video.width, video.height, video.duration))
        self._info_lbl.setFixedWidth(180)
        self._info_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self._info_lbl)
        self._apply_orientation(video.width, video.height)

        self._progress = QProgressBar()
        self._progress.setFixedWidth(80)
        self._progress.setFixedHeight(8)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setTextVisible(False)
        self._progress.setVisible(video.status in (VIDEO_STATUS_ENCODING, VIDEO_STATUS_UPLOADING))
        layout.addWidget(self._progress)

        self._status_lbl = QLabel(STATUS_LABELS.get(video.status, video.status))
        self._status_lbl.setFixedWidth(96)
        self._status_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self._status_lbl)

        # Quick-action button (status-dependent)
        self._action_btn = QPushButton()
        self._action_btn.setFixedWidth(26)
        self._action_btn.clicked.connect(lambda: self.action_clicked.emit(self._video_id, self._status))
        layout.addWidget(self._action_btn)
        self._refresh_action_btn()

    def _refresh_action_btn(self) -> None:
        info = _ACTION_BTN.get(self._status)
        if info:
            lbl, tip = info
            self._action_btn.setText(lbl)
            self._action_btn.setToolTip(tip)
            self._action_btn.setEnabled(True)
            self._action_btn.setVisible(True)
        else:
            self._action_btn.setText("")
            self._action_btn.setVisible(False)

    # ------------------------------------------------------------------ events

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.context_request.emit(
                self._video_id, self._status, event.globalPosition().toPoint()
            )
        elif event.button() == Qt.MouseButton.LeftButton:
            if QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.shift_clicked.emit(self._video_id)
            else:
                self.clicked.emit(self._video_id)
        super().mousePressEvent(event)

    # ------------------------------------------------------------------ painting

    def _paint(self, bg: str) -> None:
        is_sel  = self._selected
        is_fail = self._status == VIDEO_STATUS_FAILED
        fg_sec  = D_ACCENT if is_sel else (D_FAIL if is_fail else D_MUTED)
        prog    = D_PROG_SEL if is_sel else D_PROG_FG

        self.setStyleSheet(f"QWidget#VideoRow {{ background-color: {bg}; }}")
        self._icon_lbl.setStyleSheet(_lbl_css(D_FAIL if is_fail else D_ACCENT))
        self._orient_lbl.setStyleSheet(_lbl_css(D_ACCENT))
        self._name_lbl.setStyleSheet(_lbl_css(D_TEXT))
        self._status_lbl.setStyleSheet(_lbl_css(fg_sec))
        self._info_lbl.setStyleSheet(_lbl_css(D_MUTED))
        self._action_btn.setStyleSheet(_btn_css())
        self._progress.setStyleSheet(_prog_css(prog))

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._sel_bar.setStyleSheet(
            f"background-color: {D_ACCENT};" if selected else "background-color: transparent;"
        )
        self._paint(D_ROW_SEL if selected else D_ROW)

    def enterEvent(self, event) -> None:
        if not self._selected:
            self.setStyleSheet(f"QWidget#VideoRow {{ background-color: {D_ROW_HOVER}; }}")
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if not self._selected:
            self.setStyleSheet(f"QWidget#VideoRow {{ background-color: {D_ROW}; }}")
        super().leaveEvent(event)

    # ------------------------------------------------------------------ status/progress

    @property
    def status(self) -> str:
        return self._status

    def set_info(self, width: int, height: int, duration: float) -> None:
        self._info_lbl.setText(_info_text(width, height, duration))
        self._apply_orientation(width, height)

    def _apply_orientation(self, width: int | None, height: int | None) -> None:
        """Prefer the user/DB flag; fall back to probed dimensions."""
        vert = self._db_vertical
        if vert is None and width and height:
            vert = height > width
        self._orient_lbl.setText("📱" if vert else "")

    def update_status(self, status: str) -> None:
        self._status = status
        self._icon_lbl.setText(STATUS_ICONS.get(status, "?"))
        self._status_lbl.setText(STATUS_LABELS.get(status, status))
        active = status in (VIDEO_STATUS_ENCODING, VIDEO_STATUS_UPLOADING)
        self._progress.setVisible(active)
        if not active:
            self._progress.setValue(0)
        self._refresh_action_btn()
        self._paint(D_ROW_SEL if self._selected else D_ROW)

    _STAGE_RU = {
        "renditions": "рендер",
        "hls":        "HLS",
        "trailer":    "трейлер",
        "screenshots":"скрины",
        "upload":     "загрузка",
    }

    def update_progress(self, stage: str, pct: float) -> None:
        self._progress.setVisible(True)
        val = int(pct * 100)
        self._progress.setValue(val)
        self._status_lbl.setText(f"{self._STAGE_RU.get(stage, stage)} {val}%")


# ── Actor group ──────────────────────────────────────────────────────────────

class _ActorGroup(QWidget):
    video_clicked       = Signal(int)
    video_shift_clicked = Signal(int)
    video_context       = Signal(int, str, object)  # vid_id, status, pos
    video_action        = Signal(int, str)           # vid_id, current_status
    actor_context       = Signal(int, object)        # actor_id, pos

    def __init__(self, actor_id: int, actor_name: str, videos: list[BulkVideo], parent=None) -> None:
        super().__init__(parent)
        self._actor_id = actor_id
        self._rows: dict[int, _VideoRow] = {}
        self._collapsed = False
        self._build(actor_name, videos)

    def _build(self, actor_name: str, videos: list[BulkVideo]) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._header = QWidget()
        self._header.setAutoFillBackground(True)
        self._header.setStyleSheet(
            f"QWidget {{ background-color: {D_HDR}; border-bottom: 1px solid {D_BORDER}; }}"
            f"QLabel {{ color: {D_TEXT}; background-color: transparent; font-weight: bold; }}"
            f"QPushButton {{ color: {D_MUTED}; background-color: transparent; border: none; }}"
            f"QPushButton:hover {{ color: {D_TEXT}; }}"
        )
        self._header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._header.customContextMenuRequested.connect(
            lambda pos: self.actor_context.emit(self._actor_id, self._header.mapToGlobal(pos))
        )

        hl = QHBoxLayout(self._header)
        hl.setContentsMargins(8, 6, 8, 6)

        self._toggle_btn = QPushButton("▼")
        self._toggle_btn.setFixedWidth(18)
        self._toggle_btn.setFlat(True)
        self._toggle_btn.clicked.connect(self._toggle)
        hl.addWidget(self._toggle_btn)

        lbl = QLabel(actor_name)
        hl.addWidget(lbl)

        self._count_lbl = QLabel(f"  {len(videos)} видео")
        self._count_lbl.setStyleSheet(
            f"color: {D_MUTED}; background-color: transparent; font-weight: normal;"
        )
        hl.addWidget(self._count_lbl)
        hl.addStretch()
        root.addWidget(self._header)

        self._body = QWidget()
        self._body.setAutoFillBackground(True)
        self._body.setStyleSheet(f"background-color: {D_BG};")
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(12, 0, 0, 0)
        self._body_layout.setSpacing(0)
        for v in videos:
            self._add_row(v)
        root.addWidget(self._body)

    def _add_row(self, video: BulkVideo) -> None:
        row = _VideoRow(video)
        row.clicked.connect(self.video_clicked)
        row.shift_clicked.connect(self.video_shift_clicked)
        row.context_request.connect(self.video_context)
        row.action_clicked.connect(self.video_action)
        self._body_layout.addWidget(row)
        self._rows[video.id] = row

    def _toggle(self) -> None:
        self._collapsed = not self._collapsed
        self._body.setVisible(not self._collapsed)
        self._toggle_btn.setText("▶" if self._collapsed else "▼")

    # ------------------------------------------------------------------ public

    def video_ids(self) -> list[int]:
        return list(self._rows.keys())

    def video_ids_by_status(self, *statuses: str) -> list[int]:
        return [vid for vid, row in self._rows.items() if row.status in statuses]

    def get_video_status(self, vid_id: int) -> str | None:
        row = self._rows.get(vid_id)
        return row.status if row else None

    def set_row_selected(self, vid_id: int, selected: bool) -> None:
        if vid_id in self._rows:
            self._rows[vid_id].set_selected(selected)

    def update_status(self, vid_id: int, status: str) -> None:
        if vid_id in self._rows:
            self._rows[vid_id].update_status(status)

    def set_video_info(self, vid_id: int, width: int, height: int, duration: float) -> None:
        if vid_id in self._rows:
            self._rows[vid_id].set_info(width, height, duration)

    def update_progress(self, vid_id: int, stage: str, pct: float) -> None:
        if vid_id in self._rows:
            self._rows[vid_id].update_progress(stage, pct)

    def remove_video(self, vid_id: int) -> bool:
        row = self._rows.pop(vid_id, None)
        if row is None:
            return False
        row.setParent(None)
        row.deleteLater()
        self._count_lbl.setText(f"  {len(self._rows)} видео")
        return True

    def is_empty(self) -> bool:
        return len(self._rows) == 0


# ── Queue widget ─────────────────────────────────────────────────────────────

_LANG_LABELS: dict[str, str] = {"ru": "Русский (ru)", "en": "English (en)"}

_MENU_CSS = (
    f"QMenu {{ background-color: {D_HDR}; color: {D_TEXT}; border: 1px solid {D_BORDER}; }}"
    f"QMenu::item:selected {{ background-color: {D_ROW_SEL}; }}"
    f"QMenu::separator {{ background-color: {D_BORDER}; height: 1px; margin: 2px 4px; }}"
)


class QueueWidget(QWidget):
    # Editing / selection
    video_selected          = Signal(int)       # open in enrichment panel

    # Bulk operations — lists of vid_ids
    encode_requested        = Signal(list)      # list[int]
    upload_requested        = Signal(list, bool) # list[int], publish
    publish_requested       = Signal(list)      # list[int]
    reset_requested         = Signal(list)      # list[int] — reset to queued

    # Deletion
    videos_delete_requested = Signal(list)      # list[int]
    actor_delete_requested  = Signal(int)       # actor_id

    # Cancel current worker
    cancel_requested        = Signal()

    # Fill titles from filenames
    fill_titles_requested   = Signal(int, str)  # actor_id, lang code — whole folder
    fill_titles_videos_requested = Signal(list, str)  # vid_ids, lang code — selected files

    # Bulk taxonomy assignment for a whole folder
    set_taxonomy_requested  = Signal(int)       # actor_id

    def __init__(self, queue: BulkQueue, parent=None) -> None:
        super().__init__(parent)
        self._queue = queue
        self._groups: dict[int, _ActorGroup] = {}
        self._ordered_ids: list[int] = []
        self._selected_ids: set[int] = set()
        self._last_clicked_id: int | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(_SHARED_CSS)

        self._content = QWidget()
        self._content.setAutoFillBackground(True)
        self._content.setStyleSheet(f"background-color: {D_BG};")
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(1)
        self._content_layout.addStretch()

        scroll.setWidget(self._content)
        root.addWidget(scroll)

    # ------------------------------------------------------------------ refresh

    def refresh(self) -> None:
        self._groups.clear()
        self._selected_ids.clear()
        self._ordered_ids.clear()
        self._last_clicked_id = None

        while self._content_layout.count() > 1:
            item = self._content_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        for actor in self._queue.list_actors():
            videos = self._queue.list_videos(actor_id=actor.id)
            if not videos:
                continue
            group = _ActorGroup(actor.id, actor.name, videos)
            group.video_clicked.connect(self._on_row_clicked)
            group.video_shift_clicked.connect(self._on_row_shift_clicked)
            group.video_context.connect(self._on_video_context)
            group.video_action.connect(self._on_video_action)
            group.actor_context.connect(self._on_actor_context)
            self._groups[actor.id] = group
            self._content_layout.insertWidget(self._content_layout.count() - 1, group)
            self._ordered_ids.extend(v.id for v in videos)
            # Lazily probe any video whose resolution/duration isn't cached yet.
            for v in videos:
                if not (v.width and v.height):
                    self._probe_row(v.id, v.file_path)

    # ------------------------------------------------------------------ lazy probe

    def _probe_row(self, vid_id: int, path: str) -> None:
        from uploader.utils.qt_guard import retain
        task = _RowProbeTask(vid_id, path)
        task.signals.done.connect(self._on_row_probed)
        retain(self, task)
        QThreadPool.globalInstance().start(task)

    def _on_row_probed(self, vid_id: int, width: int, height: int, duration: float) -> None:
        self._queue.update_video(vid_id, width=width, height=height, duration=duration)
        for group in self._groups.values():
            group.set_video_info(vid_id, width, height, duration)

    # ------------------------------------------------------------------ selection

    def _set_selection(self, ids: set[int]) -> None:
        changed = self._selected_ids.symmetric_difference(ids)
        self._selected_ids = ids
        for vid_id in changed:
            for group in self._groups.values():
                group.set_row_selected(vid_id, vid_id in ids)

    def _on_row_clicked(self, vid_id: int) -> None:
        self._set_selection({vid_id})
        self._last_clicked_id = vid_id
        self.video_selected.emit(vid_id)

    def _on_row_shift_clicked(self, vid_id: int) -> None:
        if self._last_clicked_id is None or self._last_clicked_id not in self._ordered_ids:
            self._on_row_clicked(vid_id)
            return
        try:
            a = self._ordered_ids.index(self._last_clicked_id)
            b = self._ordered_ids.index(vid_id)
        except ValueError:
            self._on_row_clicked(vid_id)
            return
        lo, hi = min(a, b), max(a, b)
        self._set_selection(set(self._ordered_ids[lo:hi + 1]))

    def deselect_all(self) -> None:
        self._set_selection(set())

    def _get_video_status(self, vid_id: int) -> str | None:
        for group in self._groups.values():
            s = group.get_video_status(vid_id)
            if s is not None:
                return s
        return None

    # ------------------------------------------------------------------ quick-action button

    def _on_video_action(self, vid_id: int, status: str) -> None:
        if status == VIDEO_STATUS_QUEUED:
            self.encode_requested.emit([vid_id])
        elif status == VIDEO_STATUS_FAILED:
            self.reset_requested.emit([vid_id])
            self.encode_requested.emit([vid_id])
        elif status == VIDEO_STATUS_ENCODED:
            self.upload_requested.emit([vid_id], False)
        elif status == VIDEO_STATUS_READY:
            self.publish_requested.emit([vid_id])

    # ------------------------------------------------------------------ video context menu

    def _on_video_context(self, vid_id: int, status: str, pos) -> None:
        if vid_id not in self._selected_ids:
            self._set_selection({vid_id})
            self._last_clicked_id = vid_id

        n = len(self._selected_ids)
        menu = QMenu(self)
        menu.setStyleSheet(_MENU_CSS)

        if n == 1:
            # ── Publish = upload + publish in one step ──
            pub_top_act = QAction("⬆✔  Опубликовать", self)
            pub_top_act.setToolTip("Загрузить на сервер и опубликовать")
            pub_top_act.triggered.connect(lambda: self.upload_requested.emit([vid_id], True))
            menu.addAction(pub_top_act)
            menu.addSeparator()

            # ── Status-dependent actions ──
            active = status in (VIDEO_STATUS_ENCODING, VIDEO_STATUS_UPLOADING)

            if active:
                stop_act = QAction("⏸  Остановить обработку", self)
                stop_act.triggered.connect(self.cancel_requested)
                menu.addAction(stop_act)

            if status == VIDEO_STATUS_QUEUED:
                enc_act = QAction("▶  Кодировать", self)
                enc_act.triggered.connect(lambda: self.encode_requested.emit([vid_id]))
                menu.addAction(enc_act)

            if status == VIDEO_STATUS_FAILED:
                retry_act = QAction("↺  Повторить (сбросить и кодировать)", self)
                retry_act.triggered.connect(lambda: (
                    self.reset_requested.emit([vid_id]),
                    self.encode_requested.emit([vid_id]),
                ))
                menu.addAction(retry_act)
                reset_act = QAction("↺  Сбросить статус (без запуска)", self)
                reset_act.triggered.connect(lambda: self.reset_requested.emit([vid_id]))
                menu.addAction(reset_act)

            if status == VIDEO_STATUS_ENCODED:
                upl_act = QAction("⬆  Загрузить", self)
                upl_act.triggered.connect(lambda: self.upload_requested.emit([vid_id], False))
                menu.addAction(upl_act)
                upl_pub_act = QAction("⬆✔  Загрузить и опубликовать", self)
                upl_pub_act.triggered.connect(lambda: self.upload_requested.emit([vid_id], True))
                menu.addAction(upl_pub_act)
                menu.addSeparator()
                reenc_act = QAction("↺  Кодировать повторно", self)
                reenc_act.triggered.connect(lambda: (
                    self.reset_requested.emit([vid_id]),
                    self.encode_requested.emit([vid_id]),
                ))
                menu.addAction(reenc_act)

            menu.addSeparator()

        else:
            # ── Multi-selection actions ──
            statuses = {v: self._get_video_status(v) for v in self._selected_ids}

            can_encode  = [v for v, s in statuses.items() if s in (VIDEO_STATUS_QUEUED, VIDEO_STATUS_FAILED)]
            can_upload  = [v for v, s in statuses.items() if s == VIDEO_STATUS_ENCODED]
            can_publish = [v for v, s in statuses.items() if s == VIDEO_STATUS_READY]
            can_reset   = [v for v, s in statuses.items() if s == VIDEO_STATUS_FAILED]

            if can_encode:
                enc_act = QAction(f"▶  Кодировать выбранные ({len(can_encode)})", self)
                enc_act.triggered.connect(lambda: self.encode_requested.emit(can_encode))
                menu.addAction(enc_act)
            if can_upload:
                upl_act = QAction(f"⬆  Загрузить выбранные ({len(can_upload)})", self)
                upl_act.triggered.connect(lambda: self.upload_requested.emit(can_upload, False))
                menu.addAction(upl_act)
                upl_pub_act = QAction(f"⬆✔  Загрузить и опубликовать ({len(can_upload)})", self)
                upl_pub_act.triggered.connect(lambda: self.upload_requested.emit(can_upload, True))
                menu.addAction(upl_pub_act)
            if can_publish:
                pub_act = QAction(f"✔  Опубликовать выбранные ({len(can_publish)})", self)
                pub_act.triggered.connect(lambda: self.publish_requested.emit(can_publish))
                menu.addAction(pub_act)
            if can_reset:
                rst_act = QAction(f"↺  Сбросить ошибки ({len(can_reset)})", self)
                rst_act.triggered.connect(lambda: self.reset_requested.emit(can_reset))
                menu.addAction(rst_act)

            menu.addSeparator()

        # ── Fill title from filename (selected files) ──
        ids_for_fill = list(self._selected_ids)
        fill_menu = menu.addMenu(
            "📝  Заполнить название из файла"
            + (f" ({n})" if n > 1 else "")
        )
        fill_menu.setStyleSheet(_MENU_CSS)
        for lang, label in _LANG_LABELS.items():
            act = QAction(label, self)
            act.triggered.connect(
                lambda _c=False, _ids=ids_for_fill, _l=lang:
                    self.fill_titles_videos_requested.emit(_ids, _l)
            )
            fill_menu.addAction(act)
        menu.addSeparator()

        # ── Delete (always last) ──
        ids_to_del = list(self._selected_ids)
        del_act = QAction(
            f"🗑  Удалить выбранные ({n})" if n > 1 else "🗑  Удалить видео",
            self,
        )
        del_act.triggered.connect(lambda: self.videos_delete_requested.emit(ids_to_del))
        menu.addAction(del_act)

        menu.exec(pos)

    # ------------------------------------------------------------------ actor context menu

    def _on_actor_context(self, actor_id: int, pos) -> None:
        group = self._groups.get(actor_id)
        if group is None:
            return

        menu = QMenu(self)
        menu.setStyleSheet(_MENU_CSS)

        # ── Selection ──
        sel_all = QAction("☑  Выбрать все видео актёра", self)
        sel_all.triggered.connect(lambda: self._select_actor_videos(actor_id))
        menu.addAction(sel_all)
        menu.addSeparator()

        # ── Per-status batch operations ──
        queued_ids  = group.video_ids_by_status(VIDEO_STATUS_QUEUED, VIDEO_STATUS_FAILED)
        encoded_ids = group.video_ids_by_status(VIDEO_STATUS_ENCODED)
        failed_ids  = group.video_ids_by_status(VIDEO_STATUS_FAILED)
        ready_ids   = group.video_ids_by_status(VIDEO_STATUS_READY)

        if queued_ids:
            enc_all = QAction(f"▶  Кодировать незакодированные ({len(queued_ids)})", self)
            enc_all.triggered.connect(lambda: self.encode_requested.emit(queued_ids))
            menu.addAction(enc_all)
        if encoded_ids:
            upl_all = QAction(f"⬆  Загрузить закодированные ({len(encoded_ids)})", self)
            upl_all.triggered.connect(lambda: self.upload_requested.emit(encoded_ids, False))
            menu.addAction(upl_all)
            upl_pub_all = QAction(f"⬆✔  Загрузить и опубликовать ({len(encoded_ids)})", self)
            upl_pub_all.triggered.connect(lambda: self.upload_requested.emit(encoded_ids, True))
            menu.addAction(upl_pub_all)
        if ready_ids:
            pub_all = QAction(f"✔  Опубликовать готовые ({len(ready_ids)})", self)
            pub_all.triggered.connect(lambda: self.publish_requested.emit(ready_ids))
            menu.addAction(pub_all)
        if failed_ids:
            rst_all = QAction(f"↺  Сбросить все ошибки ({len(failed_ids)})", self)
            rst_all.triggered.connect(lambda: self.reset_requested.emit(failed_ids))
            menu.addAction(rst_all)

        menu.addSeparator()

        # ── Delete ──
        del_videos = QAction("🗑  Удалить все видео актёра", self)
        del_videos.triggered.connect(lambda: self.videos_delete_requested.emit(group.video_ids()))
        menu.addAction(del_videos)

        del_actor = QAction("🗑  Удалить актёра и все видео", self)
        del_actor.triggered.connect(lambda: self.actor_delete_requested.emit(actor_id))
        menu.addAction(del_actor)

        menu.addSeparator()

        # ── Fill titles from filenames (all videos in folder) ──
        fill_menu = menu.addMenu("📝  Заполнить название из файла (все видео)")
        fill_menu.setStyleSheet(_MENU_CSS)
        for lang, label in _LANG_LABELS.items():
            act = QAction(label, self)
            act.triggered.connect(
                lambda _c=False, _aid=actor_id, _l=lang: self.fill_titles_requested.emit(_aid, _l)
            )
            fill_menu.addAction(act)

        # ── Bulk taxonomy: tags / studios / categories for all videos ──
        tax_act = QAction("🏷  Установить теги / студии / категории…", self)
        tax_act.setToolTip("Назначить теги, студии и категории всем видео в папке")
        tax_act.triggered.connect(lambda: self.set_taxonomy_requested.emit(actor_id))
        menu.addAction(tax_act)

        menu.exec(pos)

    def _select_actor_videos(self, actor_id: int) -> None:
        group = self._groups.get(actor_id)
        if group:
            self._set_selection(self._selected_ids | set(group.video_ids()))

    # ------------------------------------------------------------------ external updates

    def update_status(self, vid_id: int, status: str) -> None:
        for group in self._groups.values():
            group.update_status(vid_id, status)

    def update_progress(self, vid_id: int, stage: str, pct: float) -> None:
        for group in self._groups.values():
            group.update_progress(vid_id, stage, pct)

    def remove_video(self, vid_id: int) -> None:
        self._selected_ids.discard(vid_id)
        if vid_id in self._ordered_ids:
            self._ordered_ids.remove(vid_id)
        for actor_id, group in list(self._groups.items()):
            if group.remove_video(vid_id):
                if group.is_empty():
                    group.setParent(None)
                    group.deleteLater()
                    del self._groups[actor_id]
                break
