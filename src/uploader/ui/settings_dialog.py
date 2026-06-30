from __future__ import annotations

import json
import logging

from PySide6.QtCore import Qt, QObject, QRunnable, QThreadPool, Signal
from shiboken6 import isValid as _shiboken_isValid
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from uploader.api.client import ApiClient
from uploader.api.models import StorageServer
from uploader.config import AppConfig, TrailerConfig, WatermarkConfig

log = logging.getLogger(__name__)


class _ServersLoader(QRunnable):
    class Signals(QObject):
        video_done = Signal(list)
        image_done = Signal(list)
        error = Signal(str)

    def __init__(self, api: ApiClient) -> None:
        super().__init__()
        self.signals = _ServersLoader.Signals()
        self._api = api

    def run(self) -> None:
        try:
            self.signals.video_done.emit(self._api.get_storage_servers("video"))
        except Exception as e:
            self.signals.error.emit(f"Video: {e}")
        try:
            self.signals.image_done.emit(self._api.get_storage_servers("image"))
        except Exception as e:
            self.signals.error.emit(f"Image: {e}")


class SettingsDialog(QDialog):
    def __init__(self, config: AppConfig, api: ApiClient, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self._api = api
        self._video_servers: list[StorageServer] = []
        self._image_servers: list[StorageServer] = []
        self.setWindowTitle("Настройки")
        self.setMinimumWidth(520)
        self._build_ui()
        self._load()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        tabs.addTab(self._encoding_tab(), "Кодирование")
        tabs.addTab(self._renditions_tab(), "Разрешения")
        tabs.addTab(self._servers_tab(), "Серверы")
        tabs.addTab(self._trailer_tab(), "Трейлер")
        tabs.addTab(self._watermark_tab(), "Водяной знак")
        tabs.addTab(self._paths_tab(), "Пути")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ------------------------------------------------------------------ tabs

    def _encoding_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        form = QFormLayout()

        self._hw_encoder_combo = QComboBox()
        self._hw_encoder_combo.addItems(["cpu", "nvenc"])
        self._hw_encoder_combo.currentTextChanged.connect(self._on_hw_encoder_changed)
        check_btn = QPushButton("Проверить NVENC")
        check_btn.setFixedWidth(130)
        check_btn.clicked.connect(self._check_nvenc)
        hw_row = QHBoxLayout()
        hw_row.addWidget(self._hw_encoder_combo)
        hw_row.addWidget(check_btn)
        form.addRow("Кодировщик:", hw_row)

        self._nvenc_codec_combo = QComboBox()
        self._nvenc_codec_combo.addItems(["h264", "hevc"])
        self._nvenc_codec_label = QLabel("Кодек NVENC:")
        form.addRow(self._nvenc_codec_label, self._nvenc_codec_combo)

        self._nvenc_multipass_check = QCheckBox("Высокое качество NVENC (-tune hq -multipass fullres)")
        self._nvenc_multipass_label = QLabel("")
        form.addRow(self._nvenc_multipass_check)

        self._use_nvdec_check = QCheckBox("Аппаратное декодирование NVDEC (-hwaccel cuda)")
        form.addRow(self._use_nvdec_check)

        self._auto_publish_check = QCheckBox("Публиковать автоматически после загрузки")
        form.addRow(self._auto_publish_check)

        self._preset_combo = QComboBox()
        self._preset_combo.addItems(["veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"])
        self._preset_label = QLabel("Пресет (CPU):")
        form.addRow(self._preset_label, self._preset_combo)

        self._crf_check = QCheckBox("Режим CRF / CQ (вместо ABR)")
        form.addRow(self._crf_check)

        self._threads_spin = QSpinBox()
        self._threads_spin.setRange(0, 32)
        self._threads_spin.setSpecialValueText("авто")
        self._threads_row_label = QLabel("Потоки ffmpeg (CPU):")
        form.addRow(self._threads_row_label, self._threads_spin)

        self._concurrency_spin = QSpinBox()
        self._concurrency_spin.setRange(1, 10)
        form.addRow("Параллельных задач (макс. 10):", self._concurrency_spin)

        self._screenshots_spin = QSpinBox()
        self._screenshots_spin.setRange(1, 50)
        form.addRow("Количество скриншотов:", self._screenshots_spin)

        layout.addLayout(form)
        layout.addStretch()
        return w

    def _on_hw_encoder_changed(self, value: str) -> None:
        is_nvenc = value == "nvenc"
        self._preset_label.setText("Пресет NVENC (p1=быстро … p7=качество):" if is_nvenc else "Пресет (CPU):")
        self._threads_spin.setEnabled(not is_nvenc)
        self._threads_row_label.setEnabled(not is_nvenc)
        self._nvenc_codec_combo.setEnabled(is_nvenc)
        self._nvenc_codec_label.setEnabled(is_nvenc)
        self._nvenc_multipass_check.setEnabled(is_nvenc)
        self._use_nvdec_check.setEnabled(is_nvenc)

    def _check_nvenc(self) -> None:
        import subprocess
        from PySide6.QtWidgets import QMessageBox
        try:
            result = subprocess.run(
                ["ffmpeg", "-hide_banner", "-encoders"],
                capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=10
            )
            if "h264_nvenc" in result.stdout:
                QMessageBox.information(self, "NVENC", "h264_nvenc доступен — GPU кодирование работает.")
            else:
                QMessageBox.warning(self, "NVENC",
                    "h264_nvenc НЕ найден в выводе ffmpeg -encoders.\n"
                    "Убедитесь, что ffmpeg собран с поддержкой NVENC и установлены драйверы NVIDIA.")
        except FileNotFoundError:
            QMessageBox.critical(self, "NVENC", "ffmpeg не найден в PATH.")
        except Exception as e:
            QMessageBox.critical(self, "NVENC", f"Ошибка: {e}")

    def _renditions_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        group = QGroupBox("Рендишены по умолчанию")
        form = QFormLayout(group)

        self._render_1080 = QCheckBox("1080p (1920×1080)")
        form.addRow("", self._render_1080)

        cb720 = QCheckBox("720p (1280×720) — обязательно")
        cb720.setChecked(True)
        cb720.setEnabled(False)
        form.addRow("", cb720)

        cb480 = QCheckBox("480p (854×480) — обязательно")
        cb480.setChecked(True)
        cb480.setEnabled(False)
        form.addRow("", cb480)

        layout.addWidget(group)
        layout.addWidget(QLabel(
            "<small><i>720p и 480p всегда включены. "
            "1080p автоматически отключается, если источник ниже 1080p.</i></small>"
        ))
        layout.addStretch()
        return w

    def _servers_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        video_group = QGroupBox("Video-сервер по умолчанию")
        v_layout = QVBoxLayout(video_group)
        self._settings_video_list = QListWidget()
        self._settings_video_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self._settings_video_list.currentRowChanged.connect(self._on_video_server_row_changed)
        v_layout.addWidget(self._settings_video_list)
        layout.addWidget(video_group)

        vid_form = QFormLayout()
        vid_key_row = QHBoxLayout()
        self._video_key_edit = QLineEdit()
        self._video_key_edit.setPlaceholderText("Путь к SSH-ключу, напр. C:/Users/user/.ssh/uploader_ed25519")
        vid_key_btn = QPushButton("...")
        vid_key_btn.setFixedWidth(30)
        vid_key_btn.clicked.connect(self._browse_video_key)
        vid_key_row.addWidget(self._video_key_edit)
        vid_key_row.addWidget(vid_key_btn)
        vid_form.addRow("SSH ключ:", vid_key_row)
        self._video_upload_path_edit = QLineEdit()
        self._video_upload_path_edit.setPlaceholderText(
            "Базовый путь (если API вернул относительный), напр. /mnt/d/content или D:/content"
        )
        vid_form.addRow("Upload path (override):", self._video_upload_path_edit)
        layout.addLayout(vid_form)

        image_group = QGroupBox("Image-сервер по умолчанию (для обложек актёров/тегов)")
        i_layout = QVBoxLayout(image_group)
        self._settings_image_list = QListWidget()
        self._settings_image_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self._settings_image_list.currentRowChanged.connect(self._on_image_server_row_changed)
        i_layout.addWidget(self._settings_image_list)
        layout.addWidget(image_group)

        img_form = QFormLayout()
        img_key_row = QHBoxLayout()
        self._image_key_edit = QLineEdit()
        self._image_key_edit.setPlaceholderText("Путь к SSH-ключу, напр. C:/Users/user/.ssh/uploader_ed25519")
        img_key_btn = QPushButton("...")
        img_key_btn.setFixedWidth(30)
        img_key_btn.clicked.connect(self._browse_image_key)
        img_key_row.addWidget(self._image_key_edit)
        img_key_row.addWidget(img_key_btn)
        img_form.addRow("SSH ключ:", img_key_row)
        self._image_upload_path_edit = QLineEdit()
        self._image_upload_path_edit.setPlaceholderText(
            "Базовый путь (если API вернул относительный), напр. /mnt/d/content или D:/content"
        )
        img_form.addRow("Upload path (override):", self._image_upload_path_edit)
        layout.addLayout(img_form)

        self._servers_status = QLabel("")
        layout.addWidget(self._servers_status)

        refresh_btn = QPushButton("↻ Обновить список серверов")
        refresh_btn.clicked.connect(self._load_servers)
        layout.addWidget(refresh_btn)

        layout.addStretch()
        self._load_servers()
        return w

    def _on_video_server_row_changed(self, row: int) -> None:
        if 0 <= row < len(self._video_servers):
            creds = self._config.get_server_creds(self._video_servers[row].id)
            self._video_key_edit.setText(creds.get("key_path", ""))

    def _on_image_server_row_changed(self, row: int) -> None:
        offset = 1  # first item is "— Не выбирать"
        idx = row - offset
        if 0 <= idx < len(self._image_servers):
            creds = self._config.get_server_creds(self._image_servers[idx].id)
            self._image_key_edit.setText(creds.get("key_path", ""))
        else:
            self._image_key_edit.clear()

    def _browse_video_key(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Выберите SSH-ключ", "", "All files (*)")
        if path:
            self._video_key_edit.setText(path)

    def _browse_image_key(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Выберите SSH-ключ", "", "All files (*)")
        if path:
            self._image_key_edit.setText(path)

    def _load_servers(self) -> None:
        self._servers_status.setText("Загрузка серверов...")
        loader = _ServersLoader(self._api)
        def _guarded(fn, _dlg=self):
            def _cb(*args, **kwargs):
                if _shiboken_isValid(_dlg):
                    fn(*args, **kwargs)
            return _cb
        loader.signals.video_done.connect(_guarded(self._on_settings_video_loaded))
        loader.signals.image_done.connect(_guarded(self._on_settings_image_loaded))
        loader.signals.error.connect(
            _guarded(lambda msg: self._servers_status.setText(f"Ошибка: {msg}"))
        )
        QThreadPool.globalInstance().start(loader)

    def _on_settings_video_loaded(self, servers: list) -> None:
        self._video_servers = servers
        self._settings_video_list.clear()
        saved_id = self._config.default_video_server_id
        for i, s in enumerate(servers):
            item = self._make_server_item(s)
            self._settings_video_list.addItem(item)
            if s.id == saved_id:
                self._settings_video_list.setCurrentRow(i)
                creds = self._config.get_server_creds(s.id)
                self._video_key_edit.setText(creds.get("key_path", ""))
        self._servers_status.setText("")

    def _on_settings_image_loaded(self, servers: list) -> None:
        self._image_servers = servers
        self._settings_image_list.clear()
        none_item = QListWidgetItem("— Не выбирать")
        none_item.setData(Qt.ItemDataRole.UserRole, None)
        self._settings_image_list.addItem(none_item)
        saved_id = self._config.default_image_server_id
        for s in servers:
            item = self._make_server_item(s)
            self._settings_image_list.addItem(item)
            if s.id == saved_id:
                self._settings_image_list.setCurrentItem(item)
        if saved_id is None:
            self._settings_image_list.setCurrentRow(0)

    def _make_server_item(self, s: StorageServer) -> QListWidgetItem:
        free = f"  {s.free_gb:.1f} ГБ свободно" if s.capacity_limit_gb else ""
        text = f"{s.name}  [{s.backend}]  {s.health_status}{free}"
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, s.id)
        return item

    def _trailer_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)

        self._trailer_mode_combo = QComboBox()
        self._trailer_mode_combo.addItems(["percent", "even"])
        form.addRow("Режим позиций:", self._trailer_mode_combo)

        self._trailer_percents_edit = QLineEdit()
        self._trailer_percents_edit.setPlaceholderText("10,25,50,75,90")
        form.addRow("Проценты (режим percent):", self._trailer_percents_edit)

        self._trailer_count_spin = QSpinBox()
        self._trailer_count_spin.setRange(1, 20)
        form.addRow("Количество сегментов (режим even):", self._trailer_count_spin)

        self._trailer_offset_start = QDoubleSpinBox()
        self._trailer_offset_start.setRange(0, 40)
        self._trailer_offset_start.setSuffix(" %")
        form.addRow("Отступ начала (режим even):", self._trailer_offset_start)

        self._trailer_offset_end = QDoubleSpinBox()
        self._trailer_offset_end.setRange(0, 40)
        self._trailer_offset_end.setSuffix(" %")
        form.addRow("Отступ конца (режим even):", self._trailer_offset_end)

        self._trailer_seg_sec = QDoubleSpinBox()
        self._trailer_seg_sec.setRange(1, 30)
        self._trailer_seg_sec.setSuffix(" сек")
        form.addRow("Длина сегмента:", self._trailer_seg_sec)

        return w

    def _watermark_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)

        self._wm_enabled = QCheckBox("Включить водяной знак")
        form.addRow(self._wm_enabled)

        row = QHBoxLayout()
        self._wm_path_edit = QLineEdit()
        self._wm_path_edit.setReadOnly(True)
        browse_btn = QPushButton("...")
        browse_btn.setFixedWidth(30)
        browse_btn.clicked.connect(self._browse_watermark)
        row.addWidget(self._wm_path_edit)
        row.addWidget(browse_btn)
        form.addRow("PNG файл:", row)

        self._wm_corner = QComboBox()
        self._wm_corner.addItems(["top-left", "top-right", "bottom-left", "bottom-right"])
        form.addRow("Угол:", self._wm_corner)

        self._wm_offset_x = QSpinBox()
        self._wm_offset_x.setRange(0, 500)
        form.addRow("Отступ X (px):", self._wm_offset_x)

        self._wm_offset_y = QSpinBox()
        self._wm_offset_y.setRange(0, 500)
        form.addRow("Отступ Y (px):", self._wm_offset_y)

        self._wm_scale = QDoubleSpinBox()
        self._wm_scale.setRange(0, 100)
        self._wm_scale.setSpecialValueText("Нативный размер")
        self._wm_scale.setSuffix(" %")
        form.addRow("Масштаб:", self._wm_scale)

        self._wm_opacity = QDoubleSpinBox()
        self._wm_opacity.setRange(0.0, 1.0)
        self._wm_opacity.setSingleStep(0.05)
        form.addRow("Прозрачность (0..1):", self._wm_opacity)

        return w

    def _paths_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)

        row = QHBoxLayout()
        self._temp_dir_edit = QLineEdit()
        browse_btn = QPushButton("...")
        browse_btn.setFixedWidth(30)
        browse_btn.clicked.connect(self._browse_temp)
        row.addWidget(self._temp_dir_edit)
        row.addWidget(browse_btn)
        form.addRow("Рабочая папка (temp):", row)
        form.addRow(QLabel("Оставьте пустым для %APPDATA%/24Uploader/temp"))

        mirror_row = QHBoxLayout()
        self._mirror_dir_edit = QLineEdit()
        mirror_btn = QPushButton("...")
        mirror_btn.setFixedWidth(30)
        mirror_btn.clicked.connect(self._browse_mirror)
        mirror_row.addWidget(self._mirror_dir_edit)
        mirror_row.addWidget(mirror_btn)
        form.addRow("Локальное зеркало:", mirror_row)
        form.addRow(QLabel(
            "Копирует файлы в <папка>/<сервер>/… параллельно с загрузкой.\n"
            "Оставьте пустым для отключения."
        ))

        return w

    # ------------------------------------------------------------------ load/save

    def _load(self) -> None:
        cfg = self._config
        self._render_1080.setChecked(1080 in cfg.default_renditions)

        idx = self._hw_encoder_combo.findText(cfg.hw_encoder)
        if idx >= 0:
            self._hw_encoder_combo.setCurrentIndex(idx)
        idx = self._nvenc_codec_combo.findText(cfg.nvenc_codec)
        if idx >= 0:
            self._nvenc_codec_combo.setCurrentIndex(idx)
        self._nvenc_multipass_check.setChecked(cfg.nvenc_multipass)
        self._use_nvdec_check.setChecked(cfg.use_nvdec)
        self._auto_publish_check.setChecked(cfg.auto_publish)
        self._on_hw_encoder_changed(cfg.hw_encoder)

        idx = self._preset_combo.findText(cfg.ffmpeg_preset)
        if idx >= 0:
            self._preset_combo.setCurrentIndex(idx)
        self._crf_check.setChecked(cfg.use_crf)
        self._threads_spin.setValue(cfg.ffmpeg_threads)
        self._concurrency_spin.setValue(cfg.max_concurrent_encodes)
        self._screenshots_spin.setValue(cfg.screenshot_count)

        t = cfg.trailer
        idx = self._trailer_mode_combo.findText(t.mode)
        if idx >= 0:
            self._trailer_mode_combo.setCurrentIndex(idx)
        self._trailer_percents_edit.setText(",".join(str(p) for p in t.percents))
        self._trailer_count_spin.setValue(t.trailer_count)
        self._trailer_offset_start.setValue(t.offset_start_pct)
        self._trailer_offset_end.setValue(t.offset_end_pct)
        self._trailer_seg_sec.setValue(t.segment_seconds)

        wm = cfg.watermark
        self._wm_enabled.setChecked(wm.enabled)
        self._wm_path_edit.setText(wm.path)
        idx = self._wm_corner.findText(wm.corner)
        if idx >= 0:
            self._wm_corner.setCurrentIndex(idx)
        self._wm_offset_x.setValue(wm.offset_x)
        self._wm_offset_y.setValue(wm.offset_y)
        self._wm_scale.setValue(wm.scale_pct)
        self._wm_opacity.setValue(wm.opacity)

        self._temp_dir_edit.setText(cfg.temp_dir)
        self._mirror_dir_edit.setText(cfg.mirror_dir)
        self._video_upload_path_edit.setText(cfg.default_video_server_upload_path)
        self._image_upload_path_edit.setText(cfg.default_image_server_upload_path)

    def _on_accept(self) -> None:
        cfg = self._config
        cfg.auto_publish = self._auto_publish_check.isChecked()
        cfg.hw_encoder = self._hw_encoder_combo.currentText()
        cfg.nvenc_codec = self._nvenc_codec_combo.currentText()
        cfg.nvenc_multipass = self._nvenc_multipass_check.isChecked()
        cfg.use_nvdec = self._use_nvdec_check.isChecked()
        cfg.ffmpeg_preset = self._preset_combo.currentText()
        cfg.use_crf = self._crf_check.isChecked()
        cfg.ffmpeg_threads = self._threads_spin.value()
        cfg.max_concurrent_encodes = self._concurrency_spin.value()
        cfg.screenshot_count = self._screenshots_spin.value()

        try:
            pcts = [int(x.strip()) for x in self._trailer_percents_edit.text().split(",") if x.strip()]
        except ValueError:
            pcts = [10, 25, 50, 75, 90]

        cfg.trailer = TrailerConfig(
            mode=self._trailer_mode_combo.currentText(),
            percents=pcts,
            trailer_count=self._trailer_count_spin.value(),
            offset_start_pct=self._trailer_offset_start.value(),
            offset_end_pct=self._trailer_offset_end.value(),
            segment_seconds=self._trailer_seg_sec.value(),
        )
        cfg.watermark = WatermarkConfig(
            enabled=self._wm_enabled.isChecked(),
            path=self._wm_path_edit.text(),
            corner=self._wm_corner.currentText(),
            offset_x=self._wm_offset_x.value(),
            offset_y=self._wm_offset_y.value(),
            scale_pct=self._wm_scale.value(),
            opacity=self._wm_opacity.value(),
        )
        cfg.temp_dir = self._temp_dir_edit.text()
        cfg.mirror_dir = self._mirror_dir_edit.text().strip()

        renditions = [720, 480]
        if self._render_1080.isChecked():
            renditions.insert(0, 1080)
        cfg.default_renditions = renditions

        if self._video_servers:
            row = self._settings_video_list.currentRow()
            if 0 <= row < len(self._video_servers):
                cfg.default_video_server_id = self._video_servers[row].id
                creds = cfg.get_server_creds(self._video_servers[row].id)
                creds["key_path"] = self._video_key_edit.text().strip()
                cfg.set_server_creds(self._video_servers[row].id, creds)
            else:
                cfg.default_video_server_id = None
        cfg.default_video_server_upload_path = self._video_upload_path_edit.text().strip()

        if self._image_servers:
            item = self._settings_image_list.currentItem()
            server_id = item.data(Qt.ItemDataRole.UserRole) if item else None
            cfg.default_image_server_id = server_id
            if server_id is not None:
                creds = cfg.get_server_creds(server_id)
                creds["key_path"] = self._image_key_edit.text().strip()
                cfg.set_server_creds(server_id, creds)
        cfg.default_image_server_upload_path = self._image_upload_path_edit.text().strip()

        cfg.save()
        self.accept()

    def _browse_watermark(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Выберите PNG", "", "Images (*.png)")
        if path:
            self._wm_path_edit.setText(path)

    def _browse_temp(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Выберите рабочую папку")
        if path:
            self._temp_dir_edit.setText(path)

    def _browse_mirror(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Выберите папку для локального зеркала")
        if path:
            self._mirror_dir_edit.setText(path)
