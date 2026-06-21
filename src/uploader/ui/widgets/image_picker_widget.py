from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QPixmap
from PySide6.QtWidgets import QFileDialog, QLabel, QPushButton, QVBoxLayout, QWidget


class ImagePickerWidget(QWidget):
    image_selected = Signal(str)  # file path

    def __init__(self, placeholder: str = "Перетащите изображение или нажмите «Выбрать»", parent=None) -> None:
        super().__init__(parent)
        self._path: str = ""
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)

        self._preview = QLabel(placeholder)
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setMinimumSize(200, 150)
        self._preview.setStyleSheet("border: 1px dashed #888; background: #1a1a1a;")
        layout.addWidget(self._preview)

        btn = QPushButton("Выбрать файл...")
        btn.clicked.connect(self._on_browse)
        layout.addWidget(btn)

    def _on_browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите изображение", "",
            "Images (*.jpg *.jpeg *.png *.webp *.bmp)"
        )
        if path:
            self._set_path(path)

    def _set_path(self, path: str) -> None:
        self._path = path
        px = QPixmap(path)
        if not px.isNull():
            self._preview.setPixmap(
                px.scaled(self._preview.width(), self._preview.height(),
                           Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
            )
        else:
            self._preview.setText(Path(path).name)
        self.image_selected.emit(path)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        if urls:
            self._set_path(urls[0].toLocalFile())

    @property
    def selected_path(self) -> str:
        return self._path
