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
from uploader.ui.settings_dialog import SettingsDialog

log = logging.getLogger(__name__)


class AppWindow(QMainWindow):
    """Top-level window with tabs: Bulk Upload | Manage."""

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

        # Tab 0: Bulk upload — placeholder first, real panel loaded after show()
        self._bulk_panel = None
        self._tabs.addTab(self._make_placeholder("Загрузка"), "Массовая загрузка")

        # Tab 1: Manage (lazy-loaded)
        self._manage_panel = None
        self._tabs.addTab(self._make_placeholder("Manage"), "Управление")

        self._tabs.currentChanged.connect(self._on_tab_changed)

        # Load bulk panel on first event-loop tick (after window.show() — HWND valid)
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, self._load_bulk_panel)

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
        if index == 0 and self._bulk_panel is None:
            self._load_bulk_panel()
        elif index == 1 and self._manage_panel is None:
            self._load_manage_panel()

    def _load_bulk_panel(self) -> None:
        if self._bulk_panel is not None:
            return
        try:
            from uploader.ui.bulk.bulk_panel import BulkPanel
            self._bulk_panel = BulkPanel(self._config, self._api)
            self._tabs.removeTab(0)
            self._tabs.insertTab(0, self._bulk_panel, "Массовая загрузка")
            self._tabs.setCurrentIndex(0)
        except Exception as e:
            log.exception("Failed to load BulkPanel")
            QMessageBox.critical(self, "Ошибка", f"Не удалось загрузить панель загрузки:\n{e}")

    def _load_manage_panel(self) -> None:
        try:
            from uploader.ui.manage.manage_panel import ManagePanel
            self._manage_panel = ManagePanel(self._config, self._api)
            self._manage_panel.navigate_to_bulk.connect(self._navigate_to_bulk)
            self._tabs.removeTab(1)
            self._tabs.insertTab(1, self._manage_panel, "Управление")
            self._tabs.setCurrentIndex(1)
        except Exception as e:
            log.exception("Failed to load ManagePanel")
            QMessageBox.critical(self, "Ошибка", f"Не удалось загрузить панель управления:\n{e}")

    def _navigate_to_bulk(self) -> None:
        """Switch to bulk upload tab (triggered from Manage → Lists → Add video)."""
        self._tabs.setCurrentIndex(0)

    # ------------------------------------------------------------------ events

    def _on_settings(self) -> None:
        dlg = SettingsDialog(self._config, self._api, self)
        dlg.exec()
