"""Shared widgets for actor attribute pickers (country, body_type, etc.)."""
from __future__ import annotations

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QPushButton, QWidget

from uploader.api.client import ApiClient
from uploader.api.models import TagItem

ATTR_FIELDS: list[tuple[str, str]] = [
    ("country",    "Страна"),
    ("body_type",  "Телосложение"),
    ("bra_size",   "Размер бюстгальтера"),
    ("boobs_type", "Тип груди"),
    ("hair_color", "Цвет волос"),
    ("eye_color",  "Цвет глаз"),
    ("ethnicity",  "Этническая принадлежность"),
]


# ── Async loaders ────────────────────────────────────────────────────────────

class _AttrLoadSignals(QObject):
    done = Signal(str, object)   # kind, list[TagItem]


class AttrLoader(QRunnable):
    """Load attribute tags for all 6 kinds sequentially (avoids parallel SSL crash)."""

    def __init__(self, api: ApiClient) -> None:
        super().__init__()
        self.signals = _AttrLoadSignals()
        self._api = api

    def run(self) -> None:
        for kind, _ in ATTR_FIELDS:
            try:
                tags = self._api.get_tags(kind=kind)
                self.signals.done.emit(kind, tags)
            except Exception:
                pass


class _SingleSignals(QObject):
    loaded = Signal(object)   # list[TagItem]


class _SingleAttrLoader(QRunnable):
    def __init__(self, api: ApiClient, kind: str) -> None:
        super().__init__()
        self.signals = _SingleSignals()
        self._api = api
        self._kind = kind

    def run(self) -> None:
        try:
            self.signals.loaded.emit(self._api.get_tags(kind=self._kind))
        except Exception:
            pass


# ── _AttrPicker ──────────────────────────────────────────────────────────────

class AttrPicker(QWidget):
    """ComboBox + ↻ refresh + ＋ add-new button for one attribute kind."""

    value_changed = Signal()

    def __init__(self, kind: str, api: ApiClient, parent=None) -> None:
        super().__init__(parent)
        self._kind = kind
        self._api = api
        # The value the actor should have selected. Remembered even if the item
        # list hasn't loaded yet, so an async load_items() can apply it later
        # instead of silently dropping the selection (which would wipe the
        # attribute on save).
        self._desired_id: int | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self._combo = QComboBox()
        self._combo.addItem("— не задано —", None)
        self._combo.currentIndexChanged.connect(self._on_index_changed)
        layout.addWidget(self._combo, stretch=1)

        refresh_btn = QPushButton("↻")
        refresh_btn.setFixedWidth(28)
        refresh_btn.setToolTip("Обновить список")
        refresh_btn.clicked.connect(self._refresh)
        layout.addWidget(refresh_btn)

        add_btn = QPushButton("＋")
        add_btn.setFixedWidth(28)
        add_btn.setToolTip("Добавить новый")
        add_btn.clicked.connect(self._add_new)
        layout.addWidget(add_btn)

    def _on_index_changed(self, _idx: int) -> None:
        # A real selection change (user, or _add_new) becomes the new desired
        # value so a later load_items()/refresh keeps it instead of reverting.
        self._desired_id = self._combo.currentData()
        self.value_changed.emit()

    def load_items(self, tags: list[TagItem]) -> None:
        # Re-apply the desired value (set via set_value or a prior selection) once
        # the items exist — this is what fixes the load-order race that dropped
        # the actor's attribute when items arrived after set_value().
        target = self._desired_id
        self._combo.blockSignals(True)
        self._combo.clear()
        self._combo.addItem("— не задано —", None)
        for tag in tags:
            self._combo.addItem(tag.name or tag.slug or str(tag.id), tag.id)
        idx = self._combo.findData(target) if target is not None else 0
        self._combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._combo.blockSignals(False)

    def _refresh(self) -> None:
        # Keep the loader alive until its queued signal is delivered, otherwise PySide6
        # may GC the signals QObject mid-flight → access violation (0xC0000005).
        loader = _SingleAttrLoader(self._api, self._kind)
        loader.signals.loaded.connect(self.load_items)
        loader.signals.loaded.connect(lambda *_a: setattr(self, "_loader_ref", None))
        self._loader_ref = loader
        QThreadPool.globalInstance().start(loader)

    def _add_new(self) -> None:
        from uploader.ui.dialogs.add_tag_dialog import AddTagDialog
        dlg = AddTagDialog(self._api, kind=self._kind, parent=self.window())
        if dlg.exec() and dlg.created_tag:
            tag = dlg.created_tag
            self._combo.addItem(tag.name or tag.slug or str(tag.id), tag.id)
            idx = self._combo.findData(tag.id)
            if idx >= 0:
                self._combo.setCurrentIndex(idx)  # updates _desired_id via signal

    def value(self) -> int | None:
        return self._combo.currentData()

    def set_value(self, tag_id: int | None) -> None:
        # Remember the target even if the item isn't in the combo yet — load_items()
        # will apply it once the list arrives.
        self._desired_id = tag_id
        idx = self._combo.findData(tag_id) if tag_id is not None else 0
        self._combo.blockSignals(True)
        self._combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._combo.blockSignals(False)
