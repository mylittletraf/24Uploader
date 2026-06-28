from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QImageReader, QMouseEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QVBoxLayout,
    QWidget,
)

# Largest on-screen size for the crop area; the source image is scaled to fit
# inside this box (keeping its ratio) for display only — the returned crop box
# is always in original-image pixel coordinates.
_MAX_DISPLAY_W = 900
_MAX_DISPLAY_H = 620
_HANDLE = 9          # half-size of a corner handle, in display pixels
_MIN_CROP = 24       # minimum crop size, in display pixels


class _CropArea(QWidget):
    """Image with a draggable / corner-resizable crop rectangle.

    The crop rectangle can be locked to a fixed aspect ratio (width / height).
    All internal geometry is in *display* coordinates; convert with `crop_box()`.
    """

    def __init__(self, pixmap: QPixmap, aspect: float | None, parent=None) -> None:
        super().__init__(parent)
        self._orig = pixmap
        self._aspect = aspect  # display width / height, or None for free-form

        self._scaled = pixmap.scaled(
            _MAX_DISPLAY_W, _MAX_DISPLAY_H,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._scale = (
            self._scaled.width() / pixmap.width() if pixmap.width() else 1.0
        )
        self.setFixedSize(self._scaled.size())
        self.setMouseTracking(True)

        self._img = QRectF(0, 0, self._scaled.width(), self._scaled.height())
        self._crop = self._initial_crop()
        self._mode: str | None = None        # "move" | "tl"|"tr"|"bl"|"br"
        self._press_pos = QPointF()
        self._press_crop = QRectF()

    # ----- geometry helpers ------------------------------------------------
    def _initial_crop(self) -> QRectF:
        """Largest centered rect of the target aspect that fits the image."""
        iw, ih = self._img.width(), self._img.height()
        if self._aspect is None:
            return QRectF(self._img)
        w, h = iw, iw / self._aspect
        if h > ih:
            h, w = ih, ih * self._aspect
        return QRectF((iw - w) / 2, (ih - h) / 2, w, h)

    def _corner_at(self, p: QPointF) -> str | None:
        corners = {
            "tl": self._crop.topLeft(),
            "tr": self._crop.topRight(),
            "bl": self._crop.bottomLeft(),
            "br": self._crop.bottomRight(),
        }
        for name, c in corners.items():
            if abs(p.x() - c.x()) <= _HANDLE + 2 and abs(p.y() - c.y()) <= _HANDLE + 2:
                return name
        return None

    def _clamp_move(self, rect: QRectF) -> QRectF:
        if rect.left() < self._img.left():
            rect.moveLeft(self._img.left())
        if rect.top() < self._img.top():
            rect.moveTop(self._img.top())
        if rect.right() > self._img.right():
            rect.moveRight(self._img.right())
        if rect.bottom() > self._img.bottom():
            rect.moveBottom(self._img.bottom())
        return rect

    def _resize_from(self, corner: str, p: QPointF) -> None:
        """Resize the crop, anchoring the corner opposite to the dragged one."""
        anchor = {
            "tl": self._crop.bottomRight(),
            "tr": self._crop.bottomLeft(),
            "bl": self._crop.topRight(),
            "br": self._crop.topLeft(),
        }[corner]

        p = QPointF(
            min(max(p.x(), self._img.left()), self._img.right()),
            min(max(p.y(), self._img.top()), self._img.bottom()),
        )
        dx, dy = p.x() - anchor.x(), p.y() - anchor.y()
        sx = 1 if dx >= 0 else -1
        sy = 1 if dy >= 0 else -1
        w, h = abs(dx), abs(dy)

        # available room toward the drag direction (stay inside the image)
        max_w = (self._img.right() - anchor.x()) if sx > 0 else (anchor.x() - self._img.left())
        max_h = (self._img.bottom() - anchor.y()) if sy > 0 else (anchor.y() - self._img.top())

        if self._aspect is not None:
            # honor aspect, then shrink to whichever axis runs out of room first
            h = w / self._aspect
            if w > max_w:
                w, h = max_w, max_w / self._aspect
            if h > max_h:
                h, w = max_h, max_h * self._aspect
            if w > max_w:
                w, h = max_w, max_w / self._aspect
            if w < _MIN_CROP or h < _MIN_CROP:
                w = max(_MIN_CROP, _MIN_CROP * self._aspect)
                h = w / self._aspect
        else:
            w = max(_MIN_CROP, min(w, max_w))
            h = max(_MIN_CROP, min(h, max_h))

        x = anchor.x() if sx > 0 else anchor.x() - w
        y = anchor.y() if sy > 0 else anchor.y() - h
        self._crop = QRectF(x, y, w, h)

    # ----- events ----------------------------------------------------------
    def mousePressEvent(self, e: QMouseEvent) -> None:
        p = e.position()
        corner = self._corner_at(p)
        if corner:
            self._mode = corner
        elif self._crop.contains(p):
            self._mode = "move"
        else:
            self._mode = None
        self._press_pos = p
        self._press_crop = QRectF(self._crop)

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        p = e.position()
        if self._mode is None:
            corner = self._corner_at(p)
            if corner in ("tl", "br"):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif corner in ("tr", "bl"):
                self.setCursor(Qt.CursorShape.SizeBDiagCursor)
            elif self._crop.contains(p):
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            return

        if self._mode == "move":
            delta = p - self._press_pos
            moved = QRectF(self._press_crop)
            moved.translate(delta.x(), delta.y())
            self._crop = self._clamp_move(moved)
        else:
            self._resize_from(self._mode, p)
        self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        self._mode = None

    def paintEvent(self, _e) -> None:
        qp = QPainter(self)
        qp.setRenderHint(QPainter.RenderHint.Antialiasing)
        qp.fillRect(self.rect(), QColor(20, 20, 20))
        qp.drawPixmap(0, 0, self._scaled)

        # dim everything outside the crop rectangle
        dim = QColor(0, 0, 0, 130)
        c = self._crop
        qp.fillRect(QRectF(0, 0, self.width(), c.top()), dim)
        qp.fillRect(QRectF(0, c.bottom(), self.width(), self.height() - c.bottom()), dim)
        qp.fillRect(QRectF(0, c.top(), c.left(), c.height()), dim)
        qp.fillRect(QRectF(c.right(), c.top(), self.width() - c.right(), c.height()), dim)

        qp.setPen(QPen(QColor(255, 255, 255), 1.5))
        qp.setBrush(Qt.BrushStyle.NoBrush)
        qp.drawRect(c)

        # rule-of-thirds guides
        qp.setPen(QPen(QColor(255, 255, 255, 90), 0.8))
        for i in (1, 2):
            x = c.left() + c.width() * i / 3
            y = c.top() + c.height() * i / 3
            qp.drawLine(QPointF(x, c.top()), QPointF(x, c.bottom()))
            qp.drawLine(QPointF(c.left(), y), QPointF(c.right(), y))

        qp.setPen(QPen(QColor(255, 255, 255), 1))
        qp.setBrush(QBrush(QColor(255, 255, 255)))
        for corner in (c.topLeft(), c.topRight(), c.bottomLeft(), c.bottomRight()):
            qp.drawRect(QRectF(corner.x() - _HANDLE, corner.y() - _HANDLE,
                               _HANDLE * 2, _HANDLE * 2))

    # ----- result ----------------------------------------------------------
    def crop_box(self) -> tuple[int, int, int, int]:
        """Return (left, top, right, bottom) in original-image pixel coordinates."""
        s = self._scale or 1.0
        left = round(self._crop.left() / s)
        top = round(self._crop.top() / s)
        right = round(self._crop.right() / s)
        bottom = round(self._crop.bottom() / s)
        ow, oh = self._orig.width(), self._orig.height()
        left = max(0, min(left, ow - 1))
        top = max(0, min(top, oh - 1))
        right = max(left + 1, min(right, ow))
        bottom = max(top + 1, min(bottom, oh))
        return left, top, right, bottom


class CropDialog(QDialog):
    """Modal dialog: pick the crop region of `image_path`.

    `aspect` is width/height; pass None for a free-form crop. The crop box is
    available via `crop_box()` after the dialog is accepted.
    """

    def __init__(self, image_path: str, aspect: float | None = None,
                 title: str = "Обрезка изображения", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)

        reader = QImageReader(image_path)
        reader.setAutoTransform(True)  # respect EXIF orientation
        pixmap = QPixmap.fromImage(reader.read())

        layout = QVBoxLayout(self)
        hint = QLabel(
            "Перетащите рамку, тяните за углы. "
            + ("Соотношение сторон зафиксировано." if aspect else "Свободная обрезка.")
        )
        hint.setStyleSheet("color: #aaa;")
        layout.addWidget(hint)

        self._area: _CropArea | None = None
        if pixmap.isNull():
            layout.addWidget(QLabel(f"Не удалось открыть изображение:\n{image_path}"))
        else:
            self._area = _CropArea(pixmap, aspect)
            layout.addWidget(self._area, alignment=Qt.AlignmentFlag.AlignCenter)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        if self._area is None:
            buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        layout.addWidget(buttons)

    def crop_box(self) -> tuple[int, int, int, int] | None:
        return self._area.crop_box() if self._area else None
