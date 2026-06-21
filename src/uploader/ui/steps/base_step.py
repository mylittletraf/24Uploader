from __future__ import annotations

from abc import abstractmethod

from PySide6.QtWidgets import QWidget


class WizardStep(QWidget):
    @abstractmethod
    def is_complete(self) -> bool:
        """Return True when the step has all required data filled in."""
        ...

    def on_enter(self) -> None:
        """Called when the wizard navigates to this step."""

    def on_leave(self) -> None:
        """Called when the wizard navigates away from this step."""
