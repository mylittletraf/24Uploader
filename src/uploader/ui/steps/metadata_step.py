from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from uploader.config import AppConfig
from uploader.constants import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES
from uploader.session import UploadSession
from uploader.ui.steps.base_step import WizardStep
from uploader.utils.slugify import slugify



class _LangForm(QWidget):
    def __init__(self, language: str, required: bool = False, parent=None) -> None:
        super().__init__(parent)
        self._language = language

        # Track whether the user has *manually* edited the slug.
        # As long as the flag is False we keep overwriting; once the user
        # types something different we stop touching that field.
        self._slug_manual = False

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Название" + (" *" if required else ""))
        form.addRow("Название:", self.title_edit)

        self.slug_edit = QLineEdit()
        self.slug_edit.setPlaceholderText("url-slug (авто из названия)")
        form.addRow("Slug:", self.slug_edit)

        self.desc_edit = QTextEdit()
        self.desc_edit.setPlaceholderText("Описание")
        self.desc_edit.setMaximumHeight(80)
        form.addRow("Описание:", self.desc_edit)

        layout.addLayout(form)

        # ---- debounced auto-slug wiring ----
        self._title_timer = QTimer()
        self._title_timer.setSingleShot(True)
        self._title_timer.timeout.connect(self._on_title_settled)
        self.title_edit.textChanged.connect(lambda _: self._title_timer.start(350))

        # Detect manual edits to the slug
        self.slug_edit.textEdited.connect(self._mark_slug_manual)

    # ------------------------------------------------------------------ manual-edit markers

    def _mark_slug_manual(self, text: str) -> None:
        # If the user clears the field, go back to auto-mode
        self._slug_manual = bool(text.strip())

    # ------------------------------------------------------------------ auto-fill handlers

    def _on_title_settled(self) -> None:
        title = self.title_edit.text().strip()
        if not self._slug_manual:
            self.slug_edit.blockSignals(True)
            self.slug_edit.setText(slugify(title))
            self.slug_edit.blockSignals(False)

    # ------------------------------------------------------------------ load / collect

    def load_from_dict(self, d: dict) -> None:
        """Populate fields from a translations dict entry (e.g. from draft)."""
        # Load without triggering the manual-edit markers
        self._set_field(self.title_edit, d.get("title", ""))
        self._set_field(self.slug_edit, d.get("slug", ""))
        if d.get("slug"):
            self._slug_manual = True
        self._set_field(self.desc_edit, d.get("description", ""), is_text_edit=True)

    @staticmethod
    def _set_field(widget, value: str, is_text_edit: bool = False) -> None:
        widget.blockSignals(True)
        if is_text_edit:
            widget.setPlainText(value)
        else:
            widget.setText(value)
        widget.blockSignals(False)

    def to_dict(self) -> dict:
        return {
            "language": self._language,
            "title": self.title_edit.text().strip(),
            "slug": self.slug_edit.text().strip(),
            "description": self.desc_edit.toPlainText().strip(),
        }

    def is_valid(self) -> bool:
        return bool(self.title_edit.text().strip() and self.slug_edit.text().strip())


class MetadataStep(WizardStep):
    def __init__(self, session: UploadSession, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._session = session
        self._config = config
        self._forms: dict[str, _LangForm] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("<h2>Шаг 2 — Метаданные и переводы</h2>"))
        layout.addWidget(QLabel(
            "<small><i>Slug заполняется автоматически из названия. "
            "Отредактируйте вручную, если нужно другое значение.</i></small>"
        ))

        tabs = QTabWidget()
        for lang in SUPPORTED_LANGUAGES:
            form = _LangForm(language=lang, required=(lang == DEFAULT_LANGUAGE))
            tabs.addTab(form, lang.upper())
            self._forms[lang] = form
        layout.addWidget(tabs)
        layout.addStretch()

    def on_enter(self) -> None:
        self._load_from_session()

    def on_leave(self) -> None:
        self._collect()

    def _collect(self) -> None:
        translations = []
        for lang, form in self._forms.items():
            d = form.to_dict()
            if d["title"] or d["slug"]:
                translations.append(d)
        self._session.translations = translations

    def _load_from_session(self) -> None:
        by_lang = {t["language"]: t for t in self._session.translations}
        for lang, form in self._forms.items():
            if lang in by_lang:
                form.load_from_dict(by_lang[lang])

    def is_complete(self) -> bool:
        ru_form = self._forms.get(DEFAULT_LANGUAGE)
        return bool(ru_form and ru_form.is_valid())
