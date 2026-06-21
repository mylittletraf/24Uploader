from __future__ import annotations

import logging

from PySide6.QtCore import QThread, Signal

from uploader.ffmpeg.probe import ProbeError, ProbeResult, run_ffprobe
from uploader.utils.external_id import sha1_file

log = logging.getLogger(__name__)


class ProbeWorker(QThread):
    finished = Signal(object)   # ProbeResult
    error = Signal(str)
    progress = Signal(str)      # status text

    def __init__(self, path: str, parent=None) -> None:
        super().__init__(parent)
        self._path = path
        self.probe_result: ProbeResult | None = None
        self.external_id: str = ""

    def run(self) -> None:
        try:
            self.progress.emit("Анализ видео (ffprobe)...")
            result = run_ffprobe(self._path)
            self.probe_result = result

            self.progress.emit("Вычисление идентификатора файла...")
            self.external_id = sha1_file(self._path)

            self.finished.emit(result)
        except ProbeError as e:
            self.error.emit(str(e))
        except Exception as e:
            log.exception("ProbeWorker unexpected error")
            self.error.emit(f"Неожиданная ошибка: {e}")
