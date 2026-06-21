from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QTabWidget, QWidget

from uploader.api.client import ApiClient
from uploader.config import AppConfig


class ManagePanel(QWidget):
    """Top-level Manage section with sub-tabs: Lists | Editor | Tech Debt."""

    navigate_to_bulk = Signal()  # emitted when user wants to create a new video

    def __init__(self, config: AppConfig, api: ApiClient, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self._api = api
        self._build_ui()

    def _build_ui(self) -> None:
        from PySide6.QtWidgets import QVBoxLayout
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        self._tabs = QTabWidget()
        self._tabs.setDocumentMode(True)
        root.addWidget(self._tabs)

        from uploader.ui.manage.entity_list import EntityListWidget
        from uploader.ui.manage.tech_debt import TechDebtPanel

        self._list_widget = EntityListWidget(self._config, self._api)
        self._list_widget.entity_edit_requested.connect(self._on_edit_requested)
        self._list_widget.create_video_requested.connect(self.navigate_to_bulk)
        self._tabs.addTab(self._list_widget, "Списки")

        self._tech_debt = TechDebtPanel(self._config, self._api)
        self._tech_debt.entity_edit_requested.connect(self._on_edit_requested)
        self._tabs.addTab(self._tech_debt, "Технический долг")

        # Editor tab (lazy — opens when an entity is clicked)
        from uploader.ui.manage.entity_editor import EntityEditorPanel
        self._editor = EntityEditorPanel(self._config, self._api)
        self._tabs.addTab(self._editor, "Редактор")

    def _on_edit_requested(self, entity_type: str, entity_id: int) -> None:
        self._editor.load_entity(entity_type, entity_id)
        self._tabs.setCurrentWidget(self._editor)
