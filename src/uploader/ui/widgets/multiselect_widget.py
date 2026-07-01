from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import Qt, QSize, QTimer, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

log = logging.getLogger(__name__)

# Russian alphabetical order: 'ё' collates right after 'е' (its natural place),
# everything else by case-folded code point (Cyrillic а-я sorts correctly).
_RU_COLLATE = {"ё": "е￿", "Ё": "е￿"}


def _ru_sort_key(name: str) -> str:
    s = (name or "").strip().casefold()
    return "".join(_RU_COLLATE.get(ch, ch) for ch in s)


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
        # Table-grid layout state (set by set_compact / set_expand).
        self._grid_mode: bool = False
        self._grid_min_w: int = 160
        self._grid_max_w: int = 380
        self._grid_row_h: int = 24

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

    def items(self) -> list[tuple[int, str]]:
        """All available (id, name) items currently loaded into the widget."""
        return list(self._items.items())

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

    def _enable_grid(self) -> None:
        """Common config for the alphabetised, column-aligned table grid."""
        self._grid_mode = True
        # TopToBottom flow + wrapping fills each column top→down, then wraps to the
        # next column, so alphabetised tags read down the table instead of across.
        self._list.setFlow(QListWidget.Flow.TopToBottom)
        self._list.setWrapping(True)
        self._list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self._list.setUniformItemSizes(True)
        self._list.setWordWrap(False)
        self._list.setSpacing(2)

    def set_compact(self, item_width: int = 180, max_height: int = 150) -> None:
        """Alphabetised table grid with a capped height."""
        self._enable_grid()
        self._grid_min_w = item_width
        self._grid_row_h = 22
        self._list.setMaximumHeight(max_height)
        self._rebuild_list(list(self._items.items()))

    def set_expand(self, item_width: int = 180) -> None:
        """Alphabetised table grid that stretches to fill all available height.

        Cells are uniform and sized to the widest tag name (capped), so columns
        line up like a table and long names never overlap the next column.
        """
        self._enable_grid()
        self._grid_min_w = item_width
        self._grid_row_h = 24
        self._list.setMaximumHeight(16777215)
        self._list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._rebuild_list(list(self._items.items()))

    # ------------------------------------------------------------------ internal

    def _rebuild_list(self, items: list[tuple[int, str]]) -> None:
        # Always render alphabetically (Russian collation).
        items = sorted(items, key=lambda kv: _ru_sort_key(kv[1]))
        cell = self._grid_cell_size([n for _, n in items]) if self._grid_mode else None
        if cell is not None:
            self._list.setGridSize(cell)
        self._list.blockSignals(True)
        self._list.clear()
        for item_id, name in items:
            list_item = QListWidgetItem(name)
            list_item.setFlags(list_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            state = Qt.CheckState.Checked if item_id in self._selected else Qt.CheckState.Unchecked
            list_item.setCheckState(state)
            list_item.setData(Qt.ItemDataRole.UserRole, item_id)
            if cell is not None:
                # Uniform cell size → aligned columns; long names clip to the cell
                # (full text available via tooltip) so nothing overlaps a neighbour.
                list_item.setSizeHint(cell)
                list_item.setToolTip(name)
            self._list.addItem(list_item)
        self._list.blockSignals(False)

    def _grid_cell_size(self, names: list[str]) -> QSize:
        """Column width = widest name (+ checkbox/padding), clamped to [min, max]."""
        fm = QFontMetrics(self._list.font())
        longest = max((fm.horizontalAdvance(n) for n in names), default=0)
        col_w = max(self._grid_min_w, min(longest + 46, self._grid_max_w))
        return QSize(col_w, self._grid_row_h)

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
