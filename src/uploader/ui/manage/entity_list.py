from __future__ import annotations

import logging

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from uploader.api.client import ApiClient
from uploader.config import AppConfig

log = logging.getLogger(__name__)

ENTITY_TYPES = [
    ("video",      "Видео"),
    ("actor",      "Актёры"),
    ("content",    "Теги"),
    ("category",   "Категории"),
    ("studio",     "Студии"),
    ("country",    "Страны"),
    ("body_type",  "Телосложение"),
    ("bra_size",   "Размер груди"),
    ("boobs_type", "Тип груди"),
    ("hair_color", "Цвет волос"),
    ("eye_color",  "Цвет глаз"),
    ("ethnicity",  "Этническая принадлежность"),
    ("collection", "Коллекции"),
]

# Kinds that map to the tag API (get_tags(kind=...))
_TAG_KINDS: frozenset[str] = frozenset(
    {"content", "country", "body_type", "bra_size", "boobs_type", "hair_color",
     "eye_color", "ethnicity"}
)

PAGE_SIZE = 50


class _ListLoader(QThread):
    loaded = Signal(list, int)  # rows, total_count
    error = Signal(str)

    def __init__(self, api: ApiClient, entity_type: str, q: str, offset: int, parent=None) -> None:
        super().__init__(parent)
        self._api = api
        self._entity_type = entity_type
        self._q = q
        self._offset = offset

    def run(self) -> None:
        try:
            rows: list[dict] = []
            total = 0
            if self._entity_type == "video":
                resp = self._api.get_videos(q=self._q, offset=self._offset, limit=PAGE_SIZE)
                total = resp.count
                for v in resp.results:
                    rows.append({
                        "id": v.id,
                        "title": v.title,
                        "status": v.status,
                        "duration": _fmt_duration(v.duration),
                        "published": "✓" if v.is_publish else "",
                    })
            elif self._entity_type == "actor":
                items = self._api.get_actors(q=self._q, offset=self._offset, limit=PAGE_SIZE)
                total = len(items)
                for a in items:
                    # Name first, always populated (top-level a.name is often empty).
                    rows.append({
                        "id": a.id,
                        "name": _actor_display_name(a),
                        "gender": a.gender,
                        "videos": str(a.videos_count),
                        "photo": "✓" if a.photo else "",
                    })
            elif self._entity_type == "category":
                items = self._api.get_tags(q=self._q, is_category=True, limit=PAGE_SIZE)
                total = len(items)
                for t in items:
                    rows.append({
                        "id": t.id,
                        "name": t.name,
                        "slug": t.slug,
                        "videos": str(t.videos_count),
                        "preview": "✓" if t.preview_image else "",
                    })
            elif self._entity_type == "studio":
                items = self._api.get_studios(q=self._q, limit=PAGE_SIZE)
                total = len(items)
                for t in items:
                    rows.append({
                        "id": t.id,
                        "name": t.name,
                        "slug": t.slug,
                        "videos": str(t.videos_count),
                        "preview": "✓" if t.preview_image else "",
                    })
            elif self._entity_type in _TAG_KINDS:
                items = self._api.get_tags(kind=self._entity_type, q=self._q, limit=PAGE_SIZE)
                total = len(items)
                for t in items:
                    rows.append({
                        "id": t.id,
                        "name": t.name,
                        "slug": t.slug,
                        "videos": str(t.videos_count),
                        "preview": "✓" if t.preview_image else "",
                    })
            elif self._entity_type == "collection":
                resp = self._api.get_collections(q=self._q, offset=self._offset, limit=PAGE_SIZE)
                total = resp.count
                for c in resp.results:
                    rows.append({
                        "id": c.id,
                        "name": c.name or c.slug,
                        "slug": c.slug,
                        "active": "✓" if c.is_active else "",
                        "videos": str(c.videos_count),
                    })
            self.loaded.emit(rows, total)
        except Exception as e:
            self.error.emit(str(e))


def _actor_display_name(a) -> str:
    """Resolve a non-empty actor name: top-level → ru/en translation → any translation
    → first alias → #id. The list's top-level ``name`` is often empty because the real
    name lives in the translations."""
    if a.name:
        return a.name
    for lang in ("ru", "en"):
        tr = next((t for t in a.translations if t.language == lang and t.name), None)
        if tr:
            return tr.name
    tr = next((t for t in a.translations if t.name), None)
    if tr:
        return tr.name
    if a.aliases:
        return a.aliases[0]
    return f"#{a.id}"


def _fmt_duration(secs: int) -> str:
    if not secs:
        return ""
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class EntityListWidget(QWidget):
    entity_edit_requested = Signal(str, int)  # entity_type, entity_id
    create_video_requested = Signal()

    def __init__(self, config: AppConfig, api: ApiClient, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self._api = api
        self._current_type = "video"
        self._offset = 0
        self._total = 0
        self._loader: _ListLoader | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        # Top controls
        top = QHBoxLayout()
        self._type_combo = QComboBox()
        for key, label in ENTITY_TYPES:
            self._type_combo.addItem(label, key)
        self._type_combo.currentIndexChanged.connect(self._on_type_changed)
        top.addWidget(QLabel("Тип:"))
        top.addWidget(self._type_combo)

        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Поиск...")
        self._search_edit.returnPressed.connect(self._load)
        top.addWidget(self._search_edit, stretch=1)

        search_btn = QPushButton("🔍 Найти")
        search_btn.clicked.connect(self._load)
        top.addWidget(search_btn)

        self._add_btn = QPushButton("＋ Добавить")
        self._add_btn.clicked.connect(self._on_add_entity)
        top.addWidget(self._add_btn)

        root.addLayout(top)

        # Table
        self._table = QTableWidget()
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._table.cellDoubleClicked.connect(self._on_row_double_clicked)
        root.addWidget(self._table, stretch=1)

        # Pagination
        pag = QHBoxLayout()
        self._prev_btn = QPushButton("◀ Пред.")
        self._prev_btn.clicked.connect(self._prev_page)
        self._prev_btn.setEnabled(False)
        pag.addWidget(self._prev_btn)

        self._page_lbl = QLabel("")
        self._page_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pag.addWidget(self._page_lbl, stretch=1)

        self._next_btn = QPushButton("След. ▶")
        self._next_btn.clicked.connect(self._next_page)
        self._next_btn.setEnabled(False)
        pag.addWidget(self._next_btn)
        root.addLayout(pag)

        self._load()

    def _editor_entity_type(self) -> str:
        """Map list entity type → entity editor type (all tag sub-kinds → 'tag')."""
        t = self._current_type
        if t in ("video", "actor", "category", "studio", "collection"):
            return t
        return "tag"

    def _on_type_changed(self) -> None:
        self._offset = 0
        labels = {
            "video":      "＋ Добавить видео",
            "actor":      "＋ Добавить актёра",
            "content":    "＋ Добавить тег",
            "category":   "＋ Добавить категорию",
            "studio":     "＋ Добавить студию",
            "country":    "＋ Добавить страну",
            "body_type":  "＋ Добавить телосложение",
            "bra_size":   "＋ Добавить размер груди",
            "boobs_type": "＋ Добавить тип груди",
            "hair_color": "＋ Добавить цвет волос",
            "eye_color":  "＋ Добавить цвет глаз",
            "ethnicity":  "＋ Добавить этничность",
            "collection": "＋ Добавить коллекцию",
        }
        self._add_btn.setText(labels.get(self._type_combo.currentData(), "＋ Добавить"))
        self._load()

    def _on_add_entity(self) -> None:
        kind = self._type_combo.currentData()
        if kind in _TAG_KINDS or kind in ("category", "studio"):
            from uploader.ui.dialogs.add_tag_dialog import AddTagDialog
            dlg = AddTagDialog(self._api, kind=kind, config=self._config, parent=self)
            if dlg.exec():
                self._offset = 0
                self._load()
        elif kind == "actor":
            from uploader.ui.dialogs.add_actor_dialog import AddActorDialog
            dlg = AddActorDialog(self._api, config=self._config, parent=self)
            if dlg.exec():
                self._offset = 0
                self._load()
        elif kind == "collection":
            from uploader.ui.dialogs.add_collection_dialog import AddCollectionDialog
            dlg = AddCollectionDialog(self._api, config=self._config, parent=self)
            if dlg.exec():
                self._offset = 0
                self._load()
        elif kind == "video":
            self.create_video_requested.emit()

    def _load(self) -> None:
        if self._loader and self._loader.isRunning():
            return
        self._current_type = self._type_combo.currentData()
        q = self._search_edit.text().strip()
        self._loader = _ListLoader(self._api, self._current_type, q, self._offset)
        self._loader.loaded.connect(self._on_loaded)
        self._loader.error.connect(lambda e: log.warning("List error: %s", e))
        self._loader.start()

    def _on_loaded(self, rows: list[dict], total: int) -> None:
        self._total = total
        if not rows:
            self._table.setRowCount(0)
            self._table.setColumnCount(0)
            self._update_pagination()
            return

        # Dicts cross the worker signal as a QVariantMap (QMap), which sorts keys
        # alphabetically — so we can't rely on insertion order. Impose an explicit
        # column order with the name/title first.
        _order = ["title", "name", "slug", "gender", "status", "duration",
                  "published", "videos", "photo", "preview"]
        cols = sorted(
            (k for k in rows[0].keys() if k != "id"),
            key=lambda k: _order.index(k) if k in _order else len(_order),
        )
        self._table.setColumnCount(len(cols) + 1)  # +1 for Edit button
        headers = [{"id": "ID", "title": "Название", "name": "Имя", "status": "Статус",
                    "duration": "Длит.", "published": "Опубл.", "gender": "Пол",
                    "videos": "Видео", "photo": "Фото", "slug": "Slug",
                    "preview": "Превью", "active": "Активна"}.get(k, k) for k in cols]
        headers.append("")
        self._table.setHorizontalHeaderLabels(headers)
        self._table.setRowCount(len(rows))

        for r, row in enumerate(rows):
            for c, key in enumerate(cols):
                val = str(row.get(key, ""))
                item = QTableWidgetItem(val)
                item.setData(Qt.ItemDataRole.UserRole, row["id"])
                self._table.setItem(r, c, item)
            edit_btn = QPushButton("✏")
            edit_btn.setFixedWidth(30)
            row_id = row["id"]
            edit_btn.clicked.connect(lambda _, eid=row_id: self.entity_edit_requested.emit(self._editor_entity_type(), eid))
            self._table.setCellWidget(r, len(cols), edit_btn)

        self._table.horizontalHeader().setSectionResizeMode(len(cols), QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(len(cols), 36)
        self._update_pagination()

    def _on_row_double_clicked(self, row: int, col: int) -> None:
        item = self._table.item(row, 0)
        if item:
            self.entity_edit_requested.emit(self._editor_entity_type(), item.data(Qt.ItemDataRole.UserRole))

    def _update_pagination(self) -> None:
        page = self._offset // PAGE_SIZE + 1
        pages = max(1, (self._total + PAGE_SIZE - 1) // PAGE_SIZE)
        self._page_lbl.setText(f"Стр. {page} из {pages}  (всего: {self._total})")
        self._prev_btn.setEnabled(self._offset > 0)
        self._next_btn.setEnabled(self._offset + PAGE_SIZE < self._total)

    def _prev_page(self) -> None:
        self._offset = max(0, self._offset - PAGE_SIZE)
        self._load()

    def _next_page(self) -> None:
        self._offset += PAGE_SIZE
        self._load()
