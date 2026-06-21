from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from uploader.config import AppConfig
from uploader.constants import MANDATORY_RENDITIONS, RENDITION_PRESETS
from uploader.ffmpeg.trailer import trailer_duration
from uploader.session import UploadSession
from uploader.ui.steps.base_step import WizardStep
from uploader.utils.size_estimator import estimate_total, estimate_rendition_bytes


def _fmt_bytes(b: int) -> str:
    if b >= 1_073_741_824:
        return f"{b / 1_073_741_824:.1f} ГБ"
    return f"{b / 1_048_576:.0f} МБ"


class RenditionsStep(WizardStep):
    def __init__(self, session: UploadSession, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._session = session
        self._config = config
        self._checkboxes: dict[int, QCheckBox] = {}
        self._size_labels: dict[int, QLabel] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("<h2>Шаг 2 — Разрешения и кодирование</h2>"))

        group = QGroupBox("Рендишены")
        form = QFormLayout(group)

        for height in [1080, 720, 480]:
            p = RENDITION_PRESETS[height]
            cb = QCheckBox(
                f"{height}p — видео {p.video_bitrate}, аудио {p.audio_bitrate}"
            )
            cb.setChecked(True)
            if height in MANDATORY_RENDITIONS:
                cb.setEnabled(False)
                cb.setToolTip("Обязательно для бэкенда")
            else:
                cb.stateChanged.connect(self._on_selection_changed)

            size_lbl = QLabel("—")
            self._checkboxes[height] = cb
            self._size_labels[height] = size_lbl
            form.addRow(cb, size_lbl)

        layout.addWidget(group)

        opts_group = QGroupBox("Опции кодирования")
        opts_layout = QFormLayout(opts_group)
        self._preset_info = QLabel("—")
        self._crf_info = QLabel("—")
        opts_layout.addRow("Пресет:", self._preset_info)
        opts_layout.addRow("Режим:", self._crf_info)
        layout.addWidget(opts_group)

        self._total_label = QLabel("<b>Итого ≈ —</b>")
        layout.addWidget(self._total_label)

        note = QLabel(
            "<small><i>Оценка размера по целевым битрейтам. "
            "720p и 480p обязательны для прохождения проверки бэкенда.</i></small>"
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch()

    def on_enter(self) -> None:
        self._refresh()

    def _refresh(self) -> None:
        probe = self._session.probe_result
        cfg = self._config

        self._preset_info.setText(cfg.ffmpeg_preset)
        self._crf_info.setText("CRF" if cfg.use_crf else "ABR (целевой битрейт)")

        if not probe:
            return

        # Disable 1080 if source is shorter
        cb_1080 = self._checkboxes.get(1080)
        if cb_1080:
            enabled = probe.height >= 1080
            cb_1080.setEnabled(enabled)
            if not enabled:
                cb_1080.setChecked(False)
                cb_1080.setToolTip("Источник меньше 1080p — апскейл недопустим")

        # Update per-rendition sizes
        dur = probe.duration
        for height, cb in self._checkboxes.items():
            size = estimate_rendition_bytes(height, dur) if cb.isChecked() else 0
            self._size_labels[height].setText(_fmt_bytes(size) if size else "—")

        self._update_session()
        self._update_total()

    def _on_selection_changed(self) -> None:
        self._update_session()
        self._update_total()

    def _update_session(self) -> None:
        selected = set()
        for height, cb in self._checkboxes.items():
            if cb.isChecked():
                selected.add(height)
        # Always include mandatory
        selected |= MANDATORY_RENDITIONS
        self._session.selected_renditions = selected

    def _update_total(self) -> None:
        probe = self._session.probe_result
        if not probe:
            return
        t_dur = trailer_duration(self._config.trailer)
        v, i = estimate_total(
            self._session.selected_renditions, probe.duration, t_dur, self._config.screenshot_count
        )
        self._total_label.setText(f"<b>Итого видео ≈ {_fmt_bytes(v)}, изображения ≈ {_fmt_bytes(i)}</b>")

    def is_complete(self) -> bool:
        return bool(self._session.probe_result and self._session.selected_renditions >= MANDATORY_RENDITIONS)
