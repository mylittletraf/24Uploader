from __future__ import annotations

import json
import logging

from PySide6.QtCore import Qt, QDate, QObject, QRunnable, QTimer, QThreadPool, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from uploader.api.client import ApiClient
from uploader.api.models import ActorItem, StorageServer, TagItem
from uploader.config import AppConfig
from uploader.constants import SUPPORTED_LANGUAGES
from uploader.ui.widgets.actor_attr_widget import ATTR_FIELDS, AttrLoader, AttrPicker
from uploader.ui.widgets.image_picker_widget import ImagePickerWidget
from uploader.utils.slugify import slugify

log = logging.getLogger(__name__)

_SEO_DESC_MAX = 160

# Keep old names as aliases for any external references
_ATTR_FIELDS = ATTR_FIELDS
_AttrPicker  = AttrPicker


# ------------------------------------------------------------------ attr loader with image-server support

class _AttrLoadSignals(QObject):
    done         = Signal(str, object)   # kind, list[TagItem]
    image_server = Signal(object)        # StorageServer | None


class _AttrLoader(QRunnable):
    """Load attribute tags + image server sequentially (avoids parallel SSL crash)."""

    def __init__(self, api: ApiClient, image_server_id: int | None) -> None:
        super().__init__()
        self.signals = _AttrLoadSignals()
        self._api = api
        self._image_server_id = image_server_id

    def run(self) -> None:
        if self._image_server_id:
            try:
                servers = self._api.get_storage_servers("image")
                found = next((s for s in servers if s.id == self._image_server_id), None)
                self.signals.image_server.emit(found)
            except Exception as e:
                log.warning("Failed to load image server: %s", e)
                self.signals.image_server.emit(None)
        else:
            self.signals.image_server.emit(None)

        for kind, _ in ATTR_FIELDS:
            try:
                tags = self._api.get_tags(kind=kind)
                self.signals.done.emit(kind, tags)
            except Exception as e:
                log.warning("Failed to load attr tags for %s: %s", kind, e)


# ------------------------------------------------------------------ lang form

class _ActorLangForm(QWidget):
    """Per-language translation form with auto-slug and auto-SEO."""

    def __init__(self, language: str, parent=None) -> None:
        super().__init__(parent)
        self._language = language
        self._slug_manual = False
        self._seo_title_manual = False
        self._seo_desc_manual = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Имя *")
        self.slug_edit = QLineEdit()
        self.slug_edit.setPlaceholderText("url-slug (авто из имени)")
        self.bio_edit = QTextEdit()
        self.bio_edit.setPlaceholderText("Биография")
        self.bio_edit.setMaximumHeight(80)
        self.short_bio_edit = QLineEdit()
        self.short_bio_edit.setPlaceholderText("Краткая биография")

        seo_group = QGroupBox("SEO (авто, редактируется вручную)")
        seo_form = QFormLayout(seo_group)
        self.seo_title_edit = QLineEdit()
        self.seo_title_edit.setPlaceholderText("← из имени")
        self.seo_desc_edit = QLineEdit()
        self.seo_desc_edit.setPlaceholderText("← из биографии (до 160 символов)")
        seo_form.addRow("SEO title:", self.seo_title_edit)
        seo_form.addRow("SEO desc:", self.seo_desc_edit)

        form.addRow("Имя:", self.name_edit)
        form.addRow("Slug:", self.slug_edit)
        form.addRow("Биография:", self.bio_edit)
        form.addRow("Краткая биография:", self.short_bio_edit)
        layout.addLayout(form)
        layout.addWidget(seo_group)

        # Debounced timers
        self._name_timer = QTimer(singleShot=True)
        self._name_timer.timeout.connect(self._on_name_settled)
        self.name_edit.textChanged.connect(lambda _: self._name_timer.start(350))

        self._bio_timer = QTimer(singleShot=True)
        self._bio_timer.timeout.connect(self._on_bio_settled)
        self.bio_edit.textChanged.connect(lambda: self._bio_timer.start(350))

        # Manual-edit markers
        self.slug_edit.textEdited.connect(lambda t: setattr(self, "_slug_manual", bool(t.strip())))
        self.seo_title_edit.textEdited.connect(lambda t: setattr(self, "_seo_title_manual", bool(t.strip())))
        self.seo_desc_edit.textEdited.connect(lambda t: setattr(self, "_seo_desc_manual", bool(t.strip())))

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

    def _on_bio_settled(self) -> None:
        if self._seo_desc_manual:
            return
        bio = self.bio_edit.toPlainText().strip()
        self.seo_desc_edit.blockSignals(True)
        self.seo_desc_edit.setText(bio[:_SEO_DESC_MAX])
        self.seo_desc_edit.blockSignals(False)

    def to_dict(self) -> dict | None:
        name = self.name_edit.text().strip()
        if not name:
            return None
        t: dict = {
            "language": self._language,
            "name": name,
            "slug": self.slug_edit.text().strip() or slugify(name),
        }
        bio = self.bio_edit.toPlainText().strip()
        if bio:
            t["bio"] = bio
        short_bio = self.short_bio_edit.text().strip()
        if short_bio:
            t["short_bio"] = short_bio
        if self.seo_title_edit.text().strip():
            t["seo_title"] = self.seo_title_edit.text().strip()
        if self.seo_desc_edit.text().strip():
            t["seo_description"] = self.seo_desc_edit.text().strip()
        return t


# ------------------------------------------------------------------ dialog

class AddActorDialog(QDialog):
    def __init__(self, api: ApiClient, config: AppConfig | None = None, parent=None) -> None:
        super().__init__(parent)
        self._api = api
        self._config = config
        self._image_server: StorageServer | None = None
        self.created_actor: ActorItem | None = None
        self.setWindowTitle("Добавить актёра")
        self.setMinimumWidth(520)
        self.setMinimumHeight(640)
        self._attr_pickers: dict[str, _AttrPicker] = {}
        self._build_ui()
        self._start_attr_load()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        tabs = QTabWidget()
        tabs.addTab(self._basic_tab(), "Основное")
        tabs.addTab(self._appearance_tab(), "Внешность")
        tabs.addTab(self._translations_tab(), "Переводы")
        layout.addWidget(tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ------------------------------------------------------------------ tabs

    def _basic_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        photos_group = QGroupBox("Фото")
        photos_form = QFormLayout(photos_group)
        self._photo_picker = ImagePickerWidget("Фото актёра (drag-drop или выбрать)")
        self._cover_picker = ImagePickerWidget("Обложка (опц.)")
        photos_form.addRow("Фото:", self._photo_picker)
        photos_form.addRow("Обложка:", self._cover_picker)
        layout.addWidget(photos_group)

        info_group = QGroupBox("Основная информация")
        form = QFormLayout(info_group)

        self._gender_combo = QComboBox()
        self._gender_combo.addItems(["woman", "man", "unknown"])

        self._birth_date = QDateEdit()
        self._birth_date.setCalendarPopup(True)
        self._birth_date.setSpecialValueText("Не указана")
        self._birth_date.setDate(QDate(1990, 1, 1))
        self._birth_date_none = QCheckBox("Не указывать")
        self._birth_date_none.setChecked(False)
        self._birth_date_none.toggled.connect(self._birth_date.setDisabled)

        self._is_active = QCheckBox("Активен")
        self._is_active.setChecked(True)

        self._aliases_edit = QLineEdit()
        self._aliases_edit.setPlaceholderText("Псевдонимы через запятую")

        form.addRow("Пол:", self._gender_combo)
        form.addRow("Дата рождения:", self._birth_date)
        form.addRow("", self._birth_date_none)
        form.addRow("", self._is_active)
        form.addRow("Псевдонимы:", self._aliases_edit)
        layout.addWidget(info_group)
        layout.addStretch()
        return w

    def _appearance_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        body_group = QGroupBox("Параметры тела")
        form = QFormLayout(body_group)

        self._height_spin = QSpinBox()
        self._height_spin.setRange(0, 250)
        self._height_spin.setSpecialValueText("—")

        self._weight_spin = QSpinBox()
        self._weight_spin.setRange(0, 300)
        self._weight_spin.setSpecialValueText("—")

        form.addRow("Рост (см):", self._height_spin)
        form.addRow("Вес (кг):", self._weight_spin)
        layout.addWidget(body_group)

        attrs_group = QGroupBox("Атрибуты")
        attrs_form = QFormLayout(attrs_group)

        for kind, label in _ATTR_FIELDS:
            picker = _AttrPicker(kind, self._api, parent=attrs_group)
            self._attr_pickers[kind] = picker
            attrs_form.addRow(label, picker)

        layout.addWidget(attrs_group)
        layout.addStretch()
        return w

    def _translations_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        tabs = QTabWidget()
        self._trans_forms: dict[str, _ActorLangForm] = {}
        for lang in SUPPORTED_LANGUAGES:
            form = _ActorLangForm(language=lang)
            tabs.addTab(form, lang.upper())
            self._trans_forms[lang] = form
        layout.addWidget(tabs)
        return w

    # ------------------------------------------------------------------ attr loading

    def _start_attr_load(self) -> None:
        server_id = self._config.default_image_server_id if self._config else None
        loader = _AttrLoader(self._api, server_id)
        loader.signals.done.connect(self._on_attrs_loaded)
        loader.signals.image_server.connect(self._on_image_server_loaded)
        # Multi-emit loader (done per kind + image_server) — pin for its lifetime so
        # PySide6 can't GC its signals object mid-flight (0xC0000005).
        self._attr_loader = loader
        QThreadPool.globalInstance().start(loader)

    def _on_attrs_loaded(self, kind: str, tags: object) -> None:
        picker = self._attr_pickers.get(kind)
        if picker is not None:
            picker.load_items(tags)  # type: ignore[arg-type]

    def _on_image_server_loaded(self, server: object) -> None:
        self._image_server = server  # type: ignore[assignment]

    # ------------------------------------------------------------------ submit

    def _upload_image(self, local_path: str, rel_path: str) -> tuple[int, str]:
        """Convert to webp, upload to image-storage. Returns (storage_id, rel_path). Raises on failure."""
        if not self._image_server:
            raise RuntimeError(
                "Image-сервер не задан. Откройте Настройки → Серверы и выберите Image-сервер."
            )
        import tempfile
        from pathlib import Path as _P
        from PIL import Image
        from uploader.upload.factory import upload_single_file

        server = self._image_server
        # If API didn't return upload_path, use the locally configured override
        if not server.upload_path and self._config and self._config.default_image_server_upload_path:
            server = server.model_copy(
                update={"upload_path": self._config.default_image_server_upload_path}
            )

        tmp = _P(tempfile.mktemp(suffix=".webp"))
        try:
            img = Image.open(local_path).convert("RGB")
            img.thumbnail((1920, 1080), Image.LANCZOS)
            img.save(str(tmp), "WEBP", quality=85)
            creds = self._config.get_server_creds(server.id) if self._config else {}
            upload_single_file(tmp, rel_path, server, creds, mirror_root=self._config.mirror_dir if self._config else "")
            return server.id, rel_path
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass

    def _on_accept(self) -> None:
        translations = []
        for form in self._trans_forms.values():
            t = form.to_dict()
            if t:
                translations.append(t)

        if not translations:
            QMessageBox.warning(self, "Ошибка", "Заполните хотя бы имя актёра (вкладка Переводы)")
            return

        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import Qt as _Qt
        QApplication.setOverrideCursor(_Qt.CursorShape.WaitCursor)
        try:
            self._do_accept(translations)
        finally:
            QApplication.restoreOverrideCursor()

    def _do_accept(self, translations: list) -> None:
        import uuid
        aliases = [a.strip().title() for a in self._aliases_edit.text().split(",") if a.strip()]
        data: dict = {
            "gender": self._gender_combo.currentText(),
            "is_active": self._is_active.isChecked(),
            "translations": translations,
            "aliases": aliases,
        }

        if self._height_spin.value():
            data["height"] = self._height_spin.value()
        if self._weight_spin.value():
            data["weight"] = self._weight_spin.value()
        if not self._birth_date_none.isChecked():
            data["birth_date"] = self._birth_date.date().toString("yyyy-MM-dd")

        for field, kind in [
            ("country_id",    "country"),
            ("body_type_id",  "body_type"),
            ("bra_size_id",   "bra_size"),
            ("boobs_type_id", "boobs_type"),
            ("hair_color_id", "hair_color"),
            ("eye_color_id",  "eye_color"),
        ]:
            v = self._attr_pickers[kind].value()
            if v is not None:
                data[field] = v

        # Upload images to storage (JSON fields, no multipart)
        uid = uuid.uuid4().hex[:12]
        has_images = bool(self._photo_picker.selected_path or self._cover_picker.selected_path)
        upload_ok = True

        if has_images:
            try:
                if self._photo_picker.selected_path:
                    sid, path = self._upload_image(
                        self._photo_picker.selected_path, f"actors/{uid}/photo.webp"
                    )
                    data["image_storage_id"] = sid
                    data["photo_path"] = path

                if self._cover_picker.selected_path:
                    sid, path = self._upload_image(
                        self._cover_picker.selected_path, f"actors/{uid}/cover.webp"
                    )
                    if "image_storage_id" not in data:
                        data["image_storage_id"] = sid
                    data["cover_path"] = path

            except Exception as e:
                upload_ok = False
                ans = QMessageBox.warning(
                    self,
                    "Ошибка загрузки изображения",
                    f"Не удалось загрузить фото на хранилище:\n{e}\n\n"
                    "Создать актёра без фото?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return

        try:
            self.created_actor = self._api.create_actor(data)
            self.accept()
        except Exception as e:
            QMessageBox.critical(self, "Ошибка", str(e))
