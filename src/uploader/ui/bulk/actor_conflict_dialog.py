from __future__ import annotations

from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QRadioButton,
    QVBoxLayout,
)


class ActorConflictDialog(QDialog):
    """
    Shown when an actor with the folder name already exists on the backend.
    User can: merge with existing | pick an alias as the new name | enter a new name.
    """

    def __init__(
        self,
        name: str,
        api_actor_id: int,
        aliases: list[str],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Конфликт имени актёра")
        self.setMinimumWidth(420)

        self._api_actor_id = api_actor_id
        self.chosen_api_actor_id: int | None = None
        self.new_name: str = ""

        layout = QVBoxLayout(self)

        layout.addWidget(QLabel(
            f"Актёр <b>{name}</b> уже существует на сервере (ID={api_actor_id}).\n"
            "Что сделать с видео из этой папки?"
        ))

        btn_group = QButtonGroup(self)

        # Option 1: merge
        self._rb_merge = QRadioButton(f"Привязать к существующему актёру (ID={api_actor_id})")
        self._rb_merge.setChecked(True)
        btn_group.addButton(self._rb_merge)
        layout.addWidget(self._rb_merge)

        # Option 2: use an alias
        if aliases:
            for alias in aliases:
                rb = QRadioButton(f"Создать нового с именем: «{alias}»")
                rb.setProperty("alias", alias)
                btn_group.addButton(rb)
                layout.addWidget(rb)
            self._alias_buttons = [b for b in btn_group.buttons() if b.property("alias")]
        else:
            self._alias_buttons = []

        # Option 3: enter manually
        self._rb_manual = QRadioButton("Ввести имя вручную:")
        btn_group.addButton(self._rb_manual)
        layout.addWidget(self._rb_manual)

        manual_row = QHBoxLayout()
        self._name_edit = QLineEdit()
        self._name_edit.setPlaceholderText("Новое имя актёра")
        self._name_edit.setEnabled(False)
        self._rb_manual.toggled.connect(self._name_edit.setEnabled)
        manual_row.addSpacing(20)
        manual_row.addWidget(self._name_edit)
        layout.addLayout(manual_row)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._btn_group = btn_group

    def _on_accept(self) -> None:
        checked = self._btn_group.checkedButton()
        if checked is self._rb_merge:
            self.chosen_api_actor_id = self._api_actor_id
            self.new_name = ""
        elif checked in self._alias_buttons:
            self.chosen_api_actor_id = None
            self.new_name = checked.property("alias")
        elif checked is self._rb_manual:
            self.chosen_api_actor_id = None
            self.new_name = self._name_edit.text().strip()
            if not self.new_name:
                return  # don't accept with empty name
        self.accept()
