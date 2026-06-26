from __future__ import annotations

import faulthandler
import logging
import os
import sys
import traceback

from PySide6.QtWidgets import QApplication, QMessageBox

from uploader.config import AppConfig
from uploader.ui.app_window import AppWindow
from uploader.ui.login_dialog import LoginDialog
from uploader.ui.main_window import MainWindow  # kept for backward compat
from uploader.utils.logger import get_log_dir, setup_logging

log = logging.getLogger(__name__)


def _install_crash_handlers() -> None:
    """Write native segfaults and unhandled Python exceptions to log files."""
    log_dir = get_log_dir()

    # faulthandler catches C-level crashes (segfaults in Qt/PySide6)
    crash_file = log_dir / "crash.log"
    try:
        faulthandler.enable(open(crash_file, "a"))
    except Exception:
        pass

    # sys.excepthook catches unhandled Python exceptions on the main thread
    def _excepthook(exc_type, exc_value, exc_tb):
        msg = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        log.critical("Unhandled exception:\n%s", msg)
        try:
            QMessageBox.critical(
                None,
                "Неожиданная ошибка",
                f"Программа столкнулась с ошибкой:\n\n{exc_value}\n\n"
                f"Подробности записаны в лог:\n{log_dir / 'uploader.log'}",
            )
        except Exception:
            pass

    sys.excepthook = _excepthook

    # sys.unraisablehook catches exceptions that escape QThread.run() and similar
    # contexts where Python cannot propagate the exception normally.
    def _unraisable_hook(unraisable):
        msg = "".join(traceback.format_exception(
            unraisable.exc_type, unraisable.exc_value, unraisable.exc_traceback
        ))
        log.critical("Unraisable exception (%s):\n%s", unraisable.object, msg)

    sys.unraisablehook = _unraisable_hook


def main() -> None:
    setup_logging()
    _install_crash_handlers()

    app = QApplication(sys.argv)
    app.setApplicationName("Content Uploader")
    app.setOrganizationName("24Uploader")

    config = AppConfig.load()

    # Try auto-login with saved credentials
    if config.base_url and config.username:
        saved_pass = config.get_password()
        if saved_pass:
            from uploader.api.client import ApiClient
            client = ApiClient(base_url=config.base_url)
            try:
                client.login(config.username, saved_pass)
                log.info("Auto-login succeeded for %s", config.username)
                window = AppWindow(config, client)
                window.show()
                sys.exit(app.exec())
                return
            except Exception as e:
                log.warning("Auto-login failed: %s — showing login dialog", e)

    login_dlg = LoginDialog(config)
    if login_dlg.exec() and login_dlg.api_client:
        window = AppWindow(config, login_dlg.api_client)
        window.show()
        sys.exit(app.exec())
    else:
        sys.exit(0)


if __name__ == "__main__":
    main()
