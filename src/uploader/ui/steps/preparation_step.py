from __future__ import annotations

import logging
import shutil
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from uploader.config import AppConfig
from uploader.session import UploadSession
from uploader.ui.steps.base_step import WizardStep
from uploader.ui.widgets.log_widget import LogWidget
from uploader.ui.widgets.progress_widget import StageProgressWidget
from uploader.workers.encode_worker import EncodeWorker

log = logging.getLogger(__name__)

STAGE_LABELS = {
    "renditions": "Рендишены",
    "hls": "HLS-плейлист",
    "trailer": "Трейлер",
    "screenshots": "Скриншоты",
}


class PreparationStep(WizardStep):
    def __init__(self, session: UploadSession, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._session = session
        self._config = config
        self._worker: EncodeWorker | None = None
        self._done = False
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("<h2>Шаг 4 — Подготовка файлов</h2>"))

        group = QGroupBox("Прогресс кодирования")
        g_layout = QVBoxLayout(group)
        self._stage_widgets: dict[str, StageProgressWidget] = {}
        for key, label in STAGE_LABELS.items():
            w = StageProgressWidget(label)
            self._stage_widgets[key] = w
            g_layout.addWidget(w)
        layout.addWidget(group)

        btn_row = QHBoxLayout()
        self._start_btn = QPushButton("▶ Начать подготовку")
        self._start_btn.clicked.connect(self._on_start)
        self._cancel_btn = QPushButton("✕ Отмена")
        self._cancel_btn.setEnabled(False)
        self._cancel_btn.clicked.connect(self._on_cancel)
        btn_row.addWidget(self._start_btn)
        btn_row.addWidget(self._cancel_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        self._status_label = QLabel("")
        layout.addWidget(self._status_label)

        self._log_widget = LogWidget()
        self._log_widget.setMaximumHeight(160)
        layout.addWidget(self._log_widget)

    def on_enter(self) -> None:
        if not self._done:
            self._prepare_temp_dir()

    def _prepare_temp_dir(self) -> None:
        ext_id = self._session.external_id or "temp"
        base = self._config.get_temp_dir()
        temp = base / ext_id
        temp.mkdir(parents=True, exist_ok=True)
        (temp / "screens").mkdir(exist_ok=True)
        self._session.temp_dir = temp

    def _on_start(self) -> None:
        if not self._session.source_path or not self._session.probe_result:
            self._status_label.setText("Нет входного файла")
            return

        # Always recreate temp dir — config may have changed since on_enter
        self._prepare_temp_dir()

        for w in self._stage_widgets.values():
            w.reset()
        self._done = False
        self._start_btn.setEnabled(False)
        self._cancel_btn.setEnabled(True)
        self._status_label.setText("Кодирование...")

        self._worker = EncodeWorker(self._session, self._config, parent=self)
        self._worker.stage_started.connect(self._on_stage_started)
        self._worker.stage_progress.connect(self._on_stage_progress)
        self._worker.stage_finished.connect(self._on_stage_finished)
        self._worker.all_finished.connect(self._on_all_finished)
        self._worker.error.connect(self._on_error)
        self._worker.log_line.connect(self._log_widget.append_line)
        self._worker.finished.connect(self._worker.deleteLater)
        self._worker.start()

    def _on_cancel(self) -> None:
        if self._worker:
            self._worker.cancel()
        self._status_label.setText("Отмена...")
        self._cancel_btn.setEnabled(False)
        self._start_btn.setEnabled(True)

    def _on_stage_started(self, stage: str) -> None:
        self._log_widget.append_line(f"=== {STAGE_LABELS.get(stage, stage)} ===")

    def _on_stage_progress(self, stage: str, fraction: float) -> None:
        w = self._stage_widgets.get(stage)
        if w:
            w.set_progress(fraction)

    def _on_stage_finished(self, stage: str) -> None:
        w = self._stage_widgets.get(stage)
        if w:
            w.set_done()

    def _on_all_finished(self, encode_results: dict) -> None:
        self._session.encode_results = encode_results
        self._done = True
        self._start_btn.setEnabled(False)
        self._cancel_btn.setEnabled(False)
        self._status_label.setText("✓ Подготовка завершена")
        self._log_widget.append_line("Все файлы подготовлены")

    def _on_error(self, stage: str, msg: str) -> None:
        w = self._stage_widgets.get(stage)
        if w:
            w.set_error()
        self._status_label.setText(f"Ошибка на этапе {STAGE_LABELS.get(stage, stage)}: {msg[:100]}")
        self._log_widget.append_line(f"ОШИБКА [{stage}]: {msg}")
        self._start_btn.setEnabled(True)
        self._cancel_btn.setEnabled(False)

    def is_complete(self) -> bool:
        return self._done
