from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QWidget


class StageProgressWidget(QWidget):
    def __init__(self, label: str, parent=None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._label = QLabel(label)
        self._label.setFixedWidth(140)
        layout.addWidget(self._label)

        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        layout.addWidget(self._bar)

        self._status = QLabel("—")
        self._status.setFixedWidth(80)
        layout.addWidget(self._status)

    def set_progress(self, fraction: float) -> None:
        self._bar.setValue(int(fraction * 100))
        self._status.setText(f"{fraction * 100:.0f}%")

    def set_done(self) -> None:
        self._bar.setValue(100)
        self._status.setText("✓ Готово")

    def set_error(self) -> None:
        self._status.setText("✗ Ошибка")

    def reset(self) -> None:
        self._bar.setValue(0)
        self._status.setText("—")
