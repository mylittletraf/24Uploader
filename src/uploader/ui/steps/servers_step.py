from __future__ import annotations

import logging

from PySide6.QtCore import Qt, QRunnable, QThreadPool, Signal, QObject
from PySide6.QtWidgets import (
    QGroupBox,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from uploader.api.client import ApiClient
from uploader.api.models import StorageServer
from uploader.session import UploadSession
from uploader.ui.steps.base_step import WizardStep

log = logging.getLogger(__name__)


class _ServersLoader(QRunnable):
    """Load video and image servers sequentially on ONE background thread."""

    class Signals(QObject):
        video_done = Signal(list)
        image_done = Signal(list)
        error = Signal(str)

    def __init__(self, api: ApiClient) -> None:
        super().__init__()
        self.signals = _ServersLoader.Signals()
        self._api = api

    def run(self) -> None:
        try:
            self.signals.video_done.emit(self._api.get_storage_servers("video"))
        except Exception as e:
            self.signals.error.emit(f"Video-серверы: {e}")
        try:
            self.signals.image_done.emit(self._api.get_storage_servers("image"))
        except Exception as e:
            self.signals.error.emit(f"Image-серверы: {e}")


class ServersStep(WizardStep):
    def __init__(self, session: UploadSession, api: ApiClient, parent=None) -> None:
        super().__init__(parent)
        self._session = session
        self._api = api
        self._video_servers: list[StorageServer] = []
        self._image_servers: list[StorageServer] = []
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("<h2>Шаг 5 — Серверы хранилища</h2>"))

        video_group = QGroupBox("Video-сервер (обязательно)")
        v_layout = QVBoxLayout(video_group)
        self._video_list = QListWidget()
        self._video_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self._video_list.currentRowChanged.connect(self._on_video_selected)
        v_layout.addWidget(self._video_list)
        self._video_status = QLabel("")
        v_layout.addWidget(self._video_status)
        layout.addWidget(video_group)

        image_group = QGroupBox("Image-сервер (опц.; если не выбран — картинки на video-сервере)")
        i_layout = QVBoxLayout(image_group)
        self._image_list = QListWidget()
        self._image_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self._image_list.currentRowChanged.connect(self._on_image_selected)
        i_layout.addWidget(self._image_list)
        self._image_status = QLabel("")
        i_layout.addWidget(self._image_status)
        layout.addWidget(image_group)

        refresh_btn = QPushButton("Обновить список серверов")
        refresh_btn.clicked.connect(self._load)
        layout.addWidget(refresh_btn)
        layout.addStretch()

    def on_enter(self) -> None:
        self._load()

    def _load(self) -> None:
        self._video_status.setText("Загрузка...")
        self._image_status.setText("Загрузка...")

        loader = _ServersLoader(self._api)
        loader.signals.video_done.connect(self._on_video_loaded)
        loader.signals.image_done.connect(self._on_image_loaded)
        loader.signals.error.connect(
            lambda msg: (
                self._video_status.setText(msg) if "Video" in msg
                else self._image_status.setText(msg)
            )
        )
        # Multi-emit loader (video/image fire separately) — pin for its lifetime so
        # PySide6 can't GC its signals object mid-flight (0xC0000005).
        self._servers_loader = loader
        QThreadPool.globalInstance().start(loader)

    def _on_video_loaded(self, servers: list[StorageServer]) -> None:
        self._video_servers = servers
        self._video_status.setText("")
        self._video_list.clear()
        current_id = self._session.video_storage_id
        for i, s in enumerate(servers):
            item = self._make_item(s)
            self._video_list.addItem(item)
            if not s.is_writable:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            if s.id == current_id:
                self._video_list.setCurrentRow(i)

    def _on_image_loaded(self, servers: list[StorageServer]) -> None:
        self._image_servers = servers
        self._image_status.setText("")
        self._image_list.clear()
        none_item = QListWidgetItem("— Не выбирать (картинки на video-сервере)")
        none_item.setData(Qt.ItemDataRole.UserRole, None)
        self._image_list.addItem(none_item)
        current_id = self._session.image_storage_id
        selected_row = 0
        for i, s in enumerate(servers):
            item = self._make_item(s)
            self._image_list.addItem(item)
            if s.id == current_id:
                selected_row = i + 1  # +1 for the "None" row
        self._image_list.setCurrentRow(selected_row)

    def _make_item(self, s: StorageServer) -> QListWidgetItem:
        free = f"{s.free_gb:.1f} ГБ свободно" if s.capacity_limit_gb else ""
        writable = "" if s.is_writable else " [только чтение]"
        text = f"{s.name}  [{s.backend}] {s.health_status}  {free}{writable}"
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, s.id)
        return item

    def _on_video_selected(self, row: int) -> None:
        if 0 <= row < len(self._video_servers):
            self._session.video_storage_id = self._video_servers[row].id
        else:
            self._session.video_storage_id = None

    def _on_image_selected(self, row: int) -> None:
        item = self._image_list.item(row)
        if item:
            self._session.image_storage_id = item.data(Qt.ItemDataRole.UserRole)

    def is_complete(self) -> bool:
        return self._session.video_storage_id is not None
