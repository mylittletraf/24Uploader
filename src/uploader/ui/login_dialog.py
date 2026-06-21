from __future__ import annotations

import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from uploader.api.client import ApiClient, AuthError, PermissionError
from uploader.config import AppConfig

log = logging.getLogger(__name__)


class LoginDialog(QDialog):
    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self.api_client: ApiClient | None = None

        self.setWindowTitle("Вход — Content Uploader")
        self.setMinimumWidth(420)
        self._build_ui()
        self._load_saved()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        title = QLabel("<b>Войдите в систему</b>")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        form = QFormLayout()
        self._url_edit = QLineEdit()
        self._url_edit.setPlaceholderText("https://api.example.com/api/v1")
        self._user_edit = QLineEdit()
        self._pass_edit = QLineEdit()
        self._pass_edit.setEchoMode(QLineEdit.EchoMode.Password)

        form.addRow("API URL:", self._url_edit)
        form.addRow("Логин:", self._user_edit)
        form.addRow("Пароль:", self._pass_edit)
        layout.addLayout(form)

        self._status_label = QLabel("")
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._status_label)

        test_btn = QPushButton("Проверить подключение")
        test_btn.clicked.connect(self._on_test)
        layout.addWidget(test_btn)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _load_saved(self) -> None:
        self._url_edit.setText(self._config.base_url)
        self._user_edit.setText(self._config.username)
        saved_pass = self._config.get_password()
        self._pass_edit.setText(saved_pass)

    def _on_test(self) -> None:
        self._status_label.setText("Подключение...")
        try:
            client = self._make_client()
            client.login(self._user_edit.text().strip(), self._pass_edit.text())
            # Try fetching servers to verify staff permissions
            client.get_storage_servers("video")
            self._status_label.setText("✓ Подключение успешно")
            self._status_label.setStyleSheet("color: green")
        except AuthError as e:
            self._status_label.setText(f"✗ {e}")
            self._status_label.setStyleSheet("color: red")
        except PermissionError as e:
            self._status_label.setText(f"✗ {e}")
            self._status_label.setStyleSheet("color: red")
        except Exception as e:
            self._status_label.setText(f"✗ Ошибка: {e}")
            self._status_label.setStyleSheet("color: red")

    def _make_client(self) -> ApiClient:
        url = self._url_edit.text().strip().rstrip("/")
        return ApiClient(base_url=url)

    def _on_accept(self) -> None:
        url = self._url_edit.text().strip().rstrip("/")
        username = self._user_edit.text().strip()
        password = self._pass_edit.text()

        if not url or not username or not password:
            QMessageBox.warning(self, "Ошибка", "Заполните все поля")
            return

        client = self._make_client()
        try:
            client.login(username, password)
        except AuthError as e:
            QMessageBox.critical(self, "Ошибка входа", str(e))
            return
        except Exception as e:
            QMessageBox.critical(self, "Ошибка", str(e))
            return

        # Save non-secret config
        self._config.base_url = url
        self._config.username = username
        self._config.set_password(password)
        self._config.save()

        self.api_client = client
        self.accept()
