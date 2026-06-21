from __future__ import annotations

from PySide6.QtWidgets import QPlainTextEdit
from PySide6.QtCore import Qt


class LogWidget(QPlainTextEdit):
    MAX_LINES = 500

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(self.MAX_LINES)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)

    def append_line(self, text: str) -> None:
        self.appendPlainText(text)
        sb = self.verticalScrollBar()
        sb.setValue(sb.maximum())
