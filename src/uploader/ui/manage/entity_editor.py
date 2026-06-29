from __future__ import annotations

import logging
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QThreadPool, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSplitter,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from uploader.api.client import ApiClient
from uploader.api.models import ActorItem, CollectionItem, TagItem, VideoDetail
from uploader.bulk.image_uploader import (
    CROP_SPECS, OG_AUTO_ROLES, prepare_image, prepare_og_image, upload_image_to_storage,
)
from uploader.config import AppConfig
from uploader.ui.widgets.actor_attr_widget import ATTR_FIELDS, AttrLoader, AttrPicker
from uploader.ui.widgets.multiselect_widget import SearchableMultiSelect
from uploader.ui.widgets.video_search_widget import VideoSearchMultiSelect, VideoSearchPicker
from uploader.utils.slugify import slugify

log = logging.getLogger(__name__)

_LANGUAGES = [
    ("ru", "Русский"),
    ("en", "English"),
    ("es", "Español"),
    ("fr", "Français"),
    ("de", "Deutsch"),
    ("zh", "中文"),
]

# entity_type → image roles available
IMAGE_ROLES: dict[str, list[tuple[str, str]]] = {
    "video": [("video_poster", "Постер (16:9)")],
    "actor": [("actor_photo", "Фото (3:4, 1200×1600)"), ("actor_cover", "Обложка (16:9, 1920×1080)"), ("actor_og", "OG-изображение")],
    "tag": [("tag_icon", "Превью (1:1, 600×600)"), ("tag_og", "OG-изображение")],
    "category": [("category_poster", "Превью (1:1, 600×600)"), ("category_og", "OG-изображение")],
    "studio": [("studio_preview", "Логотип (≤512, прозрачный)"), ("studio_og", "OG-изображение")],
    "collection": [("collection_cover", "Обложка (16:9, 1920×1080)"), ("collection_og", "OG-изображение")],
}


_IMG_THUMB_SIZES: dict[str, tuple[int, int]] = {
    "video_poster":    (100, 56),
    "actor_photo":     (54,  72),
    "actor_cover":     (140, 79),
    "actor_og":        (72,  38),
    "tag_icon":        (40,  40),
    "tag_og":          (72,  38),
    "category_poster": (56,  56),
    "category_og":     (72,  38),
    "studio_preview":  (56,  56),
    "studio_og":       (72,  38),
    "collection_cover": (140, 79),
    "collection_og":   (72,  38),
}


class _UrlImageLoader(QThread):
    loaded = Signal(bytes)
    failed = Signal()

    def __init__(self, url: str, parent=None) -> None:
        super().__init__(parent)
        self._url = url

    def run(self) -> None:
        try:
            import httpx
            r = httpx.get(self._url, timeout=10, follow_redirects=True, verify=False)
            if r.status_code == 200:
                self.loaded.emit(bytes(r.content))
            else:
                self.failed.emit()
        except Exception:
            self.failed.emit()


class _ImageThumb(QLabel):
    def __init__(self, w: int = 100, h: int = 56, parent=None) -> None:
        super().__init__(parent)
        self._w, self._h = w, h
        self.setFixedSize(w, h)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(
            "background:#1e2228; border:1px solid #30363d; color:#8b949e; font-size:9px;"
        )
        self._loader: _UrlImageLoader | None = None
        self.setText("—")

    def load_url(self, url: str) -> None:
        if not url:
            self.setText("—")
            return
        self.setText("…")
        self._loader = _UrlImageLoader(url, self)
        self._loader.loaded.connect(self._on_data)
        self._loader.failed.connect(lambda: self.setText("✗"))
        self._loader.start()

    def _on_data(self, data: bytes) -> None:
        px = QPixmap()
        px.loadFromData(data)
        if not px.isNull():
            self.setText("")
            self.setPixmap(px.scaled(
                self._w, self._h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))
        else:
            self.setText("✗")


class _VideoPreview(QWidget):
    """Poster + HLS player that lives in the left preview panel."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._hls_url: str = ""
        self._player = None
        self._audio  = None
        self._build()

    def _build(self) -> None:
        from PySide6.QtMultimediaWidgets import QVideoWidget
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(3)

        self._thumb = _ImageThumb(290, 163)
        self._thumb.setFixedSize(290, 163)
        root.addWidget(self._thumb)

        self._video_w = QVideoWidget()
        self._video_w.setFixedSize(290, 163)
        self._video_w.hide()
        root.addWidget(self._video_w)

        # Seek slider
        self._slider = QSlider(Qt.Orientation.Horizontal)
        self._slider.setRange(0, 1000)
        self._slider.setEnabled(False)
        self._slider.sliderPressed.connect(self._on_slider_pressed)
        self._slider.sliderReleased.connect(self._on_slider_released)
        self._slider.sliderMoved.connect(self._on_slider_moved)
        root.addWidget(self._slider)

        # Row 1: play/stop + time
        ctrl = QHBoxLayout()
        self._play_btn = QPushButton("▶ Воспроизвести")
        self._play_btn.setEnabled(False)
        self._play_btn.clicked.connect(self._toggle)
        ctrl.addWidget(self._play_btn)
        self._stop_btn = QPushButton("■")
        self._stop_btn.setFixedWidth(28)
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self.stop)
        ctrl.addWidget(self._stop_btn)
        self._time_lbl = QLabel("0:00 / 0:00")
        self._time_lbl.setStyleSheet("font-size:10px; color:#8b949e;")
        ctrl.addWidget(self._time_lbl)
        root.addLayout(ctrl)

        # Row 2: mute + speed
        row2 = QHBoxLayout()
        self._mute_btn = QPushButton("🔊")
        self._mute_btn.setFixedWidth(32)
        self._mute_btn.setToolTip("Выкл. звук")
        self._mute_btn.clicked.connect(self._toggle_mute)
        row2.addWidget(self._mute_btn)

        self._speed_slider = QSlider(Qt.Orientation.Horizontal)
        self._speed_slider.setRange(1, 500)
        self._speed_slider.setValue(1)
        self._speed_slider.setToolTip("Скорость воспроизведения")
        self._speed_slider.valueChanged.connect(self._on_speed_changed)
        row2.addWidget(self._speed_slider, stretch=1)

        self._speed_lbl = QLabel("1×")
        self._speed_lbl.setFixedWidth(38)
        self._speed_lbl.setStyleSheet("font-size:10px; color:#8b949e;")
        row2.addWidget(self._speed_lbl)
        root.addLayout(row2)

        self._seeking = False
        self._muted = False

    def set_source(self, poster_url: str | None, hls_url: str | None) -> None:
        self.stop()
        self._hls_url = hls_url or ""
        self._thumb.load_url(poster_url or "")
        self._play_btn.setEnabled(bool(hls_url))

    def stop(self) -> None:
        if self._player:
            from PySide6.QtCore import QUrl
            self._player.stop()
            self._player.setSource(QUrl())
        self._video_w.hide()
        self._thumb.show()
        self._play_btn.setText("▶ Воспроизвести")
        self._stop_btn.setEnabled(False)
        self._slider.setValue(0)
        self._slider.setEnabled(False)
        self._time_lbl.setText("0:00 / 0:00")
        self._speed_slider.setValue(1)
        self._speed_lbl.setText("1×")

    def _toggle(self) -> None:
        from PySide6.QtMultimedia import QMediaPlayer
        if (self._player
                and self._player.playbackState()
                == QMediaPlayer.PlaybackState.PlayingState):
            self._player.pause()
            self._play_btn.setText("▶ Продолжить")
        else:
            self._start_play()

    def _start_play(self) -> None:
        from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
        from PySide6.QtCore import QUrl
        if not self._player:
            self._player = QMediaPlayer(self)
            self._audio  = QAudioOutput(self)
            self._player.setAudioOutput(self._audio)
            self._player.setVideoOutput(self._video_w)
            self._player.playbackStateChanged.connect(self._on_state)
            self._player.positionChanged.connect(self._on_position)
            self._player.durationChanged.connect(self._on_duration)
        self._audio.setMuted(self._muted)
        self._player.setPlaybackRate(float(self._speed_slider.value()))
        self._player.setSource(QUrl(self._hls_url))
        self._player.play()
        self._thumb.hide()
        self._video_w.show()
        self._play_btn.setText("⏸ Пауза")
        self._stop_btn.setEnabled(True)
        self._slider.setEnabled(True)

    def _on_state(self, state) -> None:
        from PySide6.QtMultimedia import QMediaPlayer
        if state == QMediaPlayer.PlaybackState.StoppedState:
            self.stop()

    def _on_duration(self, duration_ms: int) -> None:
        self._slider.setRange(0, max(duration_ms, 1))
        self._time_lbl.setText(f"0:00 / {self._fmt(duration_ms)}")

    def _on_position(self, pos_ms: int) -> None:
        if not self._seeking and self._player:
            self._slider.blockSignals(True)
            self._slider.setValue(pos_ms)
            self._slider.blockSignals(False)
            dur = self._player.duration()
            self._time_lbl.setText(f"{self._fmt(pos_ms)} / {self._fmt(dur)}")

    def _on_slider_pressed(self) -> None:
        self._seeking = True

    def _on_slider_released(self) -> None:
        self._seeking = False
        if self._player:
            self._player.setPosition(self._slider.value())

    def _on_slider_moved(self, value: int) -> None:
        if self._player:
            dur = self._player.duration()
            self._time_lbl.setText(f"{self._fmt(value)} / {self._fmt(dur)}")

    def _toggle_mute(self) -> None:
        self._muted = not self._muted
        if self._audio:
            self._audio.setMuted(self._muted)
        self._mute_btn.setText("🔇" if self._muted else "🔊")

    def _on_speed_changed(self, value: int) -> None:
        self._speed_lbl.setText(f"{value}×")
        if self._player:
            self._player.setPlaybackRate(float(value))

    @staticmethod
    def _fmt(ms: int) -> str:
        s = ms // 1000
        return f"{s // 60}:{s % 60:02d}"


class _PreviewPanel(QWidget):
    """Left panel — shows media for the currently loaded entity."""

    _W = 300

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedWidth(self._W)
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 8, 4)
        root.setSpacing(6)

        # Video section
        self._video = _VideoPreview()
        root.addWidget(self._video)

        # Actor photo — 3:4 portrait (1200×1600)
        self._photo_lbl = QLabel("<b>Фото</b>")
        pw = self._W - 12
        ph = (pw * 4) // 3
        self._photo = _ImageThumb(pw, ph)
        root.addWidget(self._photo_lbl)
        root.addWidget(self._photo)

        # Actor cover — 16:9 (1920×1080)
        self._cover_lbl = QLabel("<b>Обложка</b>")
        cw = self._W - 12
        ch = max((cw * 9) // 16, 20)
        self._cover = _ImageThumb(cw, ch)
        root.addWidget(self._cover_lbl)
        root.addWidget(self._cover)

        # Tag/category image
        self._img_lbl = QLabel("<b>Изображение</b>")
        self._img = _ImageThumb(128, 128)
        root.addWidget(self._img_lbl)
        root.addWidget(self._img)

        # Slot for categories widget (injected from EntityEditorPanel)
        self._cats_area = QWidget()
        QVBoxLayout(self._cats_area).setContentsMargins(0, 0, 0, 0)
        self._cats_area.hide()
        from PySide6.QtWidgets import QSizePolicy
        self._cats_area.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        root.addWidget(self._cats_area, stretch=1)

        self.clear()

    def embed_categories(self, widget: QWidget) -> None:
        """Place the categories multiselect inside the left panel."""
        self._cats_area.layout().addWidget(widget)

    def clear(self) -> None:
        self._video.stop()
        for w in (self._video, self._photo_lbl, self._photo,
                  self._cover_lbl, self._cover, self._img_lbl, self._img,
                  self._cats_area):
            w.hide()

    def show_video(self, poster_url: str | None, hls_url: str | None) -> None:
        self.clear()
        self._video.set_source(poster_url, hls_url)
        self._video.show()
        self._cats_area.show()

    def show_actor(self, photo_url: str | None, cover_url: str | None) -> None:
        self.clear()
        self._photo_lbl.show()
        self._photo.show()
        self._photo.load_url(photo_url or "")
        if cover_url:
            self._cover_lbl.show()
            self._cover.show()
            self._cover.load_url(cover_url)

    def show_tag_image(self, url: str | None, label: str = "Изображение") -> None:
        self.clear()
        self._img_lbl.setText(f"<b>{label}</b>")
        self._img_lbl.show()
        self._img.show()
        self._img.load_url(url or "")

    def update_image(self, role: str, url: str) -> None:
        if role == "video_poster":
            self._video.set_source(url, self._video._hls_url)
        elif role == "actor_photo":
            self._photo.load_url(url)
        elif role == "actor_cover":
            self._cover.load_url(url)
        elif role in ("tag_icon", "category_poster", "collection_cover", "collection_og"):
            self._img.load_url(url)


class _EntityLoader(QThread):
    loaded_video = Signal(object)
    loaded_actor = Signal(object)
    loaded_tag = Signal(object)
    loaded_collection = Signal(object)
    error = Signal(str)

    def __init__(self, api: ApiClient, entity_type: str, entity_id: int, parent=None) -> None:
        super().__init__(parent)
        self._api = api
        self._type = entity_type
        self._id = entity_id

    def run(self) -> None:
        try:
            if self._type == "video":
                self.loaded_video.emit(self._api.get_video(self._id))
            elif self._type == "actor":
                # Use get_actors with a narrow search by id via a direct call if available
                actors = self._api.get_actors(limit=1, offset=0)
                # Fallback: find in full list
                actors_all = self._api.get_actors(limit=500)
                match = next((a for a in actors_all if a.id == self._id), None)
                if match:
                    self.loaded_actor.emit(match)
                else:
                    self.error.emit(f"Актёр {self._id} не найден")
            elif self._type in ("tag", "category"):
                tags = self._api.get_tags(limit=500)
                match = next((t for t in tags if t.id == self._id), None)
                if match:
                    self.loaded_tag.emit(match)
                else:
                    self.error.emit(f"Тег {self._id} не найден")
            elif self._type == "studio":
                studios = self._api.get_studios(limit=500)
                match = next((t for t in studios if t.id == self._id), None)
                if match:
                    self.loaded_tag.emit(match)
                else:
                    self.error.emit(f"Студия {self._id} не найдена")
            elif self._type == "collection":
                self.loaded_collection.emit(self._api.get_collection(self._id))
        except Exception as e:
            self.error.emit(str(e))


def _tag_storage_folder(t) -> str:
    """Map TagItem kind flags → storage base folder."""
    if t.is_category:   return "category"
    if t.is_studio:     return "studio"
    if getattr(t, "is_country", False):    return "country"
    if getattr(t, "is_body_type", False):  return "body_type"
    if getattr(t, "is_bra_size", False):   return "bra_size"
    if getattr(t, "is_boobs_type", False): return "boobs_type"
    if getattr(t, "is_hair_color", False): return "hair_color"
    if getattr(t, "is_eye_color", False):  return "eye_color"
    if getattr(t, "is_ethnicity", False):  return "ethnicity"
    return "tags"


# role → filename on storage (without .webp)
_ROLE_FILENAME: dict[str, str] = {
    "actor_photo":     "photo",
    "actor_cover":     "cover",
    "actor_og":        "og",
    "tag_icon":        "preview",
    "tag_og":          "og",
    "category_og":     "og",
    "studio_preview":  "preview",
    "studio_og":       "og",
    "video_poster":    "poster",
    "category_poster": "preview",
    "collection_cover": "cover",
    "collection_og":   "og",
}


class _ImageUploadWorker(QThread):
    finished = Signal(str, str)  # role, remote_path
    error = Signal(str, str)     # role, message

    def __init__(
        self,
        source: Path,
        role: str,
        entity_type: str,
        entity_id: int,
        entity_slug: str,
        api: ApiClient,
        config: AppConfig,
        entity_folder: str = "",
        crop_box: tuple[int, int, int, int] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._source = source
        self._role = role
        self._entity_type = entity_type
        self._entity_id = entity_id
        self._entity_slug = entity_slug
        self._entity_folder = entity_folder
        self._crop_box = crop_box
        self._api = api
        self._config = config

    def run(self) -> None:
        try:
            # Get image storage server — prefer the one configured in settings
            servers = self._api.get_storage_servers(server_type="image")
            if not servers:
                servers = self._api.get_storage_servers(server_type="video")
            if not servers:
                self.error.emit(self._role, "Нет доступных image storage серверов")
                return
            preferred_id = self._config.default_image_server_id if self._config else None
            server = next((s for s in servers if s.id == preferred_id), servers[0])

            with tempfile.NamedTemporaryFile(suffix=".webp", delete=False) as tmp:
                out_path = Path(tmp.name)
            prepare_image(self._source, self._role, out_path, crop_box=self._crop_box)

            filename = _ROLE_FILENAME.get(self._role, self._role)
            slug = self._entity_slug or str(self._entity_id)
            folder = self._entity_folder or (
                "tags" if self._entity_type == "tag" else self._entity_type
            )
            if self._entity_type in ("actor", "collection"):
                subpath = f"{self._entity_type}/{self._entity_id}/{filename}.webp"
            else:
                subpath = f"{folder}/{slug}/{filename}.webp"

            upload_image_to_storage(out_path, server, subpath, self._config)

            # Patch entity with the correct path field per role
            payload: dict = {"image_storage_id": server.id}
            if self._entity_type == "actor":
                if self._role == "actor_photo":
                    payload["photo_path"] = subpath
                elif self._role == "actor_cover":
                    payload["cover_path"] = subpath
                elif self._role == "actor_og":
                    payload["og_image_path"] = subpath
                self._api.patch_actor(self._entity_id, payload)
            elif self._entity_type in ("tag", "category", "studio"):
                if self._role.endswith("_og"):
                    payload["og_image_path"] = subpath
                else:
                    payload["preview_image_path"] = subpath
                self._api.patch_tag(self._entity_id, payload)
            elif self._entity_type == "collection":
                if self._role == "collection_og":
                    payload["og_image_path"] = subpath
                else:
                    payload["cover_image_path"] = subpath
                self._api.patch_collection(self._entity_id, payload)
            elif self._entity_type == "video":
                self._api.patch_video(self._entity_id, payload)

            # Auto-generate OG image (1200×630) from primary image if applicable
            if self._role in OG_AUTO_ROLES:
                og_tmp = out_path.with_suffix(".og.webp")
                try:
                    prepare_og_image(Path(self._source), og_tmp)
                    og_filename = _ROLE_FILENAME.get(OG_AUTO_ROLES[self._role], "og")
                    if self._entity_type in ("actor", "collection"):
                        og_subpath = f"{self._entity_type}/{self._entity_id}/{og_filename}.webp"
                    else:
                        og_subpath = f"{folder}/{slug}/{og_filename}.webp"
                    upload_image_to_storage(og_tmp, server, og_subpath, self._config)
                    og_payload: dict = {
                        "image_storage_id": server.id,
                        "og_image_path": og_subpath,
                    }
                    if self._entity_type == "actor":
                        self._api.patch_actor(self._entity_id, og_payload)
                    elif self._entity_type in ("tag", "category", "studio"):
                        self._api.patch_tag(self._entity_id, og_payload)
                    elif self._entity_type == "collection":
                        self._api.patch_collection(self._entity_id, og_payload)
                except Exception as og_err:
                    log.warning("Auto OG image failed for role %s: %s", self._role, og_err)
                finally:
                    og_tmp.unlink(missing_ok=True)

            self.finished.emit(self._role, subpath)
        except Exception as e:
            self.error.emit(self._role, str(e))


class EntityEditorPanel(QWidget):
    """Universal editor for videos, actors, tags, categories."""

    def __init__(self, config: AppConfig, api: ApiClient, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self._api = api
        self._entity_type: str = ""
        self._entity_id: int = 0
        self._entity_slug = ""
        self._entity_folder = ""
        self._loader: _EntityLoader | None = None
        self._img_workers: list[_ImageUploadWorker] = []
        self._img_thumbs: dict[str, _ImageThumb] = {}
        self._storage_map: dict[int, object] = {}  # id -> StorageServer
        self._build_ui()
        self._load_storage_servers()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(splitter)

        # ---- Left: preview panel ----
        # _cats_w must be created before _preview so it can be embedded
        self._cats_w = SearchableMultiSelect(label="Категории")
        self._cats_w.set_expand(item_width=160)
        self._preview = _PreviewPanel()
        self._preview.embed_categories(self._cats_w)
        splitter.addWidget(self._preview)

        # ---- Right: scrollable form ----
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)

        content = QWidget()
        self._root = QVBoxLayout(content)
        self._root.setContentsMargins(8, 8, 8, 8)
        self._root.setSpacing(8)

        self._header_lbl = QLabel("<b>Редактор</b>")
        self._root.addWidget(self._header_lbl)

        # Translations
        trans_group = QGroupBox("Переводы")
        tg = QVBoxLayout(trans_group)
        self._lang_tabs = QTabWidget()
        self._title_edits: dict[str, QLineEdit] = {}
        self._slug_edits: dict[str, QLineEdit] = {}
        self._slug_manual: dict[str, bool] = {}
        self._desc_edits: dict[str, QTextEdit] = {}
        self._aliases_edits: dict[str, QLineEdit] = {}
        self._alias_row_labels: dict[str, QLabel] = {}
        for code, label in _LANGUAGES:
            tab = QWidget()
            fl = QFormLayout(tab)

            te = QLineEdit()
            self._title_edits[code] = te
            fl.addRow("Название:", te)

            ae = QLineEdit()
            ae.setPlaceholderText("alias1, alias2, ...")
            self._aliases_edits[code] = ae
            alias_lbl = QLabel("Псевдонимы:")
            self._alias_row_labels[code] = alias_lbl
            fl.addRow(alias_lbl, ae)
            alias_lbl.setVisible(False)
            ae.setVisible(False)

            se = QLineEdit()
            se.setPlaceholderText("авто из названия")
            self._slug_edits[code] = se
            self._slug_manual[code] = False
            fl.addRow("Slug:", se)

            de = QTextEdit()
            de.setMaximumHeight(80)
            self._desc_edits[code] = de
            fl.addRow("Описание:", de)

            self._lang_tabs.addTab(tab, label)

            te.textChanged.connect(lambda text, c=code: self._auto_slug(c, text))
            se.textEdited.connect(lambda text, c=code: self._slug_manual.__setitem__(c, bool(text.strip())))

        tg.addWidget(self._lang_tabs)
        self._root.addWidget(trans_group)

        # Tag-specific attributes (kind selector) — only shown for tag entities
        from PySide6.QtWidgets import QComboBox as _QCB
        self._tag_attrs_group = QGroupBox("Тип тега")
        tag_meta_form = QFormLayout(self._tag_attrs_group)
        self._tag_kind_combo = _QCB()
        for _lbl, _val in [
            ("Контент-тег",         "content"),
            ("Категория",           "category"),
            ("Студия",              "studio"),
            ("Страна",              "country"),
            ("Телосложение",        "body_type"),
            ("Размер груди",        "bra_size"),
            ("Тип груди",           "boobs_type"),
            ("Цвет волос",          "hair_color"),
            ("Цвет глаз",           "eye_color"),
            ("Этническая принадлежность", "ethnicity"),
        ]:
            self._tag_kind_combo.addItem(_lbl, _val)
        tag_meta_form.addRow("Тип:", self._tag_kind_combo)
        self._tag_kind_combo.currentIndexChanged.connect(self._on_tag_kind_changed)
        self._tag_attrs_group.setVisible(False)
        self._root.addWidget(self._tag_attrs_group)

        # Actor attributes (only for actor entity_type)
        self._attr_group = QGroupBox("Атрибуты актёра")
        attr_form = QFormLayout(self._attr_group)
        from PySide6.QtWidgets import QCheckBox, QSpinBox
        self._birth_date_edit = QLineEdit()
        self._birth_date_edit.setPlaceholderText("1990-05-12 (ГГГГ-ММ-ДД)")
        attr_form.addRow("Дата рождения:", self._birth_date_edit)
        self._birth_place_edit = QLineEdit()
        self._birth_place_edit.setPlaceholderText("Прага, Чехия")
        attr_form.addRow("Место рождения:", self._birth_place_edit)
        self._height_spin = QSpinBox()
        self._height_spin.setRange(0, 300)
        self._height_spin.setSuffix(" см")
        self._height_spin.setSpecialValueText("—")
        attr_form.addRow("Рост:", self._height_spin)
        self._weight_spin = QSpinBox()
        self._weight_spin.setRange(0, 500)
        self._weight_spin.setSuffix(" кг")
        self._weight_spin.setSpecialValueText("—")
        attr_form.addRow("Вес:", self._weight_spin)
        self._career_start_spin = QSpinBox()
        self._career_start_spin.setRange(0, 2100)
        self._career_start_spin.setSpecialValueText("—")
        attr_form.addRow("Начало карьеры:", self._career_start_spin)
        self._career_end_spin = QSpinBox()
        self._career_end_spin.setRange(0, 2100)
        self._career_end_spin.setSpecialValueText("—")
        attr_form.addRow("Конец карьеры:", self._career_end_spin)
        self._wikidata_edit = QLineEdit()
        self._wikidata_edit.setPlaceholderText("Q42")
        attr_form.addRow("Wikidata ID:", self._wikidata_edit)
        self._ext_links_edit = QTextEdit()
        self._ext_links_edit.setPlaceholderText("https://instagram.com/x\nhttps://twitter.com/x")
        self._ext_links_edit.setMaximumHeight(60)
        attr_form.addRow("Внешние ссылки:", self._ext_links_edit)
        self._is_indexable_cb = QCheckBox("Индексируется")
        self._is_indexable_cb.setChecked(True)
        attr_form.addRow("", self._is_indexable_cb)
        self._measurements_edit = QLineEdit()
        self._measurements_edit.setPlaceholderText("90-60-90")
        attr_form.addRow("Параметры:", self._measurements_edit)
        self._piercings_edit = QLineEdit()
        self._piercings_edit.setPlaceholderText("пупок, язык")
        attr_form.addRow("Пирсинг:", self._piercings_edit)
        self._has_tattoos_cb = QCheckBox("Есть татуировки")
        attr_form.addRow("", self._has_tattoos_cb)
        self._attr_pickers: dict[str, AttrPicker] = {}
        for kind, label in ATTR_FIELDS:
            picker = AttrPicker(kind, self._api)
            self._attr_pickers[kind] = picker
            attr_form.addRow(f"{label}:", picker)
        self._common_tags_w = SearchableMultiSelect(label="Общие теги (контент + категории)")
        self._common_tags_w.set_expand(item_width=160)
        self._pending_common_tags: list = []
        self._common_by_uuid: dict | None = None
        self._common_by_slug: dict = {}
        attr_form.addRow(self._common_tags_w)
        self._attr_group.setVisible(False)
        self._root.addWidget(self._attr_group)

        # Tags + Actors (only shown for video) — vertical 60 / 40 height split
        self._tax_group = QGroupBox("Теги и актёры")
        taxg = QVBoxLayout(self._tax_group)
        taxg.setSpacing(6)
        self._tags_w = SearchableMultiSelect(label="Теги")
        self._tags_w.set_expand(item_width=160)
        self._actors_w = SearchableMultiSelect(label="Актёры")
        self._actors_w.set_expand(item_width=190)
        taxg.addWidget(self._tags_w, stretch=3)   # 60% высоты
        taxg.addWidget(self._actors_w, stretch=2)  # 40% высоты
        self._tax_group.setMinimumHeight(280)
        self._root.addWidget(self._tax_group, stretch=1)

        # Collection-specific section (params + composition) — only for collections
        self._build_collection_group()

        # Image upload section
        self._img_group = QGroupBox("Изображения")
        self._img_layout = QVBoxLayout(self._img_group)
        self._root.addWidget(self._img_group)

        # Save button
        btn_row = QHBoxLayout()
        save_btn = QPushButton("💾 Сохранить")
        save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(save_btn)
        btn_row.addStretch()
        self._root.addLayout(btn_row)
        self._root.addStretch()

        scroll.setWidget(content)
        splitter.addWidget(scroll)
        splitter.setStretchFactor(0, 0)  # preview: fixed
        splitter.setStretchFactor(1, 1)  # form: expands
        splitter.setSizes([310, 700])

    # ------------------------------------------------------------------ load

    def _auto_slug(self, code: str, text: str) -> None:
        if not self._slug_manual.get(code):
            se = self._slug_edits[code]
            se.blockSignals(True)
            se.setText(slugify(text))
            se.blockSignals(False)

    def _build_collection_group(self) -> None:
        """Collection-only group: scalar params + composition (visible for collections)."""
        from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QSpinBox

        self._coll_loaded = False
        self._collection_group = QGroupBox("Коллекция")
        cg = QVBoxLayout(self._collection_group)

        params_form = QFormLayout()
        self._coll_sort_mode = QComboBox()
        for _lbl, _val in [("Новые", "newest"), ("Популярные", "popular"),
                           ("В тренде", "trending"), ("Больше лайков", "most_liked")]:
            self._coll_sort_mode.addItem(_lbl, _val)
        params_form.addRow("Сортировка видео:", self._coll_sort_mode)

        self._coll_is_active = QCheckBox("Активна (видна публично)")
        params_form.addRow("", self._coll_is_active)
        self._coll_is_indexable = QCheckBox("Индексируется")
        self._coll_is_indexable.setChecked(True)
        params_form.addRow("", self._coll_is_indexable)

        self._coll_sort_order = QSpinBox()
        self._coll_sort_order.setRange(0, 9999)
        params_form.addRow("Порядок (sort_order):", self._coll_sort_order)

        self._coll_published_at = QLineEdit()
        self._coll_published_at.setPlaceholderText("2026-06-28T10:00:00Z (опц.)")
        params_form.addRow("Дата публикации:", self._coll_published_at)

        self._coll_canonical = QLineEdit()
        params_form.addRow("Canonical URL:", self._coll_canonical)
        self._coll_meta_robots = QLineEdit()
        self._coll_meta_robots.setPlaceholderText("index, follow")
        params_form.addRow("Meta robots:", self._coll_meta_robots)

        self._coll_priority = QDoubleSpinBox()
        self._coll_priority.setRange(0.0, 1.0)
        self._coll_priority.setSingleStep(0.1)
        self._coll_priority.setValue(0.5)
        params_form.addRow("Sitemap priority:", self._coll_priority)
        self._coll_changefreq = QComboBox()
        for _cf in ["always", "hourly", "daily", "weekly", "monthly", "yearly", "never"]:
            self._coll_changefreq.addItem(_cf, _cf)
        self._coll_changefreq.setCurrentText("weekly")
        params_form.addRow("Sitemap changefreq:", self._coll_changefreq)
        cg.addLayout(params_form)

        # Composition: include/exclude tags & actors (client-side preloaded)
        self._coll_include_tags = SearchableMultiSelect(label="Включить теги")
        self._coll_include_tags.set_compact(item_width=160, max_height=110)
        self._coll_exclude_tags = SearchableMultiSelect(label="Исключить теги")
        self._coll_exclude_tags.set_compact(item_width=160, max_height=90)
        self._coll_include_actors = SearchableMultiSelect(label="Включить актёров")
        self._coll_include_actors.set_compact(item_width=190, max_height=110)
        self._coll_exclude_actors = SearchableMultiSelect(label="Исключить актёров")
        self._coll_exclude_actors.set_compact(item_width=190, max_height=90)
        for w in (self._coll_include_tags, self._coll_exclude_tags,
                  self._coll_include_actors, self._coll_exclude_actors):
            cg.addWidget(w)

        # Pinned videos + cover video (server-side search)
        self._coll_pinned_videos = VideoSearchMultiSelect(self._api, label="Закреплённые видео")
        cg.addWidget(self._coll_pinned_videos)
        self._cover_video_picker = VideoSearchPicker(self._api, label="Видео-обложка")
        cg.addWidget(self._cover_video_picker)

        self._collection_group.setVisible(False)
        self._root.addWidget(self._collection_group)

    def load_entity(self, entity_type: str, entity_id: int) -> None:
        self._entity_type = entity_type
        self._entity_id = entity_id
        self._entity_slug = ""
        self._header_lbl.setText(f"<b>Загрузка {entity_type} #{entity_id}...</b>")
        self._rebuild_image_section()
        self._coll_loaded = False
        self._loader = _EntityLoader(self._api, entity_type, entity_id)
        self._loader.loaded_video.connect(self._populate_video)
        self._loader.loaded_actor.connect(self._populate_actor)
        self._loader.loaded_tag.connect(self._populate_tag)
        self._loader.loaded_collection.connect(self._populate_collection)
        self._loader.error.connect(lambda e: self._header_lbl.setText(f"Ошибка: {e}"))
        self._loader.start()

        # Show/hide groups based on entity type
        self._tax_group.setVisible(entity_type == "video")
        self._attr_group.setVisible(entity_type == "actor")
        is_tag = entity_type in ("tag", "category", "studio")
        self._tag_attrs_group.setVisible(is_tag)
        self._collection_group.setVisible(entity_type == "collection")
        show_aliases = entity_type == "actor" or is_tag
        for code in self._aliases_edits:
            self._aliases_edits[code].setVisible(show_aliases)
            self._alias_row_labels[code].setVisible(show_aliases)

        if entity_type == "video":
            self._load_taxonomy()
        elif entity_type == "actor":
            self._load_actor_attrs()
        elif entity_type == "collection":
            self._load_collection_options()

    @property
    def _effective_img_type(self) -> str:
        """Resolve which IMAGE_ROLES key to use for the current entity.
        For tags the kind combo may override the stored entity_type."""
        if self._entity_type not in ("tag", "category", "studio"):
            return self._entity_type
        kind = self._tag_kind_combo.currentData() or "content"
        if kind in ("category", "studio"):
            return kind
        return "tag"

    def _on_tag_kind_changed(self) -> None:
        """Rebuild image section and update storage folder when tag kind changes."""
        if self._entity_type not in ("tag", "category", "studio"):
            return
        kind = self._tag_kind_combo.currentData() or "content"
        self._entity_folder = {"category": "category", "studio": "studio"}.get(kind, "tags")
        self._rebuild_image_section()

    def _rebuild_image_section(self) -> None:
        self._img_thumbs.clear()
        while self._img_layout.count():
            item = self._img_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        roles = IMAGE_ROLES.get(self._effective_img_type, [])
        for role_key, role_label in roles:
            tw, th = _IMG_THUMB_SIZES.get(role_key, (80, 50))
            thumb = _ImageThumb(tw, th)
            self._img_thumbs[role_key] = thumb

            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 2, 0, 2)
            rl.addWidget(thumb)
            lbl = QLabel(role_label)
            lbl.setMinimumWidth(150)
            rl.addWidget(lbl)
            status = QLabel("—")
            status.setObjectName(f"img_status_{role_key}")
            rl.addWidget(status, stretch=1)
            btn = QPushButton("📁 Загрузить...")
            btn.clicked.connect(lambda _, r=role_key, s=status: self._on_upload_image(r, s))
            rl.addWidget(btn)
            self._img_layout.addWidget(row)

    def _load_lang(self, lang: str, title: str = "", slug: str = "", desc: str = "") -> None:
        """Populate one language tab.

        Slug always follows the title (auto-mode stays active) — user must manually
        edit the slug field to lock it.
        """
        # Slug: never mark as manual on load — always follows title
        self._slug_manual[lang] = False

        # Set title — fires textChanged → auto-fills slug if unlocked
        self._title_edits[lang].setText(title)

        # If server has a slug, override the auto-generated one (blockSignals so
        # it doesn't re-trigger _auto_slug and re-lock via textEdited)
        if slug:
            se = self._slug_edits[lang]
            se.blockSignals(True)
            se.setText(slug)
            se.blockSignals(False)

        self._desc_edits[lang].setPlainText(desc)

    def _load_storage_servers(self) -> None:
        class _SLoader(QThread):
            done = Signal(list)
            def __init__(self, api, parent=None):
                super().__init__(parent)
                self._api = api
            def run(self):
                try:
                    from uploader.api.models import StorageServer as _SS
                    v = self._api.get_storage_servers(server_type="video")
                    i = self._api.get_storage_servers(server_type="image")
                    self.done.emit(v + i)
                except Exception:
                    self.done.emit([])
        self._storage_loader = _SLoader(self._api, self)
        self._storage_loader.done.connect(
            lambda servers: self._storage_map.update({s.id: s for s in servers})
        )
        self._storage_loader.start()

    def _media_url(self, storage_id: int | None, path: str | None) -> str | None:
        """Build a full URL from a storage server id + relative path."""
        if not path:
            return None
        if path.startswith(("http://", "https://")):
            return path
        if storage_id and storage_id in self._storage_map:
            base = self._storage_map[storage_id].public_base_url.rstrip("/")
            return f"{base}/{path.lstrip('/')}"
        # Last-resort: prepend API domain (may work for Django dev with MEDIA_URL)
        return self._abs_url(path)

    def _asset_url(self, storage_id: int | None, storage_path: str, relative_path: str | None) -> str | None:
        """Build URL for a VideoAssetDetail using its relative_path."""
        if not relative_path:
            return None
        full_path = storage_path.rstrip("/") + "/" + relative_path.lstrip("/")
        return self._media_url(storage_id, full_path)

    def _abs_url(self, path: str | None) -> str | None:
        """Return a full URL — prepend API base host for relative paths."""
        if not path:
            return None
        if path.startswith(("http://", "https://")):
            return path
        # Strip /api/v1 suffix to get the server root
        base = self._api._base_url
        for suffix in ("/api/v1", "/api"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
                break
        return base.rstrip("/") + "/" + path.lstrip("/")

    def _populate_video(self, v: VideoDetail) -> None:
        log.debug("populate_video %s storage_path=%r assets=%r storage_map=%r",
                  v.id, v.storage_path,
                  [(a.kind, a.relative_path) for a in v.assets],
                  {k: getattr(s, "public_base_url", "") for k, s in self._storage_map.items()})
        self._entity_slug = v.storage_path or ""
        self._header_lbl.setText(f"<b>Видео #{v.id}</b>  [{v.status}]")
        for lang in self._title_edits:
            t = next((tr for tr in v.translations if tr.language == lang), None)
            self._load_lang(
                lang,
                title=t.title if t else "",
                slug=t.slug if t else "",
                desc=t.description if t else "",
            )
        self._tags_w.set_selected_ids([t.id for t in v.tags if not t.is_category])
        self._cats_w.set_selected_ids([t.id for t in v.tags if t.is_category])
        self._actors_w.set_selected_ids([a.id for a in v.actors])

        poster_url = next(
            (self._asset_url(v.image_storage_id, v.storage_path, a.relative_path)
             for a in v.assets if a.kind == "poster"),
            None,
        )
        # Prefer the lowest-resolution individual stream to avoid downloading all renditions.
        # Sort hls_stream assets by numeric prefix (480 < 720 < 1080), fall back to master playlist.
        def _stream_res(a) -> int:
            try:
                return int(a.filename.split(".")[0])
            except (ValueError, AttributeError):
                return 9999

        streams = sorted(
            [a for a in v.assets if a.kind == "hls_stream"],
            key=_stream_res,
        )
        if streams:
            hls_url = self._asset_url(v.video_storage_id, v.storage_path, streams[0].relative_path)
        else:
            hls_url = next(
                (self._asset_url(v.video_storage_id, v.storage_path, a.relative_path)
                 for a in v.assets if a.kind == "playlist"),
                None,
            )
        log.debug("video %s poster_url=%r hls_url=%r", v.id, poster_url, hls_url)
        self._preview.show_video(poster_url, hls_url)
        if poster_url:
            self._update_img_status("video_poster", poster_url)

    def _populate_actor(self, a: ActorItem) -> None:
        log.debug("populate_actor %s photo=%r cover=%r", a.id, a.photo, a.cover_image)
        self._entity_slug = a.slug or ""
        self._header_lbl.setText(f"<b>Актёр #{a.id}</b>  {a.name}")
        for lang in self._title_edits:
            t = next((tr for tr in a.translations if tr.language == lang), None)
            self._load_lang(
                lang,
                title=t.name if t else "",
                slug=t.slug if t else "",
                desc=t.bio if t else "",
            )
            ae = self._aliases_edits.get(lang)
            if ae:
                aliases = (t.aliases if t else None) or []
                ae.setText(", ".join(aliases))
        photo_url = self._media_url(a.image_storage_id, a.photo_path or a.photo)
        cover_url = self._media_url(a.image_storage_id, a.cover_path or a.cover_image)
        log.debug("actor %s photo_url=%r cover_url=%r", a.id, photo_url, cover_url)
        self._preview.show_actor(photo_url, cover_url)
        if photo_url:
            self._update_img_status("actor_photo", photo_url)
        if cover_url:
            self._update_img_status("actor_cover", cover_url)
        self._birth_date_edit.setText(a.birth_date or "")
        self._birth_place_edit.setText(a.birth_place or "")
        self._height_spin.setValue(a.height or 0)
        self._weight_spin.setValue(a.weight or 0)
        self._career_start_spin.setValue(a.career_start_year or 0)
        self._career_end_spin.setValue(a.career_end_year or 0)
        self._wikidata_edit.setText(a.wikidata_id or "")
        self._ext_links_edit.setPlainText("\n".join(a.external_links))
        self._is_indexable_cb.setChecked(a.is_indexable)
        self._measurements_edit.setText(a.measurements or "")
        self._piercings_edit.setText(a.piercings or "")
        self._has_tattoos_cb.setChecked(a.has_tattoos)
        if a.og_image_path:
            self._update_img_status("actor_og", a.og_image_path)
        for kind, _ in ATTR_FIELDS:
            picker = self._attr_pickers.get(kind)
            if picker:
                picker.set_value(getattr(a, f"{kind}_id", None))
        self._pending_common_tags = a.common_tags
        self._apply_common_tags()

    @staticmethod
    def _kind_for_tag(t: TagItem) -> str:
        if t.is_category:  return "category"
        if t.is_studio:    return "studio"
        if getattr(t, "is_country",    False): return "country"
        if getattr(t, "is_body_type",  False): return "body_type"
        if getattr(t, "is_bra_size",   False): return "bra_size"
        if getattr(t, "is_boobs_type", False): return "boobs_type"
        if getattr(t, "is_hair_color", False): return "hair_color"
        if getattr(t, "is_eye_color",  False): return "eye_color"
        if getattr(t, "is_ethnicity",  False): return "ethnicity"
        return "content"

    def _populate_tag(self, t: TagItem) -> None:
        label = "Тег" if not t.is_category else "Категория"
        self._entity_slug = t.slug or ""
        self._entity_folder = _tag_storage_folder(t)
        self._header_lbl.setText(f"<b>{label} #{t.id}</b>  {t.name}")
        # Set kind combo
        kind = self._kind_for_tag(t)
        for i in range(self._tag_kind_combo.count()):
            if self._tag_kind_combo.itemData(i) == kind:
                self._tag_kind_combo.setCurrentIndex(i)
                break
        for lang in self._title_edits:
            tr = next((x for x in t.translations if x.language == lang), None)
            self._load_lang(
                lang,
                title=tr.name if tr else "",
                slug=tr.slug if tr else "",
            )
            ae = self._aliases_edits.get(lang)
            if ae:
                aliases = (tr.aliases if tr else None) or []
                ae.setText(", ".join(aliases))
        img_url = self._media_url(t.image_storage_id, t.preview_image_path or t.preview_image)
        self._preview.show_tag_image(img_url, label)
        if img_url:
            if t.is_category:
                self._update_img_status("category_poster", img_url)
            elif getattr(t, "is_studio", False):
                self._update_img_status("studio_preview", img_url)
            else:
                self._update_img_status("tag_icon", img_url)
        if t.og_image_path:
            og_url = self._media_url(t.image_storage_id, t.og_image_path)
            if og_url:
                if t.is_category:
                    self._update_img_status("category_og", og_url)
                elif getattr(t, "is_studio", False):
                    self._update_img_status("studio_og", og_url)
                else:
                    self._update_img_status("tag_og", og_url)

    def _populate_collection(self, c: CollectionItem) -> None:
        self._entity_slug = str(c.id)
        self._entity_folder = "collection"
        self._header_lbl.setText(f"<b>Коллекция #{c.id}</b>  {c.name}")
        for lang in self._title_edits:
            tr = next((x for x in c.translations if x.language == lang), None)
            self._load_lang(
                lang,
                title=tr.title if tr else "",
                slug=tr.slug if tr else "",
                desc=tr.short_description if tr else "",
            )
        # Scalars
        for i in range(self._coll_sort_mode.count()):
            if self._coll_sort_mode.itemData(i) == c.sort_mode:
                self._coll_sort_mode.setCurrentIndex(i)
                break
        self._coll_is_active.setChecked(c.is_active)
        self._coll_is_indexable.setChecked(c.is_indexable)
        self._coll_sort_order.setValue(c.sort_order or 0)
        self._coll_published_at.setText(c.published_at or "")
        self._coll_canonical.setText(c.canonical_url or "")
        self._coll_meta_robots.setText(c.meta_robots or "")
        self._coll_priority.setValue(c.priority if c.priority is not None else 0.5)
        cf_idx = self._coll_changefreq.findData(c.changefreq)
        if cf_idx >= 0:
            self._coll_changefreq.setCurrentIndex(cf_idx)
        # Composition
        self._coll_include_tags.set_selected_ids(c.include_tags)
        self._coll_exclude_tags.set_selected_ids(c.exclude_tags)
        self._coll_include_actors.set_selected_ids(c.include_actors)
        self._coll_exclude_actors.set_selected_ids(c.exclude_actors)
        self._coll_pinned_videos.set_selected_ids(c.pinned_videos)
        self._cover_video_picker.set_value(c.cover_video_id)
        # Images
        cover_url = self._media_url(c.image_storage_id, c.cover_image_path or c.cover_image)
        self._preview.show_tag_image(cover_url, "Обложка")
        if cover_url:
            self._update_img_status("collection_cover", cover_url)
        og_url = self._media_url(c.image_storage_id, c.og_image_path or c.og_image)
        if og_url:
            self._update_img_status("collection_og", og_url)
        self._coll_loaded = True

    def _update_img_status(self, role_key: str, url_or_path: str) -> None:
        w = self._img_group.findChild(QLabel, f"img_status_{role_key}")
        if w:
            short = url_or_path.rsplit("/", 1)[-1] if "/" in url_or_path else url_or_path
            w.setText(f"✓ {short}")
            w.setToolTip(url_or_path)
        full = self._abs_url(url_or_path)
        if full:
            if role_key in self._img_thumbs:
                self._img_thumbs[role_key].load_url(full)
            self._preview.update_image(role_key, full)

    def _load_actor_attrs(self) -> None:
        loader = AttrLoader(self._api)
        loader.signals.done.connect(
            lambda kind, tags: self._attr_pickers[kind].load_items(tags)
            if kind in self._attr_pickers else None
        )
        # AttrLoader emits `done` once per kind — pin for its lifetime so PySide6 can't
        # GC its signals object mid-flight (0xC0000005).
        self._attr_loader = loader
        QThreadPool.globalInstance().start(loader)
        self._load_common_tags()

    def _load_common_tags(self) -> None:
        """Load content tags + categories for the actor's «Общие теги» multiselect.
        Runs independently from actor data; selection is applied via _apply_common_tags
        once both the option list and the actor's common_tags labels are available."""
        self._common_by_uuid = None  # not loaded yet
        self._common_by_slug = {}

        class _CommonLoader(QThread):
            done = Signal(list)  # list[TagItem] (content + categories)

            def __init__(self, api, parent=None):
                super().__init__(parent)
                self._api = api

            def run(self):
                try:
                    all_tags = self._api.get_tags(is_category=False)
                    content = [
                        t for t in all_tags
                        if not (t.is_country or t.is_body_type or t.is_bra_size
                                or t.is_boobs_type or t.is_hair_color or t.is_eye_color
                                or t.is_ethnicity or t.is_studio)
                    ]
                    cats = self._api.get_tags(is_category=True)
                    self.done.emit(content + cats)
                except Exception:
                    self.done.emit([])

        def _on_done(tags: list) -> None:
            self._common_tags_w.set_items([(t.id, t.name) for t in tags])
            self._common_by_uuid = {t.uuid: t.id for t in tags if t.uuid}
            self._common_by_slug = {t.slug: t.id for t in tags if t.slug}
            self._apply_common_tags()

        self._common_loader = _CommonLoader(self._api)
        self._common_loader.done.connect(_on_done)
        self._common_loader.start()

    def _apply_common_tags(self) -> None:
        """Preselect the actor's current common tags once options are loaded.
        Server returns labels ({uuid,name,slug}) without PK, so map via uuid (fallback slug)."""
        if self._common_by_uuid is None:
            return  # options not loaded yet — will be applied when the loader finishes
        ids: list[int] = []
        for lbl in self._pending_common_tags or []:
            tid = self._common_by_uuid.get(lbl.uuid) or self._common_by_slug.get(lbl.slug)
            if tid:
                ids.append(tid)
        self._common_tags_w.set_selected_ids(ids)

    def _load_taxonomy(self) -> None:
        class _TaxLoader(QThread):
            done = Signal(list, list, list)

            def __init__(self, api, parent=None):
                super().__init__(parent)
                self._api = api

            def run(self):
                try:
                    all_tags = self._api.get_tags(is_category=False)
                    tags = [
                        t for t in all_tags
                        if not (t.is_country or t.is_body_type or t.is_bra_size
                                or t.is_boobs_type or t.is_hair_color or t.is_eye_color
                                or t.is_ethnicity)
                    ]
                    cats = self._api.get_tags(is_category=True)
                    actors = self._api.get_actors()
                    self.done.emit(tags, cats, actors)
                except Exception:
                    self.done.emit([], [], [])

        self._tax_loader = _TaxLoader(self._api)
        self._tax_loader.done.connect(lambda t, c, a: (
            self._tags_w.set_items([(x.id, x.name) for x in t]),
            self._cats_w.set_items([(x.id, x.name) for x in c]),
            self._actors_w.set_items([(x.id, x.name) for x in a]),
        ))
        self._tax_loader.start()

    def _load_collection_options(self) -> None:
        """Preload tags + actors for the collection include/exclude multiselects.
        Videos are NOT preloaded — they use server-side search on demand."""
        class _CollOptLoader(QThread):
            done = Signal(list, list)

            def __init__(self, api, parent=None):
                super().__init__(parent)
                self._api = api

            def run(self):
                try:
                    tags = self._api.get_tags()
                    actors = self._api.get_actors()
                    self.done.emit(tags, actors)
                except Exception:
                    self.done.emit([], [])

        def _apply(tags, actors):
            tag_items = [(x.id, x.name) for x in tags]
            actor_items = [(x.id, x.name) for x in actors]
            self._coll_include_tags.set_items(tag_items)
            self._coll_exclude_tags.set_items(tag_items)
            self._coll_include_actors.set_items(actor_items)
            self._coll_exclude_actors.set_items(actor_items)

        self._coll_opt_loader = _CollOptLoader(self._api)
        self._coll_opt_loader.done.connect(_apply)
        self._coll_opt_loader.start()

    # ------------------------------------------------------------------ image upload

    def _on_upload_image(self, role: str, status_lbl: QLabel) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Выбрать изображение", "", "Images (*.jpg *.jpeg *.png *.webp)"
        )
        if not path:
            return

        # For fixed-size raster roles let the user frame the crop interactively,
        # with the rectangle locked to the role's aspect ratio. OG images are fit
        # without cropping, so they skip this step.
        crop_box = None
        spec = CROP_SPECS.get(role)
        if spec is not None and not role.endswith("_og"):
            from uploader.ui.widgets.crop_dialog import CropDialog
            aspect = spec[0] / spec[1]
            if role == "video_poster":
                # Poster orientation follows the picked image: a portrait source
                # → 9:16 (shorts), otherwise 16:9. prepare_image auto-detects the
                # same way, so the locked crop and the final output stay consistent.
                from PySide6.QtGui import QImageReader
                sz = QImageReader(path).size()
                if sz.isValid() and sz.height() > sz.width():
                    aspect = 9 / 16
            dlg = CropDialog(path, aspect=aspect,
                             title=f"Обрезка · {role}", parent=self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            crop_box = dlg.crop_box()

        status_lbl.setText("Загрузка...")
        worker = _ImageUploadWorker(
            source=Path(path),
            role=role,
            entity_type=self._entity_type,
            entity_id=self._entity_id,
            entity_slug=self._entity_slug,
            entity_folder=self._entity_folder,
            crop_box=crop_box,
            api=self._api,
            config=self._config,
        )
        worker.finished.connect(lambda r, p: self._on_image_done(r, p, status_lbl))
        worker.error.connect(lambda r, e: self._on_image_error(r, e, status_lbl))
        self._img_workers.append(worker)
        worker.start()

    def _on_image_done(self, role: str, remote_path: str, status_lbl: QLabel) -> None:
        short = remote_path.rsplit("/", 1)[-1]
        status_lbl.setText(f"✓ {short}")
        status_lbl.setToolTip(remote_path)
        full = self._abs_url(remote_path)
        if full:
            if role in self._img_thumbs:
                self._img_thumbs[role].load_url(full)
            self._preview.update_image(role, full)

    def _on_image_error(self, role: str, msg: str, status_lbl: QLabel) -> None:
        status_lbl.setText("Ошибка!")
        QMessageBox.critical(self, "Ошибка загрузки", f"[{role}] {msg}")

    # ------------------------------------------------------------------ save

    def _on_save(self) -> None:
        if not self._entity_id:
            return
        try:
            if self._entity_type == "video":
                self._save_video()
            elif self._entity_type == "actor":
                self._save_actor()
            elif self._entity_type in ("tag", "category", "studio"):
                self._save_tag()
            elif self._entity_type == "collection":
                self._save_collection()
            QMessageBox.information(self, "Сохранено", "Изменения сохранены.")
        except Exception as e:
            QMessageBox.critical(self, "Ошибка", str(e))

    def _build_translations(self, name_field: str = "title",
                            desc_field: str | None = None) -> list[dict]:
        result = []
        for code, _ in _LANGUAGES:
            name_val  = self._title_edits[code].text().strip()
            slug_val  = self._slug_edits[code].text().strip() or slugify(name_val)
            desc_val  = self._desc_edits[code].toPlainText().strip()
            if not name_val and not desc_val:
                continue
            entry: dict = {"language": code, name_field: name_val, "slug": slug_val}
            field = desc_field or ("description" if name_field == "title" else "bio")
            if desc_val:
                entry[field] = desc_val
            result.append(entry)
        return result

    def _save_video(self) -> None:
        payload: dict = {}
        trans = self._build_translations("title")
        if trans:
            payload["translations"] = trans
        tag_ids = self._tags_w.get_selected_ids()
        cat_ids = self._cats_w.get_selected_ids()
        actor_ids = self._actors_w.get_selected_ids()
        if tag_ids or cat_ids:
            payload["tags"] = tag_ids
            payload["categories"] = cat_ids
        if actor_ids:
            payload["actors"] = actor_ids
        if payload:
            self._api.patch_video(self._entity_id, payload)

    def _save_actor(self) -> None:
        trans = self._build_translations("name")
        for t in trans:
            code = t["language"]
            ae = self._aliases_edits.get(code)
            t["aliases"] = [a.strip() for a in ae.text().split(",") if a.strip()] if ae else []
        payload: dict = {}
        if trans:
            payload["translations"] = trans
        birth_date = self._birth_date_edit.text().strip()
        payload["birth_date"] = birth_date or None  # None clears on server
        birth_place = self._birth_place_edit.text().strip()
        if birth_place:
            payload["birth_place"] = birth_place
        payload["height"] = self._height_spin.value() or None
        payload["weight"] = self._weight_spin.value() or None
        start_year = self._career_start_spin.value()
        if start_year:
            payload["career_start_year"] = start_year
        end_year = self._career_end_spin.value()
        if end_year:
            payload["career_end_year"] = end_year
        wikidata = self._wikidata_edit.text().strip()
        if wikidata:
            payload["wikidata_id"] = wikidata
        ext_links = [u.strip() for u in self._ext_links_edit.toPlainText().splitlines() if u.strip()]
        payload["external_links"] = ext_links
        payload["is_indexable"] = self._is_indexable_cb.isChecked()
        payload["measurements"] = self._measurements_edit.text().strip()
        payload["piercings"] = self._piercings_edit.text().strip()
        payload["has_tattoos"] = self._has_tattoos_cb.isChecked()
        for kind, _ in ATTR_FIELDS:
            picker = self._attr_pickers.get(kind)
            if picker:
                val = picker.value()
                payload[f"{kind}_id"] = val  # None clears the attribute on server
        # Common tags use set-semantics on PATCH (empty list clears). Only send once the
        # option list has loaded — otherwise an empty widget would wipe the set on save.
        if self._common_by_uuid is not None:
            payload["common_tag_ids"] = self._common_tags_w.get_selected_ids()
        if payload:
            self._api.patch_actor(self._entity_id, payload)

    def _save_tag(self) -> None:
        trans = self._build_translations("name")
        for t in trans:
            code = t["language"]
            ae = self._aliases_edits.get(code)
            t["aliases"] = [a.strip() for a in ae.text().split(",") if a.strip()] if ae else []
        # Kind flags from the combo
        _IS_KEYS = ["is_category", "is_studio", "is_country", "is_body_type",
                    "is_bra_size", "is_boobs_type", "is_hair_color", "is_eye_color",
                    "is_ethnicity"]
        kind = self._tag_kind_combo.currentData() or "content"
        kind_flags: dict = dict.fromkeys(_IS_KEYS, False)
        if kind != "content" and f"is_{kind}" in _IS_KEYS:
            kind_flags[f"is_{kind}"] = True
        payload: dict = {**kind_flags}
        if trans:
            payload["translations"] = trans
        self._api.patch_tag(self._entity_id, payload)

    def _save_collection(self) -> None:
        payload: dict = {}
        trans = self._build_translations("title", desc_field="short_description")
        if trans:
            payload["translations"] = trans
        # Scalars
        payload["sort_mode"]    = self._coll_sort_mode.currentData() or "newest"
        payload["is_active"]    = self._coll_is_active.isChecked()
        payload["is_indexable"] = self._coll_is_indexable.isChecked()
        payload["sort_order"]   = self._coll_sort_order.value()
        payload["published_at"] = self._coll_published_at.text().strip() or None
        payload["canonical_url"] = self._coll_canonical.text().strip()
        payload["meta_robots"]  = self._coll_meta_robots.text().strip()
        payload["priority"]     = round(self._coll_priority.value(), 2)
        payload["changefreq"]   = self._coll_changefreq.currentData() or "weekly"
        # Composition — only when options finished loading, otherwise the empty
        # widgets would wipe the server-side sets (PATCH replaces M2M wholesale).
        if self._coll_loaded:
            payload["include_tags"]   = self._coll_include_tags.get_selected_ids()
            payload["exclude_tags"]   = self._coll_exclude_tags.get_selected_ids()
            payload["include_actors"] = self._coll_include_actors.get_selected_ids()
            payload["exclude_actors"] = self._coll_exclude_actors.get_selected_ids()
            payload["pinned_videos"]  = self._coll_pinned_videos.get_selected_ids()
            payload["cover_video_id"] = self._cover_video_picker.value()
        self._api.patch_collection(self._entity_id, payload)
