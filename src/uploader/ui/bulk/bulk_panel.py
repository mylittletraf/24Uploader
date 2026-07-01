from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from uploader.api.client import ApiClient
from uploader.bulk.queue import BulkQueue, BulkVideo
from uploader.bulk.scanner import scan_folders
from uploader.config import AppConfig
from uploader.ui.bulk.enrichment_panel import EnrichmentPanel
from uploader.ui.bulk.queue_widget import QueueWidget
from uploader.ui.bulk.actor_conflict_dialog import ActorConflictDialog
from uploader.ui.widgets.multiselect_widget import SearchableMultiSelect
from uploader.workers.bulk_worker import BulkWorker

log = logging.getLogger(__name__)


class _PublishAllWorker(QThread):
    """
    Upload+publishes all encoded videos (and re-publishes any already-uploaded ready ones).
    Runs each BulkUploadWorker sequentially in the same thread via exec loop.
    """

    progress        = Signal(int, int, str)  # done, total, current_title
    video_published = Signal(int)            # local queue video_id on success
    finished_all    = Signal(int, int)       # ok_count, fail_count

    def __init__(self, videos: list, queue, config: AppConfig, api: ApiClient, parent=None) -> None:
        super().__init__(parent)
        self._videos = videos
        self._queue  = queue
        self._config = config
        self._api    = api

    def run(self) -> None:
        import logging as _logging
        try:
            self._run()
        except Exception:
            _logging.getLogger(__name__).exception("_PublishAllWorker: unhandled exception")
            self.finished_all.emit(0, len(self._videos))

    def _run(self) -> None:
        from uploader.api.models import CompleteUploadRequest
        from uploader.workers.upload_worker import BulkUploadWorker
        from uploader.bulk.queue import VIDEO_STATUS_READY

        ok = fail = 0
        total = len(self._videos)

        for i, video in enumerate(self._videos):
            title = Path(video.file_path).name
            self.progress.emit(i, total, title)

            if video.status == VIDEO_STATUS_READY and video.api_video_id:
                # Already uploaded — just publish
                try:
                    self._api.complete_upload(
                        video.api_video_id,
                        CompleteUploadRequest(is_publish=True),
                    )
                    ok += 1
                    self.video_published.emit(video.id)
                except Exception as exc:
                    log.warning("publish failed for %s: %s", video.api_video_id, exc)
                    fail += 1
            else:
                # Need to upload first, then publish
                worker = BulkUploadWorker(
                    video_id=video.id,
                    queue=self._queue,
                    config=self._config,
                    api=self._api,
                    publish=True,
                )
                worker.start()
                worker.wait()   # sequential — safe in QThread.run()
                # Use .succeeded attribute — Qt signals are not delivered while blocked
                if worker.succeeded:
                    ok += 1
                    self.video_published.emit(video.id)
                else:
                    fail += 1

        self.progress.emit(total, total, "")
        self.finished_all.emit(ok, fail)


from uploader.constants import BULK_NO_ACTOR_FOLDER, BULK_NO_ACTOR_NAME


class _ActorModeDialog(QDialog):
    """Ask whether to derive actor name from folder or import without actor."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Добавление видео")
        self.use_folder_name = True

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Как связать видео с актёром?"))

        self._rb_folder = QRadioButton("Использовать имя папки как имя актёра")
        self._rb_folder.setChecked(True)
        self._rb_none = QRadioButton(f"Добавить видео без актёра")

        group = QButtonGroup(self)
        group.addButton(self._rb_folder)
        group.addButton(self._rb_none)

        layout.addWidget(self._rb_folder)
        layout.addWidget(self._rb_none)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def _on_accept(self) -> None:
        self.use_folder_name = self._rb_folder.isChecked()
        self.accept()


class _BulkTaxonomyDialog(QDialog):
    """Assign tags / categories / studios to every video in a folder.

    Reuses the SearchableMultiSelect widget (same UI as the editor panel). Sections
    left empty are not touched; a non-empty section is either merged into or replaces
    each video's current selection depending on the chosen mode.
    """

    def __init__(self, pools: dict, video_count: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Назначить теги / студии / категории")
        self.setMinimumSize(560, 560)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            f"Применить к {video_count} видео в папке.\n"
            "Пустой раздел не изменяется."
        ))

        # Apply mode
        mode_row = QHBoxLayout()
        self._rb_add = QRadioButton("Добавить к существующим")
        self._rb_add.setChecked(True)
        self._rb_replace = QRadioButton("Заменить существующие")
        grp = QButtonGroup(self)
        grp.addButton(self._rb_add)
        grp.addButton(self._rb_replace)
        mode_row.addWidget(self._rb_add)
        mode_row.addWidget(self._rb_replace)
        mode_row.addStretch()
        layout.addLayout(mode_row)

        self._tags = SearchableMultiSelect(label="Теги")
        self._tags.set_items(pools.get("tags", []))
        self._cats = SearchableMultiSelect(label="Категории")
        self._cats.set_items(pools.get("categories", []))
        self._studios = SearchableMultiSelect(label="Студии")
        self._studios.set_items(pools.get("studios", []))
        for w in (self._tags, self._cats, self._studios):
            w.set_compact(item_width=160, max_height=150)
            layout.addWidget(w)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def get_values(self) -> dict:
        return {
            "tags": self._tags.selected_ids(),
            "categories": self._cats.selected_ids(),
            "studios": self._studios.selected_ids(),
            "mode": "add" if self._rb_add.isChecked() else "replace",
        }


def _find_existing_actor(api: ApiClient, name: str):
    """Return a server ActorItem whose name or any alias (in any language) equals *name*.

    Matches against the top-level name/aliases and every translation's name/aliases,
    case-insensitively. Returns None if nothing matches or the lookup fails.
    """
    nl = (name or "").strip().lower()
    if not nl:
        return None
    try:
        candidates = api.get_actors(q=name, limit=20)
    except Exception:
        return None
    for a in candidates:
        pool = {(a.name or "").lower()}
        pool |= {al.lower() for al in (a.aliases or [])}
        for tr in (a.translations or []):
            if tr.name:
                pool.add(tr.name.lower())
            pool |= {al.lower() for al in (tr.aliases or [])}
        pool.discard("")
        if nl in pool:
            return a
    return None


class _ActorMatchLoader(QThread):
    """Background lookup of existing server actors for each review row."""

    matched = Signal(int, object)  # row index, ActorItem | None

    def __init__(self, api: ApiClient, names: list[tuple[int, str]], parent=None) -> None:
        super().__init__(parent)
        self._api = api
        self._names = names

    def run(self) -> None:
        for row, name in self._names:
            self.matched.emit(row, _find_existing_actor(self._api, name))


class _ActorNameReviewDialog(QDialog):
    """
    Review and edit actor names before import.

    Shows a table with one row per folder that contains videos:
    - Include checkbox (uncheck to skip that folder)
    - Folder name (read-only, tooltip with full path)
    - Actor name (editable — double-click to edit)
    - Video count (read-only)
    """

    def __init__(self, scans: list, api: ApiClient, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Проверка имён актёров перед импортом")
        self.setMinimumWidth(820)
        self.setMinimumHeight(420)
        self._scans = scans
        self._api = api
        self._checkboxes: list[QCheckBox] = []
        self._matched_ids: dict[int, int] = {}      # row → existing server actor id
        self._match_checks: dict[int, QCheckBox] = {}  # row → "use existing" checkbox

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            "Проверьте и при необходимости отредактируйте имена актёров.\n"
            "Двойной клик по имени — редактировать. Снимите галку — пропустить папку.\n"
            "Если найдено совпадение на сервере — отметьте «использовать»: новая актриса "
            "не создаётся, существующая добавляется в «Доп. актёры»."
        ))

        self._table = QTableWidget(len(scans), 5)
        self._table.setHorizontalHeaderLabels(
            ["✓", "Папка", "Имя актёра", "Совпадение на сервере", "Видео"]
        )
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QTableWidget.EditTrigger.DoubleClicked | QTableWidget.EditTrigger.SelectedClicked)

        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(0, 32)
        self._table.setColumnWidth(4, 56)

        for row, scan in enumerate(scans):
            # Column 0 — include checkbox
            chk = QCheckBox()
            chk.setChecked(True)
            chk_container = QWidget()
            chk_layout = QHBoxLayout(chk_container)
            chk_layout.addWidget(chk)
            chk_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chk_layout.setContentsMargins(0, 0, 0, 0)
            self._table.setCellWidget(row, 0, chk_container)
            self._checkboxes.append(chk)

            # Column 1 — folder name (read-only)
            folder_item = QTableWidgetItem(scan.folder_path.name)
            folder_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            folder_item.setToolTip(str(scan.folder_path))
            self._table.setItem(row, 1, folder_item)

            # Column 2 — actor name (editable)
            name_item = QTableWidgetItem(scan.actor_name)
            self._table.setItem(row, 2, name_item)

            # Column 3 — server match (filled async)
            match_item = QTableWidgetItem("поиск…")
            match_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            match_item.setForeground(Qt.GlobalColor.gray)
            self._table.setItem(row, 3, match_item)

            # Column 4 — video count (read-only)
            count_item = QTableWidgetItem(str(len(scan.video_files)))
            count_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            count_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(row, 4, count_item)

        layout.addWidget(self._table)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

        # Kick off background matching against the server
        self._matcher = _ActorMatchLoader(
            api, [(r, s.actor_name) for r, s in enumerate(scans)], self
        )
        self._matcher.matched.connect(self._on_match)
        self._matcher.start()

    def _on_match(self, row: int, actor) -> None:
        if actor is None:
            item = QTableWidgetItem("—")
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            item.setForeground(Qt.GlobalColor.gray)
            self._table.setItem(row, 3, item)
            return
        self._matched_ids[row] = actor.id
        cb = QCheckBox(f"Использовать: {actor.name} (id {actor.id})")
        cb.setChecked(True)
        cb.setToolTip(
            "Существующая актриса будет добавлена в «Доп. актёры», новая не создаётся."
        )
        self._match_checks[row] = cb
        container = QWidget()
        cl = QHBoxLayout(container)
        cl.setContentsMargins(4, 0, 4, 0)
        cl.addWidget(cb)
        self._table.setItem(row, 3, QTableWidgetItem())  # clear placeholder text
        self._table.setCellWidget(row, 3, container)

    def get_results(self) -> list[tuple]:
        """Return (scan, actor_name, existing_actor_id | None) for every checked row.

        When existing_actor_id is set, the caller should NOT create a new actor — it
        should attach that server actor as an additional actor on the videos instead.
        """
        out = []
        for row, (scan, chk) in enumerate(zip(self._scans, self._checkboxes)):
            if not chk.isChecked():
                continue
            name_item = self._table.item(row, 2)
            name = (name_item.text().strip() if name_item else "").strip() or scan.actor_name
            use_check = self._match_checks.get(row)
            existing_id = self._matched_ids.get(row) if (use_check and use_check.isChecked()) else None
            out.append((scan, name, existing_id))
        return out


class BulkPanel(QWidget):
    """Main panel for bulk folder-based video upload."""

    def __init__(self, config: AppConfig, api: ApiClient, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self._api = api
        self._db_path = Path.home() / "24Uploader" / "bulk_queue.db"
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._queue = BulkQueue(self._db_path)
        self._worker: BulkWorker | None = None
        self._selected_video_id: int | None = None

        self._upload_workers: set = set()
        self._pending_uploads: list[tuple[int, bool]] = []  # (vid_id, publish) queued, run sequentially
        self._build_ui()
        self._refresh_queue()

    # ------------------------------------------------------------------ UI

    # ── Dark palette (matches queue_widget.py) ──────────────────────────────
    _D_BG      = "#1e2228"
    _D_PANEL   = "#161b22"
    _D_TEXT    = "#e2e8f0"
    _D_MUTED   = "#8b949e"
    _D_BORDER  = "#30363d"
    _D_BTN     = "#30363d"
    _D_BTN_H   = "#444c56"
    _D_ACCENT  = "#238636"   # green progress

    _TOOLBAR_CSS = (
        "QWidget { background-color: #161b22; }"
        "QLabel  { color: #e2e8f0; background-color: transparent; }"
        "QPushButton { color: #e2e8f0; background-color: #30363d;"
        "  border: 1px solid #484f58; border-radius: 4px; padding: 2px 10px; }"
        "QPushButton:hover { background-color: #444c56; }"
        "QPushButton:disabled { color: #6e7681; background-color: #21262d; }"
    )
    _ACTBAR_CSS = (
        "QWidget { background-color: #0d1117; border-bottom: 1px solid #30363d; }"
        "QLabel  { color: #e2e8f0; background-color: transparent; }"
        "QProgressBar { background-color: #30363d; border: none; border-radius: 3px; }"
        "QProgressBar::chunk { background-color: #238636; border-radius: 3px; }"
    )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Top toolbar
        toolbar = QWidget()
        toolbar.setMaximumHeight(42)
        toolbar.setAutoFillBackground(True)
        toolbar.setStyleSheet(self._TOOLBAR_CSS)
        tl = QHBoxLayout(toolbar)
        tl.setContentsMargins(8, 6, 8, 6)
        tl.setSpacing(6)

        add_videos_btn = QPushButton("＋ Добавить видео")
        add_videos_btn.clicked.connect(self._on_add_videos)
        tl.addWidget(add_videos_btn)

        add_btn = QPushButton("＋ Добавить папки")
        add_btn.clicked.connect(self._on_add_folders)
        tl.addWidget(add_btn)

        refresh_actors_btn = QPushButton("↻ Обновить актёров")
        refresh_actors_btn.setToolTip("Перечитать список актёров с сервера")
        refresh_actors_btn.clicked.connect(self._on_refresh_actors)
        tl.addWidget(refresh_actors_btn)

        tl.addStretch()

        self._stats_label = QLabel("")
        tl.addWidget(self._stats_label)

        tl.addStretch()

        self._publish_all_btn = QPushButton("✔ Опубликовать все готовые")
        self._publish_all_btn.clicked.connect(self._on_publish_all)
        self._publish_all_btn.setToolTip("Опубликовать все видео со статусом «Готово»")
        tl.addWidget(self._publish_all_btn)

        self._start_btn = QPushButton("▶ Запустить")
        self._start_btn.clicked.connect(lambda: self._on_start(auto_publish=False))
        tl.addWidget(self._start_btn)

        self._start_pub_btn = QPushButton("▶✔ Запустить и опубликовать")
        self._start_pub_btn.clicked.connect(lambda: self._on_start(auto_publish=True))
        self._start_pub_btn.setToolTip("Обработать очередь и публиковать каждое видео сразу после готовности")
        tl.addWidget(self._start_pub_btn)

        self._pause_btn = QPushButton("⏸ Пауза")
        self._pause_btn.setEnabled(False)
        self._pause_btn.clicked.connect(self._on_pause)
        tl.addWidget(self._pause_btn)

        root.addWidget(toolbar)

        # Activity bar — visible only while running
        self._activity_bar = QWidget()
        self._activity_bar.setMaximumHeight(28)
        self._activity_bar.setAutoFillBackground(True)
        self._activity_bar.setStyleSheet(self._ACTBAR_CSS)
        al = QHBoxLayout(self._activity_bar)
        al.setContentsMargins(8, 3, 8, 3)
        al.setSpacing(8)

        self._spinner_lbl = QLabel("◐")
        self._spinner_lbl.setFixedWidth(16)
        al.addWidget(self._spinner_lbl)

        self._activity_lbl = QLabel("Готов")
        self._activity_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        al.addWidget(self._activity_lbl)

        self._global_bar = QProgressBar()
        self._global_bar.setFixedWidth(140)
        self._global_bar.setFixedHeight(8)
        self._global_bar.setRange(0, 100)
        self._global_bar.setValue(0)
        self._global_bar.setFormat("%v / %m")
        al.addWidget(self._global_bar)

        self._activity_bar.hide()
        root.addWidget(self._activity_bar)

        # Spinner animation timer
        self._spinner_frames = ["◐", "◓", "◑", "◒"]
        self._spinner_idx = 0
        self._spinner_timer = QTimer(self)
        self._spinner_timer.setInterval(200)
        self._spinner_timer.timeout.connect(self._tick_spinner)

        # Main splitter: left column (videos над тегами) | enrichment editor (right)
        _handle_css = "QSplitter::handle { background-color: #30363d; }"
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setStyleSheet(_handle_css)

        # Editor panel — its tags/categories/studios/actors accordion is hosted
        # externally (bottom-left) so tags get much more room.
        self._enrichment_panel = EnrichmentPanel(
            self._config, self._api, self._queue, external_taxonomy=True
        )
        self._enrichment_panel.video_saved.connect(self._on_enrichment_saved)
        self._enrichment_panel.video_published.connect(self._on_video_published)
        self._enrichment_panel.video_delete_requested.connect(self._on_video_delete_requested)

        # Left column: vertical split — videos (top) над тегами/категориями/студиями/актёрами (bottom)
        left_split = QSplitter(Qt.Orientation.Vertical)
        left_split.setChildrenCollapsible(False)
        left_split.setStyleSheet(_handle_css)

        self._queue_widget = QueueWidget(self._queue)
        self._queue_widget.video_selected.connect(self._on_video_selected)
        self._queue_widget.encode_requested.connect(self._on_encode_requested)
        self._queue_widget.upload_requested.connect(self._on_upload_requested)
        self._queue_widget.publish_requested.connect(self._on_publish_requested)
        self._queue_widget.reset_requested.connect(self._on_reset_requested)
        self._queue_widget.videos_delete_requested.connect(self._on_videos_delete_requested)
        self._queue_widget.actor_delete_requested.connect(self._on_actor_delete_requested)
        self._queue_widget.cancel_requested.connect(self._on_pause)
        self._queue_widget.fill_titles_requested.connect(self._on_fill_titles_requested)
        self._queue_widget.fill_titles_videos_requested.connect(self._on_fill_titles_videos_requested)
        self._queue_widget.set_taxonomy_requested.connect(self._on_set_taxonomy_requested)
        left_split.addWidget(self._queue_widget)

        tax_widget = self._enrichment_panel.taxonomy_widget()
        tax_widget.setMinimumHeight(240)
        left_split.addWidget(tax_widget)
        # Tags area gets the larger share of the column height.
        left_split.setSizes([280, 560])
        splitter.addWidget(left_split)

        # Right: enrichment panel or placeholder
        right = QStackedWidget()
        right.addWidget(self._enrichment_panel)

        placeholder = QLabel("Выберите видео для редактирования")
        placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        placeholder.setAutoFillBackground(True)
        placeholder.setStyleSheet(
            f"color: #8b949e; font-size: 14px; background-color: #1e2228;"
        )
        right.addWidget(placeholder)
        right.setCurrentIndex(1)
        self._right_stack = right
        splitter.addWidget(right)

        splitter.setSizes([620, 580])
        root.addWidget(splitter, stretch=1)

    # ------------------------------------------------------------------ actions

    def _on_add_videos(self) -> None:
        """Add individual video files without folder/actor structure."""
        from PySide6.QtWidgets import QFileDialog
        files, _ = QFileDialog.getOpenFileNames(
            self, "Выбрать видеофайлы", "",
            "Видео (*.mp4 *.mkv *.mov *.avi *.wmv *.flv *.webm *.m4v *.ts *.mts *.m2ts);;Все файлы (*)"
        )
        if not files:
            return
        no_actor = self._queue.upsert_actor(
            folder_path=BULK_NO_ACTOR_FOLDER,
            name=BULK_NO_ACTOR_NAME,
            info_attrs={},
        )
        added = 0
        skipped = 0
        for f in files:
            result = self._queue.add_video(no_actor.id, f)
            if result is not None:
                added += 1
            else:
                skipped += 1
        self._refresh_queue()
        if added or skipped:
            msg = f"Добавлено: {added}"
            if skipped:
                msg += f"\nПропущено (уже в очереди): {skipped}"
            QMessageBox.information(self, "Добавлено", msg)

    def _on_add_folders(self) -> None:
        """Open folder browser — user selects the PARENT folder containing actor folders."""
        parent_dir = QFileDialog.getExistingDirectory(
            self,
            "Выберите папку с актёрскими папками",
            "",
        )
        if not parent_dir:
            return

        # Ask whether to derive actor names from folder names
        mode_dlg = _ActorModeDialog(self)
        if not mode_dlg.exec():
            return

        parent = Path(parent_dir)
        from uploader.bulk.scanner import VIDEO_EXTS
        parent_has_videos = any(
            f.is_file() and f.suffix.lower() in VIDEO_EXTS
            for f in parent.iterdir()
        )
        if parent_has_videos:
            # Selected folder itself contains videos — treat it as a single actor folder
            candidates = [parent]
        else:
            candidates = [p for p in parent.iterdir() if p.is_dir()]
            if not candidates:
                candidates = [parent]

        self._import_folders(candidates, use_folder_name=mode_dlg.use_folder_name)

    def _import_folders(self, folders: list[Path], use_folder_name: bool = True) -> None:
        results = scan_folders(folders)
        added = 0
        skipped = 0

        if use_folder_name:
            valid = [s for s in results if s.video_files]
            empty_count = len(results) - len(valid)
            if not valid:
                QMessageBox.information(
                    self, "Нет видео",
                    "В выбранных папках не найдено видеофайлов."
                )
                return

            review_dlg = _ActorNameReviewDialog(valid, self._api, self)
            if not review_dlg.exec():
                return

            approved = review_dlg.get_results()
            skipped = empty_count + (len(valid) - len(approved))  # empty + unchecked

            no_actor = None  # lazily created sentinel for "use existing" folders
            for scan, name, existing_id in approved:
                if existing_id is not None:
                    # Don't create a new actor — attach the existing server actress
                    # as an additional actor on each imported video.
                    if no_actor is None:
                        no_actor = self._queue.upsert_actor(
                            folder_path=BULK_NO_ACTOR_FOLDER,
                            name=BULK_NO_ACTOR_NAME,
                            info_attrs={},
                        )
                    for vf in scan.video_files:
                        v = self._queue.add_video(no_actor.id, str(vf))
                        if v is not None:
                            self._queue.update_video(v.id, actor_ids=[existing_id])
                            added += 1
                    continue
                actor = self._queue.upsert_actor(
                    folder_path=str(scan.folder_path),
                    name=name,
                    info_attrs=scan.info_attrs,
                )
                for vf in scan.video_files:
                    if self._queue.add_video(actor.id, str(vf)) is not None:
                        added += 1
        else:
            # All videos go under one shared "no actor" record
            no_actor = self._queue.upsert_actor(
                folder_path=BULK_NO_ACTOR_FOLDER,
                name=BULK_NO_ACTOR_NAME,
                info_attrs={},
            )
            for scan in results:
                for vf in scan.video_files:
                    if self._queue.add_video(no_actor.id, str(vf)) is not None:
                        added += 1
                if not scan.video_files:
                    skipped += 1

        self._refresh_queue()
        if added or skipped:
            msg = f"Добавлено видео: {added}"
            if skipped:
                msg += f"\nПропущено папок: {skipped}"
            QMessageBox.information(self, "Импорт завершён", msg)

    def _on_refresh_actors(self) -> None:
        """Re-fetch actors from the server so newly-added ones appear in the list."""
        self._enrichment_panel.reload_actors()
        self._stats_label.setText("Список актёров обновлён")
        QTimer.singleShot(2500, lambda: self._stats_label.setText(""))

    # ------------------------------------------------------------------ targeted operations

    def _on_encode_requested(self, vid_ids: list) -> None:
        if self._worker and self._worker.isRunning():
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(self, "Уже выполняется",
                                    "Дождитесь завершения текущей обработки или нажмите «Пауза».")
            return
        self._enrichment_panel.save_current()
        # Ensure all targets are in queued status
        for vid_id in vid_ids:
            v = self._queue.get_video(vid_id)
            if v and v.status not in ("queued",):
                self._queue.update_video(vid_id, status="queued", error=None)
                self._queue_widget.update_status(vid_id, "queued")
        self._worker = BulkWorker(
            self._queue, self._config, self._api,
            auto_publish=False,
            target_vid_ids=list(vid_ids),
        )
        self._connect_worker(self._worker)
        self._worker.start()
        self._set_running_ui(True)
        self._activity_lbl.setText(f"Кодирование {len(vid_ids)} видео…")

    def _on_upload_requested(self, vid_ids: list, publish: bool) -> None:
        self._enrichment_panel.save_current()
        # Queue the uploads and run them one at a time. Running many uploads in parallel
        # hammers the storage/API (the local dev server is single-threaded), which left
        # some videos with files registered out of order → server status "upload_failed"
        # and no publish. Sequential upload avoids that race.
        self._pending_uploads.extend((vid_id, publish) for vid_id in vid_ids)
        self._activity_bar.show()
        self._spinner_timer.start()
        label = "загрузка и публикация" if publish else "загрузка"
        self._activity_lbl.setText(f"В очереди на {label}: {len(self._pending_uploads)} видео…")
        if not self._upload_workers:
            self._start_next_upload()

    def _start_next_upload(self) -> None:
        if not self._pending_uploads:
            return
        vid_id, publish = self._pending_uploads.pop(0)
        from uploader.workers.upload_worker import BulkUploadWorker
        w = BulkUploadWorker(
            video_id=vid_id,
            queue=self._queue,
            config=self._config,
            api=self._api,
            publish=publish,
            parent=self,
        )
        w.progress.connect(
            lambda stage, pct, _v=vid_id: self._on_upload_progress(_v, stage, pct)
        )
        w.log_line.connect(self._on_log_line)
        w.video_published.connect(self._on_video_published)
        w.error.connect(self._on_video_error)
        w.finished.connect(lambda _w=w: self._on_upload_worker_finished(_w))
        self._upload_workers.add(w)
        w.start()

    def _on_upload_worker_finished(self, w) -> None:
        self._upload_workers.discard(w)
        self._start_next_upload()  # chain the next queued upload

    def _on_upload_progress(self, vid_id: int, stage: str, pct: float) -> None:
        self._queue_widget.update_progress(vid_id, stage, pct)
        v = self._queue.get_video(vid_id)
        name = Path(v.file_path).name if v else str(vid_id)
        stage_ru = {"renditions": "кодирование", "hls": "HLS", "upload": "загрузка"}.get(stage, stage)
        self._activity_lbl.setText(f"{name} — {stage_ru} {int(pct * 100)}%")

    def _on_publish_requested(self, vid_ids: list) -> None:
        from uploader.api.models import CompleteUploadRequest
        for vid_id in list(vid_ids):
            video = self._queue.get_video(vid_id)
            if video and video.api_video_id:
                try:
                    self._api.complete_upload(
                        video.api_video_id,
                        CompleteUploadRequest(is_publish=True),
                    )
                    self._on_video_published(vid_id)
                except Exception as exc:
                    log.warning("publish failed %s: %s", vid_id, exc)

    def _on_reset_requested(self, vid_ids: list) -> None:
        for vid_id in list(vid_ids):
            self._queue.update_video(vid_id, status="queued", error=None)
            self._queue_widget.update_status(vid_id, "queued")
        self._update_stats()

    # ------------------------------------------------------------------ worker helpers

    def _connect_worker(self, worker: BulkWorker) -> None:
        worker.video_status_changed.connect(self._on_video_status_changed)
        worker.video_progress.connect(self._on_video_progress)
        worker.video_error.connect(self._on_video_error)
        worker.video_ready.connect(self._on_video_ready)
        worker.video_published.connect(self._on_video_published)
        worker.video_screenshots_ready.connect(self._on_video_screenshots_ready)
        worker.actor_conflict.connect(self._on_actor_conflict)
        worker.batch_finished.connect(self._on_batch_finished)
        worker.log_line.connect(self._on_log_line)

    def _set_running_ui(self, running: bool) -> None:
        self._start_btn.setEnabled(not running)
        self._start_pub_btn.setEnabled(not running)
        self._publish_all_btn.setEnabled(not running)
        self._pause_btn.setEnabled(running)
        if running:
            self._activity_bar.show()
            self._spinner_timer.start()
        self._update_global_bar()

    def _on_start(self, auto_publish: bool = False) -> None:
        if self._worker and self._worker.isRunning():
            return
        self._enrichment_panel.save_current()
        if self._selected_video_id is not None:
            self._queue.update_video(self._selected_video_id, status="queued", error=None)
            self._queue_widget.update_status(self._selected_video_id, "queued")
        self._worker = BulkWorker(self._queue, self._config, self._api, auto_publish=auto_publish)
        self._connect_worker(self._worker)
        self._worker.start()
        self._set_running_ui(True)
        label = "Запуск с автопубликацией..." if auto_publish else "Запуск..."
        self._activity_lbl.setText(label)

    def _on_pause(self) -> None:
        if self._worker:
            self._worker.cancel()
            self._worker.wait(5000)
        self._set_running_ui(False)
        self._spinner_timer.stop()
        self._spinner_lbl.setText("⏸")
        self._activity_lbl.setText("Приостановлено")

    def _on_publish_all(self) -> None:
        self._enrichment_panel.save_current()
        from uploader.bulk.queue import VIDEO_STATUS_ENCODED, VIDEO_STATUS_READY
        candidates = (
            self._queue.list_videos(status=VIDEO_STATUS_ENCODED)
            + [v for v in self._queue.list_videos(status=VIDEO_STATUS_READY) if v.api_video_id]
        )
        if not candidates:
            QMessageBox.information(self, "Нет готовых",
                                    "Нет закодированных или готовых видео для публикации.")
            return
        ans = QMessageBox.question(
            self, "Опубликовать все?",
            f"Загрузить и опубликовать {len(candidates)} видео?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._pub_worker = _PublishAllWorker(candidates, self._queue, self._config, self._api)
        self._pub_worker.progress.connect(self._on_pub_progress)
        self._pub_worker.video_published.connect(self._on_video_published)
        self._pub_worker.finished_all.connect(self._on_pub_finished)
        self._pub_worker.start()
        self._publish_all_btn.setEnabled(False)
        self._start_btn.setEnabled(False)
        self._start_pub_btn.setEnabled(False)
        self._activity_bar.show()
        self._spinner_timer.start()
        self._activity_lbl.setText(f"Публикация 0 / {len(candidates)}...")
        self._global_bar.setMaximum(len(candidates))
        self._global_bar.setValue(0)

    def _on_pub_progress(self, done: int, total: int, title: str) -> None:
        self._activity_lbl.setText(f"Публикация {done} / {total}  —  {title}")
        self._global_bar.setMaximum(total)
        self._global_bar.setValue(done)

    def _on_pub_finished(self, ok: int, failed: int) -> None:
        self._spinner_timer.stop()
        self._spinner_lbl.setText("✔")
        self._activity_lbl.setText(f"Публикация завершена — опубликовано: {ok}, ошибок: {failed}")
        self._publish_all_btn.setEnabled(True)
        self._start_btn.setEnabled(True)
        self._start_pub_btn.setEnabled(True)

    # ------------------------------------------------------------------ worker callbacks

    def _on_video_screenshots_ready(self, vid_id: int) -> None:
        """Reload enrichment panel poster when screenshots become available."""
        video = self._queue.get_video(vid_id)
        if video is None:
            return
        if self._selected_video_id == vid_id:
            self._enrichment_panel.save_current()
            # Re-fetch after save in case DB was updated by save
            video = self._queue.get_video(vid_id)
            if video:
                self._enrichment_panel.load_video(video)
                self._right_stack.setCurrentIndex(0)
        else:
            # Not currently visible — just update poster preview if the video is open
            pass

    def _on_video_published(self, vid_id: int) -> None:
        self._queue.delete_video(vid_id)
        self._queue_widget.remove_video(vid_id)
        if self._selected_video_id == vid_id:
            self._selected_video_id = None
            self._right_stack.setCurrentIndex(1)
        self._update_stats()
        self._update_global_bar()

    def _on_video_delete_requested(self, vid_id: int) -> None:
        self._queue.delete_video(vid_id)
        self._queue_widget.remove_video(vid_id)
        if self._selected_video_id == vid_id:
            self._selected_video_id = None
            self._right_stack.setCurrentIndex(1)
        self._update_stats()
        self._update_global_bar()

    def _on_videos_delete_requested(self, vid_ids: list) -> None:
        # Save unsaved text of the currently open video before any delete
        self._enrichment_panel.save_current()
        for vid_id in list(vid_ids):
            self._queue.delete_video(vid_id)
            self._queue_widget.remove_video(vid_id)
            if self._selected_video_id == vid_id:
                self._selected_video_id = None
                self._right_stack.setCurrentIndex(1)
        self._update_stats()
        self._update_global_bar()

    def _on_actor_delete_requested(self, actor_id: int) -> None:
        self._queue.delete_actor_and_videos(actor_id)
        self._refresh_queue()
        if self._selected_video_id is not None:
            # Check if the selected video was under the deleted actor
            if self._queue.get_video(self._selected_video_id) is None:
                self._selected_video_id = None
                self._right_stack.setCurrentIndex(1)
        self._update_stats()
        self._update_global_bar()

    def _on_fill_titles_requested(self, actor_id: int, lang: str) -> None:
        """Folder-level: fill the title (RU/EN) from the filename for every video."""
        self._fill_titles_for_videos(self._queue.list_videos(actor_id=actor_id), lang)

    def _on_fill_titles_videos_requested(self, vid_ids: list, lang: str) -> None:
        """File-level: fill the title (RU/EN) from the filename for selected videos."""
        videos = [v for v in (self._queue.get_video(i) for i in vid_ids) if v]
        self._fill_titles_for_videos(videos, lang)

    def _fill_titles_for_videos(self, videos: list, lang: str) -> None:
        affected: list[int] = []
        for video in videos:
            stem = Path(video.file_path).stem
            translations = dict(video.translations)
            lang_data = dict(translations.get(lang, {}))
            lang_data["title"] = stem
            translations[lang] = lang_data
            self._queue.update_video(video.id, translations=translations)
            affected.append(video.id)
        # Reflect the change in the editor if one of the filled videos is open.
        if self._selected_video_id in affected:
            v = self._queue.get_video(self._selected_video_id)
            if v:
                self._enrichment_panel.load_video(v)

    def _on_set_taxonomy_requested(self, actor_id: int) -> None:
        """Folder-level: assign tags/studios/categories to every video in the folder."""
        videos = self._queue.list_videos(actor_id=actor_id)
        if not videos:
            return
        self._enrichment_panel.save_current()
        pools = self._enrichment_panel.get_taxonomy_pools()
        dlg = _BulkTaxonomyDialog(pools, len(videos), self)
        if not dlg.exec():
            return
        sel = dlg.get_values()
        mode = sel["mode"]  # "add" | "replace"
        dims = (("tags", "tag_ids"), ("categories", "category_ids"), ("studios", "studio_ids"))

        applied = 0
        for video in videos:
            updates: dict = {}
            for dim_key, vid_attr in dims:
                chosen = sel[dim_key]
                if not chosen:
                    continue  # empty section → leave this dimension untouched
                existing = list(getattr(video, vid_attr) or [])
                if mode == "add":
                    updates[vid_attr] = existing + [c for c in chosen if c not in existing]
                else:
                    updates[vid_attr] = list(chosen)
            if not updates:
                continue
            self._queue.update_video(video.id, **updates)
            applied += 1
            # Patch the server too if this video is already uploaded.
            if video.api_video_id:
                payload = {
                    {"tag_ids": "tags", "category_ids": "categories", "studio_ids": "studios"}[k]: v
                    for k, v in updates.items()
                }
                try:
                    self._api.patch_video(video.api_video_id, payload)
                except Exception as exc:
                    log.warning("bulk taxonomy patch_video failed for %s: %s", video.id, exc)

        # Reload the open video so its taxonomy selection reflects the change.
        if self._selected_video_id is not None:
            v = self._queue.get_video(self._selected_video_id)
            if v and v.actor_id == actor_id:
                self._enrichment_panel.load_video(v)

        QMessageBox.information(
            self, "Готово",
            f"Теги/студии/категории применены к {applied} видео." if applied
            else "Ничего не выбрано — изменений нет.",
        )

    def _on_video_status_changed(self, vid_id: int, status: str) -> None:
        self._queue_widget.update_status(vid_id, status)
        self._update_stats()
        self._update_global_bar()

    def _on_video_progress(self, vid_id: int, stage: str, pct: float) -> None:
        self._queue_widget.update_progress(vid_id, stage, pct)
        video = self._queue.get_video(vid_id)
        name = Path(video.file_path).name if video else f"#{vid_id}"
        stage_ru = {"renditions": "кодирование", "hls": "HLS", "trailer": "трейлер",
                    "screenshots": "скриншоты", "upload": "загрузка"}.get(stage, stage)
        self._activity_lbl.setText(f"{name}  —  {stage_ru}  {int(pct * 100)}%")

    def _on_video_error(self, vid_id: int, msg: str) -> None:
        self._queue_widget.update_status(vid_id, "failed")
        self._update_global_bar()

    def _on_video_ready(self, vid_id: int) -> None:
        self._queue_widget.update_status(vid_id, "ready")
        self._update_global_bar()

    def _on_log_line(self, msg: str) -> None:
        log.info("[bulk] %s", msg)
        # Show brief API/system messages that aren't covered by video_progress
        if any(k in msg for k in ("Актёр создан", "Тег создан", "→", "Video created", "warning", "Warning")):
            self._activity_lbl.setText(msg[:90])

    def _on_batch_finished(self) -> None:
        self._set_running_ui(False)
        self._spinner_timer.stop()
        self._spinner_lbl.setText("✓")
        counts = self._queue.count_by_status()
        ready = counts.get("ready", 0)
        failed = counts.get("failed", 0)
        self._activity_lbl.setText(f"Завершено — готово: {ready}, ошибок: {failed}")
        self._update_stats()
        self._update_global_bar()

    def _on_actor_conflict(
        self,
        local_actor_id: int,
        name: str,
        api_actor_id: int,
        aliases: list[str],
    ) -> None:
        dlg = ActorConflictDialog(name, api_actor_id, aliases, self)
        if dlg.exec():
            choice = dlg.chosen_api_actor_id
            new_name = dlg.new_name
            if choice is not None:
                # Merge: use existing actor
                self._worker.resolve_actor_conflict(local_actor_id, choice)
                self._queue.set_actor_api_id(local_actor_id, choice)
            elif new_name:
                # Create with new name
                self._queue.rename_actor(local_actor_id, new_name)
                self._worker.retry_actor(local_actor_id)
        else:
            # User cancelled: skip all videos for this actor
            self._worker.skip_actor(local_actor_id)

    # ------------------------------------------------------------------ enrichment

    def _on_video_selected(self, vid_id: int) -> None:
        self._enrichment_panel.save_current()
        self._selected_video_id = vid_id
        video = self._queue.get_video(vid_id)
        if video is None:
            return
        self._enrichment_panel.load_video(video)
        self._right_stack.setCurrentIndex(0)

    def _on_enrichment_saved(self, vid_id: int) -> None:
        self._queue_widget.refresh()

    # ------------------------------------------------------------------ helpers

    def _tick_spinner(self) -> None:
        self._spinner_lbl.setText(self._spinner_frames[self._spinner_idx % len(self._spinner_frames)])
        self._spinner_idx += 1

    def _update_global_bar(self) -> None:
        counts = self._queue.count_by_status()
        total = sum(counts.values())
        done = counts.get("ready", 0) + counts.get("failed", 0)
        self._global_bar.setMaximum(max(total, 1))
        self._global_bar.setValue(done)
        self._global_bar.setFormat(f"{done} / {total}")

    def _refresh_queue(self) -> None:
        self._queue_widget.refresh()
        self._update_stats()

    def _update_stats(self) -> None:
        counts = self._queue.count_by_status()
        total = sum(counts.values())
        ready = counts.get("ready", 0)
        encoding = counts.get("encoding", 0) + counts.get("uploading", 0)
        failed = counts.get("failed", 0)
        parts = [f"Всего: {total}"]
        if encoding:
            parts.append(f"В работе: {encoding}")
        if ready:
            parts.append(f"Готово: {ready}")
        if failed:
            parts.append(f"Ошибок: {failed}")
        self._stats_label.setText("  |  ".join(parts))

    # ------------------------------------------------------------------ drag & drop

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        folders = [Path(u.toLocalFile()) for u in event.mimeData().urls() if Path(u.toLocalFile()).is_dir()]
        if folders:
            self._import_folders(folders)
