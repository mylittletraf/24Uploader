from __future__ import annotations

import logging

from PySide6.QtCore import Qt, QTimer
from shiboken6 import isValid as _shiboken_isValid
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from uploader.api.client import ApiClient
from uploader.api.models import StorageServer, TagItem
from uploader.config import AppConfig
from uploader.constants import SUPPORTED_LANGUAGES
from uploader.ui.widgets.image_picker_widget import ImagePickerWidget
from uploader.utils.slugify import slugify

log = logging.getLogger(__name__)

_SEO_DESC_MAX = 160

_KIND_OPTIONS: list[tuple[str, str]] = [
    ("Контент-тег", "content"),
    ("Категория", "category"),
    ("Студия", "studio"),
    ("Страна", "country"),
    ("Телосложение", "body_type"),
    ("Размер бюстгальтера", "bra_size"),
    ("Тип груди", "boobs_type"),
    ("Цвет волос", "hair_color"),
    ("Цвет глаз", "eye_color"),
]


class _TagLangForm(QWidget):
    """Per-language form for a tag/category with auto-slug and auto-SEO."""

    def __init__(self, language: str, parent=None) -> None:
        super().__init__(parent)
        self._language = language
        self._slug_manual = False
        self._seo_title_manual = False
        self._seo_desc_manual = False
        self._seo_h1_manual = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Название *")
        self.slug_edit = QLineEdit()
        self.slug_edit.setPlaceholderText("url-slug (авто из названия)")
        self.desc_edit = QTextEdit()
        self.desc_edit.setPlaceholderText("Описание")
        self.desc_edit.setMaximumHeight(70)

        seo_group = QGroupBox("SEO (авто, редактируется вручную)")
        seo_form = QFormLayout(seo_group)
        self.seo_title_edit = QLineEdit()
        self.seo_title_edit.setPlaceholderText("← из названия")
        self.seo_desc_edit = QLineEdit()
        self.seo_desc_edit.setPlaceholderText("← из описания (до 160 символов)")
        self.seo_h1_edit = QLineEdit()
        self.seo_h1_edit.setPlaceholderText("← из названия")
        seo_form.addRow("SEO title:", self.seo_title_edit)
        seo_form.addRow("SEO desc:", self.seo_desc_edit)
        seo_form.addRow("SEO h1:", self.seo_h1_edit)

        self.aliases_edit = QLineEdit()
        self.aliases_edit.setPlaceholderText("Псевдонимы через запятую")

        form.addRow("Название:", self.name_edit)
        form.addRow("Псевдонимы:", self.aliases_edit)
        form.addRow("Slug:", self.slug_edit)
        form.addRow("Описание:", self.desc_edit)
        layout.addLayout(form)
        layout.addWidget(seo_group)

        # Debounced timers
        self._name_timer = QTimer()
        self._name_timer.setSingleShot(True)
        self._name_timer.timeout.connect(self._on_name_settled)
        self.name_edit.textChanged.connect(lambda _: self._name_timer.start(350))

        self._desc_timer = QTimer()
        self._desc_timer.setSingleShot(True)
        self._desc_timer.timeout.connect(self._on_desc_settled)
        self.desc_edit.textChanged.connect(lambda: self._desc_timer.start(350))

        # Manual-edit markers (textEdited fires only on user input)
        self.slug_edit.textEdited.connect(lambda t: setattr(self, "_slug_manual", bool(t.strip())))
        self.seo_title_edit.textEdited.connect(lambda t: setattr(self, "_seo_title_manual", bool(t.strip())))
        self.seo_desc_edit.textEdited.connect(lambda t: setattr(self, "_seo_desc_manual", bool(t.strip())))
        self.seo_h1_edit.textEdited.connect(lambda t: setattr(self, "_seo_h1_manual", bool(t.strip())))

    def _on_name_settled(self) -> None:
        name = self.name_edit.text().strip()
        if not self._slug_manual:
            self.slug_edit.blockSignals(True)
            self.slug_edit.setText(slugify(name))
            self.slug_edit.blockSignals(False)
        if not self._seo_title_manual:
            self.seo_title_edit.blockSignals(True)
            self.seo_title_edit.setText(name)
            self.seo_title_edit.blockSignals(False)
        if not self._seo_h1_manual:
            self.seo_h1_edit.blockSignals(True)
            self.seo_h1_edit.setText(name)
            self.seo_h1_edit.blockSignals(False)

    def _on_desc_settled(self) -> None:
        if self._seo_desc_manual:
            return
        desc = self.desc_edit.toPlainText().strip()
        self.seo_desc_edit.blockSignals(True)
        self.seo_desc_edit.setText(desc[:_SEO_DESC_MAX])
        self.seo_desc_edit.blockSignals(False)

    def to_dict(self) -> dict | None:
        name = self.name_edit.text().strip()
        sl = self.slug_edit.text().strip()
        if not name and not sl:
            return None
        t: dict = {
            "language": self._language,
            "name": name,
            "slug": sl or slugify(name),
        }
        desc = self.desc_edit.toPlainText().strip()
        if desc:
            t["description"] = desc
        aliases = [a.strip() for a in self.aliases_edit.text().split(",") if a.strip()]
        t["aliases"] = aliases
        if self.seo_title_edit.text().strip():
            t["seo_title"] = self.seo_title_edit.text().strip()
        if self.seo_desc_edit.text().strip():
            t["seo_description"] = self.seo_desc_edit.text().strip()
        if self.seo_h1_edit.text().strip():
            t["seo_h1"] = self.seo_h1_edit.text().strip()
        return t


class AddTagDialog(QDialog):
    def __init__(
        self,
        api: ApiClient,
        kind: str = "content",
        config: AppConfig | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._api = api
        self._config = config
        self._image_server: StorageServer | None = None
        self._forced_kind = kind  # stored before _build_ui for safety
        self.created_tag: TagItem | None = None
        _kind_label = {
            "category": "Категорию", "studio": "Студию", "country": "Страну",
            "body_type": "Телосложение", "bra_size": "Размер груди",
            "boobs_type": "Тип груди", "hair_color": "Цвет волос", "eye_color": "Цвет глаз",
        }.get(kind, "Тег")
        self.setWindowTitle(f"Добавить: {_kind_label}")
        self.setMinimumWidth(480)
        self._build_ui()
        # Pre-select the requested kind (manual iteration avoids Qt/Python QVariant mismatch
        # that causes findData() to return -1 for Python string userData in some PySide6 builds)
        for i in range(self._kind_combo.count()):
            if self._kind_combo.itemData(i) == kind:
                self._kind_combo.setCurrentIndex(i)
                break
        # When kind is forced from outside, lock the combo so the flag can't be changed
        if kind != "content":
            self._kind_combo.setEnabled(False)
        # Load image server in background if config provides one
        if config and config.default_image_server_id:
            self._load_image_server(config.default_image_server_id)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        top_form = QFormLayout()

        self._kind_combo = QComboBox()
        for label, kind_val in _KIND_OPTIONS:
            self._kind_combo.addItem(label, kind_val)

        self._is_active = QCheckBox("Активен")
        self._is_active.setChecked(True)
        self._sort_order = QSpinBox()
        self._sort_order.setRange(0, 9999)

        self._preview_picker = ImagePickerWidget("Превью (опц.)")
        self._og_picker = ImagePickerWidget("OG-изображение (опц., 1200×630)")

        top_form.addRow("Вид:", self._kind_combo)
        top_form.addRow("", self._is_active)
        top_form.addRow("Порядок сортировки:", self._sort_order)
        top_form.addRow("Превью:", self._preview_picker)
        top_form.addRow("OG-картинка:", self._og_picker)
        layout.addLayout(top_form)

        tabs = QTabWidget()
        self._forms: dict[str, _TagLangForm] = {}
        for lang in SUPPORTED_LANGUAGES:
            form = _TagLangForm(language=lang)
            tabs.addTab(form, lang.upper())
            self._forms[lang] = form
        layout.addWidget(tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _kind_flags(self) -> dict:
        # When a kind is forced from outside the dialog, use it directly —
        # currentData() is unreliable in some PySide6 builds (QVariant mismatch).
        if self._forced_kind != "content":
            kind = self._forced_kind
        else:
            kind = self._kind_combo.currentData() or "content"
        keys = ["is_category", "is_studio", "is_country", "is_body_type", "is_bra_size",
                "is_boobs_type", "is_hair_color", "is_eye_color"]
        flags = dict.fromkeys(keys, False)
        if kind != "content" and f"is_{kind}" in keys:
            flags[f"is_{kind}"] = True
        return flags

    def _load_image_server(self, server_id: int) -> None:
        from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal as _Signal

        class _Sig(QObject):
            done = _Signal(object)

        class _Loader(QRunnable):
            def __init__(self, api, sid):
                super().__init__()
                self.signals = _Sig()
                self._api, self._sid = api, sid

            def run(self):
                try:
                    for s in self._api.get_storage_servers("image"):
                        if s.id == self._sid:
                            self.signals.done.emit(s)
                            return
                except Exception:
                    pass
                self.signals.done.emit(None)

        loader = _Loader(self._api, server_id)
        def _on_server_loaded(s, _dlg=self):
            if _shiboken_isValid(_dlg):
                _dlg._image_server = s
        loader.signals.done.connect(_on_server_loaded)
        self._server_loader_ref = loader  # keep alive until thread pool finishes
        QThreadPool.globalInstance().start(loader)

    def _storage_folder(self) -> str:
        """Return storage base folder for the currently selected kind."""
        kind = self._forced_kind if self._forced_kind != "content" else (self._kind_combo.currentData() or "content")
        return {
            "category":   "category",
            "studio":     "studio",
            "country":    "country",
            "body_type":  "body_type",
            "bra_size":   "bra_size",
            "boobs_type": "boobs_type",
            "hair_color": "hair_color",
            "eye_color":  "eye_color",
        }.get(kind, "tags")

    def _upload_images(
        self,
        preview_path: str | None,
        og_path: str | None,
        slug: str,
    ) -> tuple[int, str | None, str | None]:
        """Upload preview and/or OG image to image-storage.
        og_path: explicit OG source; if None and preview_path set, auto-crop preview → OG.
        Returns (storage_id, preview_rel | None, og_rel | None). Raises on failure."""
        if not self._image_server:
            raise RuntimeError(
                "Image-сервер не задан. Откройте Настройки → Серверы и выберите Image-сервер."
            )
        import tempfile
        from pathlib import Path as _P
        from PIL import Image
        from uploader.bulk.image_uploader import resize_and_crop
        from uploader.upload.factory import upload_single_file

        server = self._image_server
        if not server.upload_path and self._config and self._config.default_image_server_upload_path:
            server = server.model_copy(
                update={"upload_path": self._config.default_image_server_upload_path}
            )

        folder = self._storage_folder()
        creds = self._config.get_server_creds(server.id) if self._config else {}
        tmps: list[_P] = []

        def _tmp() -> _P:
            p = _P(tempfile.mktemp(suffix=".webp"))
            tmps.append(p)
            return p

        try:
            preview_rel: str | None = None
            og_rel: str | None = None

            if preview_path:
                src = Image.open(preview_path).convert("RGB")
                img_preview = src.copy()
                img_preview.thumbnail((1920, 1080), Image.LANCZOS)
                t = _tmp()
                img_preview.save(str(t), "WEBP", quality=85)
                preview_rel = f"{folder}/{slug}/preview.webp"
                upload_single_file(t, preview_rel, server, creds, mirror_root=self._config.mirror_dir if self._config else "")

            # OG source: explicit picker → its file; otherwise → same source as preview
            og_source = og_path or preview_path
            if og_source:
                src_og = Image.open(og_source).convert("RGB")
                img_og = resize_and_crop(src_og, 1200, 630)
                t = _tmp()
                img_og.save(str(t), "WEBP", quality=85)
                og_rel = f"{folder}/{slug}/og.webp"
                upload_single_file(t, og_rel, server, creds, mirror_root=self._config.mirror_dir if self._config else "")

            return server.id, preview_rel, og_rel
        finally:
            for p in tmps:
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass

    def _on_accept(self) -> None:
        translations = []
        for form in self._forms.values():
            t = form.to_dict()
            if t:
                translations.append(t)

        if not translations:
            QMessageBox.warning(self, "Ошибка", "Заполните хотя бы одно название")
            return

        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import Qt as _Qt
        QApplication.setOverrideCursor(_Qt.CursorShape.WaitCursor)
        try:
            payload = {
                **self._kind_flags(),
                "is_active": self._is_active.isChecked(),
                "sort_order": self._sort_order.value(),
                "translations": translations,
            }

            if self._preview_picker.selected_path or self._og_picker.selected_path:
                import uuid
                slug = next(
                    (t.get("slug", "") for t in translations if t.get("language") == "ru"),
                    "",
                ) or uuid.uuid4().hex[:8]
                try:
                    sid, preview_rel, og_rel = self._upload_images(
                        self._preview_picker.selected_path or None,
                        self._og_picker.selected_path or None,
                        slug,
                    )
                    payload["image_storage_id"] = sid
                    if preview_rel:
                        payload["preview_image_path"] = preview_rel
                    if og_rel:
                        payload["og_image_path"] = og_rel
                except Exception as e:
                    QApplication.restoreOverrideCursor()
                    ans = QMessageBox.warning(
                        self,
                        "Ошибка загрузки изображения",
                        f"Не удалось загрузить изображение на хранилище:\n{e}\n\n"
                        "Создать тег без изображения?",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No,
                    )
                    QApplication.setOverrideCursor(_Qt.CursorShape.WaitCursor)
                    if ans != QMessageBox.StandardButton.Yes:
                        return

            self.created_tag = self._api.create_tag(payload)
            self.accept()
        except Exception as e:
            QMessageBox.critical(self, "Ошибка", str(e))
        finally:
            QApplication.restoreOverrideCursor()
