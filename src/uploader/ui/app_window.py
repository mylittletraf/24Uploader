from __future__ import annotations

import logging

from PySide6.QtWidgets import (
    QMainWindow,
    QMessageBox,
    QStatusBar,
    QTabWidget,
    QToolBar,
)

from uploader.api.client import ApiClient
from uploader.config import AppConfig
from uploader.ui.main_window import SingleVideoPanel
from uploader.ui.settings_dialog import SettingsDialog

log = logging.getLogger(__name__)


class AppWindow(QMainWindow):
    """Top-level window with mode tabs: Single Video | Bulk Upload | Manage."""

    def __init__(self, config: AppConfig, api: ApiClient, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self._api = api

        self.setWindowTitle("Content Uploader")
        self.resize(1200, 800)
        self.setMinimumSize(900, 600)

        self._build_toolbar()
        self._build_tabs()
        self.setStatusBar(QStatusBar())

    # ------------------------------------------------------------------ toolbar

    def _build_toolbar(self) -> None:
        tb = QToolBar()
        tb.setMovable(False)
        settings_action = tb.addAction("⚙ Настройки")
        settings_action.triggered.connect(self._on_settings)
        self.addToolBar(tb)

    # ------------------------------------------------------------------ tabs

    def _build_tabs(self) -> None:
        self._tabs = QTabWidget()
        self._tabs.setDocumentMode(True)
        self.setCentralWidget(self._tabs)

        # Tab 0: Single video wizard
        self._single_panel = SingleVideoPanel(self._config, self._api)
        self._tabs.addTab(self._single_panel, "Одно видео")

        # Tab 1: Bulk upload (lazy-loaded)
        self._bulk_panel = None
        self._tabs.addTab(self._make_placeholder("Bulk Upload"), "Массовая загрузка")

        # Tab 2: Manage (lazy-loaded)
        self._manage_panel = None
        self._tabs.addTab(self._make_placeholder("Manage"), "Управление")

        self._tabs.currentChanged.connect(self._on_tab_changed)

    def _make_placeholder(self, name: str):
        from PySide6.QtWidgets import QLabel, QWidget, QVBoxLayout
        from PySide6.QtCore import Qt
        w = QWidget()
        lbl = QLabel(f"[{name}] — загружается...")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet("color: gray; font-size: 16px;")
        QVBoxLayout(w).addWidget(lbl)
        return w

    def _on_tab_changed(self, index: int) -> None:
        if index == 1 and self._bulk_panel is None:
            self._load_bulk_panel()
        elif index == 2 and self._manage_panel is None:
            self._load_manage_panel()

    def _load_bulk_panel(self) -> None:
        try:
            from uploader.ui.bulk.bulk_panel import BulkPanel
            self._bulk_panel = BulkPanel(self._config, self._api)
            self._tabs.removeTab(1)
            self._tabs.insertTab(1, self._bulk_panel, "Массовая загрузка")
            self._tabs.setCurrentIndex(1)
        except Exception as e:
            log.exception("Failed to load BulkPanel")
            QMessageBox.critical(self, "Ошибка", f"Не удалось загрузить панель загрузки:\n{e}")

    def _load_manage_panel(self) -> None:
        try:
            from uploader.ui.manage.manage_panel import ManagePanel
            self._manage_panel = ManagePanel(self._config, self._api)
            self._manage_panel.navigate_to_bulk.connect(self._navigate_to_bulk)
            self._tabs.removeTab(2)
            self._tabs.insertTab(2, self._manage_panel, "Управление")
            self._tabs.setCurrentIndex(2)
        except Exception as e:
            log.exception("Failed to load ManagePanel")
            QMessageBox.critical(self, "Ошибка", f"Не удалось загрузить панель управления:\n{e}")

    def _navigate_to_bulk(self) -> None:
        """Switch to bulk upload tab (triggered from Manage → Lists → Add video)."""
        self._tabs.setCurrentIndex(1)

    # ------------------------------------------------------------------ events

    def closeEvent(self, event) -> None:
        self._single_panel.save_on_close()
        super().closeEvent(event)

    def _on_settings(self) -> None:
        dlg = SettingsDialog(self._config, self._api, self)
        dlg.exec()
