"""Server-side video search pickers for collections (pinned_videos, cover_video).

Unlike SearchableMultiSelect (which filters a preloaded client-side list), these
query `/admin/videos/?q=` on a background thread as the user types — the catalog
can hold thousands of videos. Selected items persist independently of the current
search results so a previously-chosen video is never lost when the results change.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from uploader.api.client import ApiClient

log = logging.getLogger(__name__)

_SEARCH_LIMIT = 50
_DEBOUNCE_MS = 350


class _VideoSearchThread(QThread):
    done = Signal(list)  # list[tuple[int, str]]

    def __init__(self, api: ApiClient, q: str, parent=None) -> None:
        super().__init__(parent)
        self._api = api
        self._q = q

    def run(self) -> None:
        try:
            resp = self._api.get_videos(q=self._q, limit=_SEARCH_LIMIT)
            self.done.emit([(v.id, v.title or f"#{v.id}") for v in resp.results])
        except Exception:
            self.done.emit([])


class _VideoResolveThread(QThread):
    done = Signal(int, str)  # video_id, title

    def __init__(self, api: ApiClient, video_id: int, parent=None) -> None:
        super().__init__(parent)
        self._api = api
        self._id = video_id

    def run(self) -> None:
        title = ""
        try:
            title = self._api.get_video(self._id).title or ""
        except Exception:
            title = ""
        self.done.emit(self._id, title)


class VideoSearchMultiSelect(QWidget):
    """Multi-select video picker backed by server-side search (pinned_videos)."""

    selection_changed = Signal(list)  # list[int]

    def __init__(self, api: ApiClient, label: str = "", parent=None) -> None:
        super().__init__(parent)
        self._api = api
        self._selected: dict[int, str] = {}          # id -> display title
        self._results: list[tuple[int, str]] = []
        self._threads: list[QThread] = []            # pin running threads (GC safety)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        if label:
            layout.addWidget(QLabel(f"<b>{label}</b>"))

        self._search = QLineEdit()
        self._search.setPlaceholderText("Поиск видео по названию...")
        self._search.textChanged.connect(self._on_search_changed)
        layout.addWidget(self._search)

        self._list = QListWidget()
        self._list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self._list.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self._list)

        self._status = QLabel("")
        layout.addWidget(self._status)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.timeout.connect(self._run_search)

    # ----- public API -----
    def get_selected_ids(self) -> list[int]:
        return list(self._selected.keys())

    def selected_ids(self) -> list[int]:
        return self.get_selected_ids()

    def set_selected_ids(self, ids: list[int], titles: dict[int, str] | None = None) -> None:
        titles = titles or {}
        self._selected = {i: titles.get(i, f"Видео #{i}") for i in ids}
        self._rebuild()

    # ----- internal -----
    def _on_search_changed(self) -> None:
        self._debounce.start(_DEBOUNCE_MS)

    def _run_search(self) -> None:
        q = self._search.text().strip()
        if not q:
            self._results = []
            self._status.setText("")
            self._rebuild()
            return
        self._status.setText("Поиск...")
        t = _VideoSearchThread(self._api, q)
        t.done.connect(self._on_results)
        t.finished.connect(lambda _t=t: self._drop_thread(_t))
        self._threads.append(t)
        t.start()

    def _on_results(self, results: list) -> None:
        self._results = results
        for vid, title in results:        # improve stored titles for selected items
            if vid in self._selected:
                self._selected[vid] = title
        self._status.setText(f"Найдено: {len(results)}")
        self._rebuild()

    def _rebuild(self) -> None:
        self._list.blockSignals(True)
        self._list.clear()
        result_ids = {vid for vid, _ in self._results}
        rows = list(self._results)
        # keep already-selected videos visible even if outside current results
        for vid, title in self._selected.items():
            if vid not in result_ids:
                rows.append((vid, title))
        seen: set[int] = set()
        for vid, title in rows:
            if vid in seen:
                continue
            seen.add(vid)
            it = QListWidgetItem(title)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if vid in self._selected else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, vid)
            self._list.addItem(it)
        self._list.blockSignals(False)

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        vid = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self._selected[vid] = item.text()
        else:
            self._selected.pop(vid, None)
        self.selection_changed.emit(list(self._selected.keys()))

    def _drop_thread(self, t: QThread) -> None:
        if t in self._threads:
            self._threads.remove(t)


class VideoSearchPicker(QWidget):
    """Single video picker backed by server-side search (cover_video)."""

    value_changed = Signal()

    def __init__(self, api: ApiClient, label: str = "", parent=None) -> None:
        super().__init__(parent)
        self._api = api
        self._value_id: int | None = None
        self._threads: list[QThread] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        if label:
            layout.addWidget(QLabel(f"<b>{label}</b>"))

        cur_row = QHBoxLayout()
        self._current_lbl = QLabel("— не выбрано —")
        cur_row.addWidget(self._current_lbl, stretch=1)
        clear_btn = QPushButton("✕")
        clear_btn.setFixedWidth(28)
        clear_btn.setToolTip("Очистить")
        clear_btn.clicked.connect(lambda: self.set_value(None))
        cur_row.addWidget(clear_btn)
        layout.addLayout(cur_row)

        self._search = QLineEdit()
        self._search.setPlaceholderText("Поиск видео по названию...")
        self._search.textChanged.connect(self._on_search_changed)
        layout.addWidget(self._search)

        self._list = QListWidget()
        self._list.setMaximumHeight(140)
        self._list.itemClicked.connect(self._on_item_clicked)
        layout.addWidget(self._list)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.timeout.connect(self._run_search)

    # ----- public API -----
    def value(self) -> int | None:
        return self._value_id

    def set_value(self, video_id: int | None, title: str | None = None) -> None:
        self._value_id = video_id
        if video_id is None:
            self._current_lbl.setText("— не выбрано —")
        elif title:
            self._current_lbl.setText(title)
        else:
            self._current_lbl.setText(f"Видео #{video_id}")
            t = _VideoResolveThread(self._api, video_id)   # resolve real title async
            t.done.connect(self._on_resolved)
            t.finished.connect(lambda _t=t: self._drop_thread(_t))
            self._threads.append(t)
            t.start()
        self.value_changed.emit()

    # ----- internal -----
    def _on_resolved(self, vid: int, title: str) -> None:
        if vid == self._value_id and title:
            self._current_lbl.setText(title)

    def _on_search_changed(self) -> None:
        self._debounce.start(_DEBOUNCE_MS)

    def _run_search(self) -> None:
        q = self._search.text().strip()
        if not q:
            self._list.clear()
            return
        t = _VideoSearchThread(self._api, q)
        t.done.connect(self._on_results)
        t.finished.connect(lambda _t=t: self._drop_thread(_t))
        self._threads.append(t)
        t.start()

    def _on_results(self, results: list) -> None:
        self._list.clear()
        for vid, title in results:
            it = QListWidgetItem(title)
            it.setData(Qt.ItemDataRole.UserRole, vid)
            self._list.addItem(it)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        self.set_value(item.data(Qt.ItemDataRole.UserRole), item.text())

    def _drop_thread(self, t: QThread) -> None:
        if t in self._threads:
            self._threads.remove(t)
