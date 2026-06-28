from __future__ import annotations

import logging

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QMessageBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from uploader.api.client import ApiClient
from uploader.api.models import CollectionItem
from uploader.config import AppConfig
from uploader.constants import SUPPORTED_LANGUAGES
from uploader.utils.slugify import slugify

log = logging.getLogger(__name__)


class _CollectionLangForm(QWidget):
    """Per-language form for a collection (title / slug / short description)."""

    def __init__(self, language: str, parent=None) -> None:
        super().__init__(parent)
        self._language = language
        self._slug_manual = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Название *")
        self.slug_edit = QLineEdit()
        self.slug_edit.setPlaceholderText("url-slug (авто из названия)")
        self.short_desc_edit = QTextEdit()
        self.short_desc_edit.setPlaceholderText("Краткое описание (тизер для карточки)")
        self.short_desc_edit.setMaximumHeight(70)

        form.addRow("Название:", self.title_edit)
        form.addRow("Slug:", self.slug_edit)
        form.addRow("Краткое описание:", self.short_desc_edit)
        layout.addLayout(form)

        # Debounced auto-slug from title
        self._title_timer = QTimer()
        self._title_timer.setSingleShot(True)
        self._title_timer.timeout.connect(self._on_title_settled)
        self.title_edit.textChanged.connect(lambda _: self._title_timer.start(350))
        self.slug_edit.textEdited.connect(lambda t: setattr(self, "_slug_manual", bool(t.strip())))

    def _on_title_settled(self) -> None:
        if not self._slug_manual:
            self.slug_edit.blockSignals(True)
            self.slug_edit.setText(slugify(self.title_edit.text().strip()))
            self.slug_edit.blockSignals(False)

    def to_dict(self) -> dict | None:
        title = self.title_edit.text().strip()
        sl = self.slug_edit.text().strip()
        if not title and not sl:
            return None
        entry: dict = {
            "language": self._language,
            "title": title,
            "slug": sl or slugify(title),
        }
        short = self.short_desc_edit.toPlainText().strip()
        if short:
            entry["short_description"] = short
        return entry


class AddCollectionDialog(QDialog):
    """Minimal draft-creation dialog for a collection. Composition, params and
    images are filled afterwards in the editor (the cover path needs the id)."""

    def __init__(self, api: ApiClient, config: AppConfig | None = None, parent=None) -> None:
        super().__init__(parent)
        self._api = api
        self._config = config
        self.created_collection: CollectionItem | None = None
        self.setWindowTitle("Добавить коллекцию")
        self.setMinimumWidth(480)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        self._is_active = QCheckBox("Активна (видна публично)")
        self._is_active.setChecked(False)  # draft-first
        layout.addWidget(self._is_active)

        tabs = QTabWidget()
        self._forms: dict[str, _CollectionLangForm] = {}
        for lang in SUPPORTED_LANGUAGES:
            form = _CollectionLangForm(language=lang)
            tabs.addTab(form, lang.upper())
            self._forms[lang] = form
        layout.addWidget(tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_accept(self) -> None:
        translations = [t for t in (f.to_dict() for f in self._forms.values()) if t]
        if not translations:
            QMessageBox.warning(self, "Ошибка", "Заполните хотя бы одно название")
            return

        from PySide6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            payload = {
                "is_active": self._is_active.isChecked(),
                "translations": translations,
            }
            self.created_collection = self._api.create_collection(payload)
            self.accept()
        except Exception as e:
            QMessageBox.critical(self, "Ошибка", str(e))
        finally:
            QApplication.restoreOverrideCursor()
