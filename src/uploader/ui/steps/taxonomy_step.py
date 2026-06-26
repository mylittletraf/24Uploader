from __future__ import annotations

import logging

from PySide6.QtCore import QRunnable, QThreadPool, Signal, QObject
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from uploader.api.client import ApiClient
from uploader.config import AppConfig
from uploader.session import UploadSession
from uploader.ui.dialogs.add_actor_dialog import AddActorDialog
from uploader.ui.dialogs.add_tag_dialog import AddTagDialog
from uploader.ui.steps.base_step import WizardStep
from uploader.ui.widgets.multiselect_widget import SearchableMultiSelect

log = logging.getLogger(__name__)


class _TaxonomyLoader(QRunnable):
    """Load tags, categories and actors sequentially on ONE background thread."""

    class Signals(QObject):
        tags_done = Signal(list)
        cats_done = Signal(list)
        actors_done = Signal(list)
        error = Signal(str)

    def __init__(self, api: ApiClient) -> None:
        super().__init__()
        self.signals = _TaxonomyLoader.Signals()
        self._api = api

    def run(self) -> None:
        try:
            tags = [(t.id, t.name or t.slug) for t in self._api.get_tags(is_category=False)]
            self.signals.tags_done.emit(tags)
        except Exception as e:
            self.signals.error.emit(f"Теги: {e}")

        try:
            cats = [(t.id, t.name or t.slug) for t in self._api.get_tags(is_category=True)]
            self.signals.cats_done.emit(cats)
        except Exception as e:
            self.signals.error.emit(f"Категории: {e}")

        try:
            actors = [(a.id, a.name or a.slug) for a in self._api.get_actors()]
            self.signals.actors_done.emit(actors)
        except Exception as e:
            self.signals.error.emit(f"Актёры: {e}")


class TaxonomyStep(WizardStep):
    def __init__(self, session: UploadSession, api: ApiClient, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._session = session
        self._api = api
        self._config = config
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        header = QHBoxLayout()
        header.addWidget(QLabel("<h2>Шаг 3 — Теги, категории, актёры</h2>"))
        header.addStretch()
        refresh_btn = QPushButton("↻ Обновить списки")
        refresh_btn.setFixedWidth(150)
        refresh_btn.clicked.connect(self._load_all)
        header.addWidget(refresh_btn)
        layout.addLayout(header)

        cols = QHBoxLayout()
        left = QVBoxLayout()
        self._tags_widget = SearchableMultiSelect("Теги", add_label="Добавить тег")
        self._cats_widget = SearchableMultiSelect("Категории", add_label="Добавить категорию")
        left.addWidget(self._tags_widget)
        left.addWidget(self._cats_widget)

        right = QVBoxLayout()
        self._actors_widget = SearchableMultiSelect("Актёры", add_label="Добавить актёра")
        right.addWidget(self._actors_widget)
        right.addStretch()

        cols.addLayout(left)
        cols.addLayout(right)
        layout.addLayout(cols)

        self._tags_widget.set_add_callback(self._add_tag)
        self._cats_widget.set_add_callback(self._add_category)
        self._actors_widget.set_add_callback(self._add_actor)

        self._tags_widget.selection_changed.connect(
            lambda ids: setattr(self._session, "tag_ids", ids)
        )
        self._cats_widget.selection_changed.connect(
            lambda ids: setattr(self._session, "category_ids", ids)
        )
        self._actors_widget.selection_changed.connect(
            lambda ids: setattr(self._session, "actor_ids", ids)
        )

    def on_enter(self) -> None:
        self._load_all()

    def _load_all(self) -> None:
        self._tags_widget.set_status("Загрузка...")
        self._cats_widget.set_status("Загрузка...")
        self._actors_widget.set_status("Загрузка...")

        loader = _TaxonomyLoader(self._api)
        loader.signals.tags_done.connect(
            lambda items: (self._tags_widget.load_items(items), self._tags_widget.set_status(""))
        )
        loader.signals.cats_done.connect(
            lambda items: (self._cats_widget.load_items(items), self._cats_widget.set_status(""))
        )
        loader.signals.actors_done.connect(
            lambda items: (self._actors_widget.load_items(items), self._actors_widget.set_status(""))
        )
        loader.signals.error.connect(
            lambda msg: log.warning("Taxonomy load error: %s", msg)
        )
        # Multi-emit loader (tags/cats/actors fire separately) — pin a reference for its
        # whole lifetime so PySide6 can't GC its signals object mid-flight (0xC0000005).
        self._tax_loader = loader
        QThreadPool.globalInstance().start(loader)

    def _add_tag(self) -> None:
        dlg = AddTagDialog(self._api, config=self._config, parent=self)
        if dlg.exec() and dlg.created_tag:
            tag = dlg.created_tag
            self._tags_widget.add_item(tag.id, tag.name or tag.slug or "")
            self._load_all()

    def _add_category(self) -> None:
        dlg = AddTagDialog(self._api, kind="category", config=self._config, parent=self)
        if dlg.exec() and dlg.created_tag:
            tag = dlg.created_tag
            self._cats_widget.add_item(tag.id, tag.name or tag.slug or "")
            self._load_all()

    def _add_actor(self) -> None:
        dlg = AddActorDialog(self._api, config=self._config, parent=self)
        if dlg.exec() and dlg.created_actor:
            actor = dlg.created_actor
            self._actors_widget.add_item(actor.id, actor.name or actor.slug or "")
            self._load_all()

    def is_complete(self) -> bool:
        return True  # taxonomy is optional
