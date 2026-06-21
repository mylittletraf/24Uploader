from __future__ import annotations

import logging

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from uploader.api.client import ApiClient
from uploader.config import AppConfig

log = logging.getLogger(__name__)


class _TechDebtLoader(QThread):
    """Fetches all tech-debt data in parallel categories."""
    videos_missing_tr = Signal(list)
    actors_missing_tr = Signal(list)
    tags_missing_tr = Signal(list)
    categories_missing_tr = Signal(list)
    actors_no_photo = Signal(list)
    tags_no_preview = Signal(list)
    done = Signal()

    def __init__(self, api: ApiClient, parent=None) -> None:
        super().__init__(parent)
        self._api = api

    def run(self) -> None:
        try:
            resp = self._api.get_videos(missing_translations=True, limit=200)
            self.videos_missing_tr.emit(resp.results)
        except Exception as e:
            log.warning("tech debt videos: %s", e)

        try:
            actors = self._api.get_actors(missing_translations=True, limit=200)
            self.actors_missing_tr.emit(actors)
        except Exception as e:
            log.warning("tech debt actors: %s", e)

        try:
            tags = self._api.get_tags(missing_translations=True, is_category=False, limit=200)
            self.tags_missing_tr.emit(tags)
        except Exception as e:
            log.warning("tech debt tags: %s", e)

        try:
            cats = self._api.get_tags(missing_translations=True, is_category=True, limit=200)
            self.categories_missing_tr.emit(cats)
        except Exception as e:
            log.warning("tech debt cats: %s", e)

        try:
            actors_all = self._api.get_actors(limit=500)
            no_photo = [a for a in actors_all if not a.photo]
            self.actors_no_photo.emit(no_photo)
        except Exception as e:
            log.warning("tech debt actors no photo: %s", e)

        try:
            tags_all = self._api.get_tags(is_category=False, limit=500)
            no_prev = [t for t in tags_all if not t.preview_image]
            self.tags_no_preview.emit(no_prev)
        except Exception as e:
            log.warning("tech debt tags no preview: %s", e)

        self.done.emit()


class _DebtSection(QGroupBox):
    """Collapsible section showing a list of entities with missing data."""

    entity_edit_requested = Signal(str, int)

    def __init__(self, title: str, entity_type: str, parent=None) -> None:
        super().__init__(title, parent)
        self._entity_type = entity_type
        self._collapsed = False
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(4, 4, 4, 4)
        self._root.setSpacing(2)

        hdr = QHBoxLayout()
        self._count_lbl = QLabel("Загрузка...")
        hdr.addWidget(self._count_lbl)
        hdr.addStretch()
        toggle = QPushButton("▼")
        toggle.setFixedWidth(24)
        toggle.setFlat(True)
        toggle.clicked.connect(self._toggle)
        hdr.addWidget(toggle)
        self._toggle_btn = toggle
        self._root.addLayout(hdr)

        self._body = QWidget()
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(0, 0, 0, 0)
        self._body_layout.setSpacing(1)
        self._root.addWidget(self._body)

    def populate(self, items: list) -> None:
        # Clear
        while self._body_layout.count():
            item = self._body_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        count = len(items)
        self._count_lbl.setText(f"{count} записей")

        for entity in items[:100]:  # cap display at 100
            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            name = getattr(entity, "title", None) or getattr(entity, "name", f"ID {entity.id}")
            lbl = QLabel(f"[{entity.id}] {name}")
            lbl.setSizePolicy(lbl.sizePolicy().horizontalPolicy(), lbl.sizePolicy().verticalPolicy())
            rl.addWidget(lbl, stretch=1)
            edit_btn = QPushButton("✏")
            edit_btn.setFixedWidth(26)
            eid = entity.id
            edit_btn.clicked.connect(lambda _, t=self._entity_type, i=eid: self.entity_edit_requested.emit(t, i))
            rl.addWidget(edit_btn)
            self._body_layout.addWidget(row)

        if count > 100:
            self._body_layout.addWidget(QLabel(f"... и ещё {count - 100}"))

    def _toggle(self) -> None:
        self._collapsed = not self._collapsed
        self._body.setVisible(not self._collapsed)
        self._toggle_btn.setText("▶" if self._collapsed else "▼")


class TechDebtPanel(QWidget):
    entity_edit_requested = Signal(str, int)

    def __init__(self, config: AppConfig, api: ApiClient, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self._api = api
        self._loader: _TechDebtLoader | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        # Refresh button
        top = QHBoxLayout()
        top.setContentsMargins(8, 6, 8, 6)
        self._refresh_btn = QPushButton("🔄 Обновить")
        self._refresh_btn.clicked.connect(self._load)
        top.addWidget(self._refresh_btn)
        top.addStretch()
        self._status_lbl = QLabel("Нажмите «Обновить»")
        top.addWidget(self._status_lbl)
        outer.addLayout(top)

        div = QFrame()
        div.setFrameShape(QFrame.Shape.HLine)
        outer.addWidget(div)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        self._content_layout = QVBoxLayout(content)
        self._content_layout.setContentsMargins(8, 8, 8, 8)
        self._content_layout.setSpacing(8)

        def _section(title: str, etype: str) -> _DebtSection:
            s = _DebtSection(title, etype)
            s.entity_edit_requested.connect(self.entity_edit_requested.emit)
            self._content_layout.addWidget(s)
            return s

        self._sec_videos_tr = _section("Видео с неполными переводами", "video")
        self._sec_actors_tr = _section("Актёры с неполными переводами", "actor")
        self._sec_tags_tr = _section("Теги с неполными переводами", "tag")
        self._sec_cats_tr = _section("Категории с неполными переводами", "category")
        self._sec_actors_photo = _section("Актёры без фото", "actor")
        self._sec_tags_preview = _section("Теги без превью", "tag")

        self._content_layout.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll, stretch=1)

    def _load(self) -> None:
        if self._loader and self._loader.isRunning():
            return
        self._status_lbl.setText("Загрузка...")
        self._refresh_btn.setEnabled(False)
        self._loader = _TechDebtLoader(self._api)
        self._loader.videos_missing_tr.connect(self._sec_videos_tr.populate)
        self._loader.actors_missing_tr.connect(self._sec_actors_tr.populate)
        self._loader.tags_missing_tr.connect(self._sec_tags_tr.populate)
        self._loader.categories_missing_tr.connect(self._sec_cats_tr.populate)
        self._loader.actors_no_photo.connect(self._sec_actors_photo.populate)
        self._loader.tags_no_preview.connect(self._sec_tags_preview.populate)
        self._loader.done.connect(self._on_done)
        self._loader.start()

    def _on_done(self) -> None:
        self._status_lbl.setText("Готово")
        self._refresh_btn.setEnabled(True)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._loader is None:
            self._load()
