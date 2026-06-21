from __future__ import annotations

import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from uploader.api.client import ApiClient
from uploader.config import AppConfig
from uploader.session import UploadSession
from uploader.ui.steps.base_step import WizardStep
from uploader.ui.widgets.log_widget import LogWidget
from uploader.workers.upload_worker import UploadWorker

log = logging.getLogger(__name__)

STAGE_LABELS = {
    "create": "Создание записи",
    "upload": "Загрузка файлов",
    "complete": "Подтверждение",
    "verify": "Проверка",
}


class UploadStep(WizardStep):
    def __init__(
        self,
        session: UploadSession,
        config: AppConfig,
        api: ApiClient,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._config = config
        self._api = api
        self._worker: UploadWorker | None = None
        self._done = False
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("<h2>Шаг 6 — Загрузка и регистрация</h2>"))

        stage_group = QGroupBox("Этапы")
        sg_layout = QVBoxLayout(stage_group)
        self._stage_labels: dict[str, QLabel] = {}
        for key, label in STAGE_LABELS.items():
            row = QHBoxLayout()
            lbl = QLabel(f"○ {label}")
            self._stage_labels[key] = lbl
            row.addWidget(lbl)
            sg_layout.addLayout(row)
        layout.addWidget(stage_group)

        file_group = QGroupBox("Текущий файл")
        fl_layout = QVBoxLayout(file_group)
        self._file_label = QLabel("—")
        self._file_bar = QProgressBar()
        self._file_bar.setRange(0, 100)
        fl_layout.addWidget(self._file_label)
        fl_layout.addWidget(self._file_bar)
        layout.addWidget(file_group)

        btn_row = QHBoxLayout()
        self._start_btn = QPushButton("▶ Загрузить и зарегистрировать")
        self._start_btn.clicked.connect(self._on_start)
        btn_row.addWidget(self._start_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        self._result_label = QLabel("")
        self._result_label.setWordWrap(True)
        layout.addWidget(self._result_label)

        self._log = LogWidget()
        self._log.setMaximumHeight(150)
        layout.addWidget(self._log)

    def _on_start(self) -> None:
        self._start_btn.setEnabled(False)
        self._done = False
        for lbl in self._stage_labels.values():
            lbl.setText("○ " + lbl.text().lstrip("●○✓✗ ").strip())

        self._worker = UploadWorker(self._session, self._config, self._api, parent=self)
        self._worker.stage_changed.connect(self._on_stage_changed)
        self._worker.file_started.connect(self._on_file_started)
        self._worker.file_progress.connect(self._on_file_progress)
        self._worker.file_finished.connect(self._on_file_finished)
        self._worker.all_finished.connect(self._on_all_finished)
        self._worker.error.connect(self._on_error)
        self._worker.log_line.connect(self._log.append_line)
        self._worker.finished.connect(self._worker.deleteLater)
        self._worker.start()

    def _on_stage_changed(self, stage: str) -> None:
        for key, lbl in self._stage_labels.items():
            text = STAGE_LABELS.get(key, key)
            if key == stage:
                lbl.setText(f"● {text}...")
            elif key in ("create", "upload", "complete", "verify"):
                pass  # keep current state

    def _on_file_started(self, filename: str) -> None:
        self._file_label.setText(filename)
        self._file_bar.setValue(0)

    def _on_file_progress(self, filename: str, sent: int, total: int) -> None:
        if total > 0:
            self._file_bar.setValue(int(sent * 100 / total))

    def _on_file_finished(self, filename: str) -> None:
        self._file_bar.setValue(100)
        self._log.append_line(f"✓ {filename}")

    def _on_all_finished(self, status: str, message: str) -> None:
        if status == "ready":
            self._result_label.setText(
                "<b style='color:green;'>✓ Видео готово к публикации!</b><br>"
                "Для публикации перейдите в Django Admin."
            )
            self._done = True
            # Draft is no longer needed — remove it
            from uploader.draft import delete_draft
            delete_draft(self._session.external_id)
        elif status == "conflict":
            self._result_label.setText(f"<b style='color:orange;'>⚠ {message}</b>")
        else:
            self._result_label.setText(f"<b style='color:red;'>✗ {message}</b>")
            self._start_btn.setEnabled(True)
        self._log.append_line(f"Финальный статус: {status}")

    def _on_error(self, msg: str) -> None:
        self._result_label.setText(f"<b style='color:red;'>✗ Ошибка: {msg}</b>")
        self._start_btn.setEnabled(True)
        self._log.append_line(f"ОШИБКА: {msg}")

    def is_complete(self) -> bool:
        return self._done
