from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer, Signal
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

log = logging.getLogger(__name__)


class SearchableMultiSelect(QWidget):
    """Multi-select widget with search, async loading, and optional Add-new button."""

    selection_changed = Signal(list)  # list[int] of selected ids

    def __init__(
        self,
        label: str = "",
        add_label: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._items: dict[int, str] = {}       # id -> display name
        self._selected: dict[int, str] = {}    # id -> display name
        self._on_add: Callable | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        if label:
            layout.addWidget(QLabel(f"<b>{label}</b>"))

        search_row = QHBoxLayout()
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Поиск...")
        self._search_edit.textChanged.connect(self._on_search_changed)
        search_row.addWidget(self._search_edit)

        if add_label:
            self._add_btn = QPushButton(f"＋ {add_label}")
            self._add_btn.setFixedWidth(120)
            self._add_btn.clicked.connect(self._on_add_clicked)
            search_row.addWidget(self._add_btn)
        else:
            self._add_btn = None

        layout.addLayout(search_row)

        self._list = QListWidget()
        self._list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self._list.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self._list)

        self._debounce_timer = QTimer()
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.timeout.connect(self._apply_filter)

        self._status_label = QLabel("")
        layout.addWidget(self._status_label)

    # ------------------------------------------------------------------ public API

    def set_add_callback(self, cb: Callable) -> None:
        self._on_add = cb

    def load_items(self, items: list[tuple[int, str]]) -> None:
        """items: list of (id, display_name)"""
        self._items = dict(items)
        self._rebuild_list(list(items))

    def add_item(self, item_id: int, display_name: str) -> None:
        self._items[item_id] = display_name
        self._selected[item_id] = display_name
        self._rebuild_list(list(self._items.items()))
        self.selection_changed.emit(list(self._selected.keys()))

    def get_selected_ids(self) -> list[int]:
        return list(self._selected.keys())

    # Alias used by enrichment panel and other callers
    def selected_ids(self) -> list[int]:
        return self.get_selected_ids()

    def set_selected_ids(self, ids: list[int]) -> None:
        self._selected = {i: self._items.get(i, str(i)) for i in ids}
        self._rebuild_list(list(self._items.items()))

    def set_items(self, items: list[tuple[int, str]]) -> None:
        self.load_items(items)

    def set_status(self, text: str) -> None:
        self._status_label.setText(text)

    def set_compact(self, item_width: int = 180, max_height: int = 150) -> None:
        """Display items in a wrapping grid instead of a vertical list."""
        from PySide6.QtCore import QSize
        self._list.setFlow(QListWidget.Flow.LeftToRight)
        self._list.setWrapping(True)
        self._list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self._list.setGridSize(QSize(item_width, 22))
        self._list.setSpacing(1)
        self._list.setMaximumHeight(max_height)

    def set_expand(self, item_width: int = 180) -> None:
        """Flowing wrap layout that stretches to fill all available height.

        Items size to their own content width (no fixed grid), so long tag names
        get a wide enough cell instead of overflowing into the neighbouring column.
        """
        from PySide6.QtCore import QSize
        from PySide6.QtWidgets import QSizePolicy
        self._list.setFlow(QListWidget.Flow.LeftToRight)
        self._list.setWrapping(True)
        self._list.setResizeMode(QListWidget.ResizeMode.Adjust)
        # No setGridSize(): a uniform grid clips long names and makes them overlap
        # the next column. Per-item sizeHint widths flow naturally and wrap.
        self._list.setGridSize(QSize())
        self._list.setUniformItemSizes(False)
        self._list.setWordWrap(False)
        self._list.setSpacing(2)
        self._list.setMaximumHeight(16777215)
        self._list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    # ------------------------------------------------------------------ internal

    def _rebuild_list(self, items: list[tuple[int, str]]) -> None:
        self._list.blockSignals(True)
        self._list.clear()
        for item_id, name in items:
            list_item = QListWidgetItem(name)
            list_item.setFlags(list_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            state = Qt.CheckState.Checked if item_id in self._selected else Qt.CheckState.Unchecked
            list_item.setCheckState(state)
            list_item.setData(Qt.ItemDataRole.UserRole, item_id)
            self._list.addItem(list_item)
        self._list.blockSignals(False)

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        item_id = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self._selected[item_id] = item.text()
        else:
            self._selected.pop(item_id, None)
        self.selection_changed.emit(list(self._selected.keys()))

    def _on_search_changed(self) -> None:
        self._debounce_timer.start(300)

    def _apply_filter(self) -> None:
        q = self._search_edit.text().lower()
        if not q:
            self._rebuild_list(list(self._items.items()))
            return
        filtered = [(k, v) for k, v in self._items.items() if q in v.lower()]
        self._rebuild_list(filtered)

    def _on_add_clicked(self) -> None:
        if self._on_add:
            self._on_add()
