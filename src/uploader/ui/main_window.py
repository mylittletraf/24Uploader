from __future__ import annotations

import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from uploader.api.client import ApiClient
from uploader.config import AppConfig
from uploader.constants import MANDATORY_RENDITIONS
from uploader.draft import delete_draft, save_draft
from uploader.session import UploadSession
from uploader.ui.steps.file_step import FileStep
from uploader.ui.steps.metadata_step import MetadataStep
from uploader.ui.steps.poster_step import PosterStep
from uploader.ui.steps.preparation_step import PreparationStep
from uploader.ui.steps.servers_step import ServersStep
from uploader.ui.steps.taxonomy_step import TaxonomyStep
from uploader.ui.steps.upload_step import UploadStep

log = logging.getLogger(__name__)

STEP_TITLES = [
    "1. Файл",
    "2. Метаданные",
    "3. Таксономия",
    "4. Серверы",
    "5. Подготовка",
    "6. Обложка",
    "7. Загрузка",
]


class SingleVideoPanel(QWidget):
    """Wizard panel for uploading a single video (6-step flow)."""

    def __init__(self, config: AppConfig, api: ApiClient, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self._api = api
        self._session = UploadSession()
        self._current_step = 0
        self._steps: list = []

        self._build_ui()
        self._build_steps()
        self._go_to_step(0)

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header bar (replaces QToolBar)
        header = QWidget()
        header.setMaximumHeight(36)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(6, 4, 6, 4)
        header_layout.setSpacing(4)

        new_btn = QPushButton("＋ Новое видео")
        new_btn.clicked.connect(self._on_new_video)
        header_layout.addWidget(new_btn)
        header_layout.addStretch()
        root.addWidget(header)

        line0 = QFrame()
        line0.setFrameShape(QFrame.Shape.HLine)
        root.addWidget(line0)

        # Step indicator
        self._step_bar = QWidget()
        self._step_bar.setMaximumHeight(36)
        sb_layout = QHBoxLayout(self._step_bar)
        sb_layout.setContentsMargins(6, 4, 6, 4)
        sb_layout.setSpacing(2)
        self._step_buttons: list[QPushButton] = []
        for i, title in enumerate(STEP_TITLES):
            btn = QPushButton(title)
            btn.setCheckable(True)
            btn.setEnabled(False)
            btn.clicked.connect(lambda _, idx=i: self._go_to_step(idx))
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            sb_layout.addWidget(btn)
            self._step_buttons.append(btn)
        root.addWidget(self._step_bar)

        # Divider
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        root.addWidget(line)

        # Content area
        self._stack = QStackedWidget()
        root.addWidget(self._stack, stretch=1)

        # Navigation bar
        nav_bar = QWidget()
        nav_layout = QHBoxLayout(nav_bar)
        nav_layout.setContentsMargins(12, 6, 12, 6)

        self._back_btn = QPushButton("◀ Назад")
        self._back_btn.clicked.connect(self._on_back)
        nav_layout.addWidget(self._back_btn)

        nav_layout.addStretch()

        self._step_label = QLabel("")
        nav_layout.addWidget(self._step_label)

        nav_layout.addStretch()

        self._next_btn = QPushButton("Далее ▶")
        self._next_btn.clicked.connect(self._on_next)
        nav_layout.addWidget(self._next_btn)

        self._upload_btn = QPushButton("⬆ Загрузить и зарегистрировать")
        self._upload_btn.setEnabled(False)
        self._upload_btn.hide()
        self._upload_btn.clicked.connect(self._on_upload)
        nav_layout.addWidget(self._upload_btn)

        root.addWidget(nav_bar)

    def _build_steps(self) -> None:
        self._session.video_storage_id = self._config.default_video_server_id
        self._session.image_storage_id = self._config.default_image_server_id
        self._session.selected_renditions = (
            set(self._config.default_renditions) | MANDATORY_RENDITIONS
        )

        self._steps = [
            FileStep(self._session, self._config),
            MetadataStep(self._session, self._config),
            TaxonomyStep(self._session, self._api, self._config),
            ServersStep(self._session, self._api),
            PreparationStep(self._session, self._config),
            PosterStep(self._session, self._config),
            UploadStep(self._session, self._config, self._api),
        ]
        for step in self._steps:
            self._stack.addWidget(step)

    # ------------------------------------------------------------------ navigation

    def _go_to_step(self, index: int) -> None:
        if 0 <= self._current_step < len(self._steps):
            self._steps[self._current_step].on_leave()

        self._current_step = index
        self._stack.setCurrentIndex(index)
        self._steps[index].on_enter()
        self._autosave_draft()

        for i, btn in enumerate(self._step_buttons):
            btn.setEnabled(i <= index or (i > 0 and self._steps[i - 1].is_complete()))
            btn.setChecked(i == index)

        self._step_label.setText(f"Шаг {index + 1} из {len(self._steps)}")
        self._back_btn.setEnabled(index > 0)

        is_last = index == len(self._steps) - 1
        self._next_btn.setVisible(not is_last)
        self._upload_btn.setVisible(is_last)

        if is_last:
            all_done = all(self._steps[i].is_complete() for i in range(len(self._steps) - 1))
            self._upload_btn.setEnabled(all_done)

    def _on_back(self) -> None:
        if self._current_step > 0:
            self._go_to_step(self._current_step - 1)

    def _on_next(self) -> None:
        step = self._steps[self._current_step]
        if not step.is_complete():
            QMessageBox.warning(
                self,
                "Заполните данные",
                "Заполните все обязательные поля текущего шага перед переходом к следующему.",
            )
            return
        if self._current_step < len(self._steps) - 1:
            self._go_to_step(self._current_step + 1)

    def _on_upload(self) -> None:
        self._steps[-1]._on_start()

    # ------------------------------------------------------------------ draft

    def _autosave_draft(self) -> None:
        if self._session.external_id:
            save_draft(self._session)

    def on_upload_success(self) -> None:
        delete_draft(self._session.external_id)

    def save_on_close(self) -> None:
        self._autosave_draft()

    # ------------------------------------------------------------------ new video

    def _on_new_video(self) -> None:
        if self._session.source_path:
            ans = QMessageBox.question(
                self,
                "Новое видео",
                "Начать работу с новым видео?\nТекущий прогресс будет сохранён в черновике.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self._autosave_draft()
        self._reset()

    def _reset(self) -> None:
        for step in self._steps:
            if hasattr(step, '_worker') and step._worker is not None:
                try:
                    if step._worker.isRunning():
                        step._worker.cancel() if hasattr(step._worker, 'cancel') else step._worker.terminate()
                        step._worker.wait(3000)
                except RuntimeError:
                    pass

        for step in self._steps:
            self._stack.removeWidget(step)
            step.deleteLater()
        self._steps.clear()

        self._session = UploadSession()
        for btn in self._step_buttons:
            btn.setEnabled(False)
            btn.setChecked(False)

        self._build_steps()
        self._current_step = 0
        self._go_to_step(0)


# Backward-compat alias — main.py imports MainWindow
MainWindow = SingleVideoPanel
