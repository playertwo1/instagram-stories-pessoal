"""Canvas de prévia 9:16 para o diálogo de enquadramento."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from stories_app.framing import compute_crop_rect
from stories_app.ui.theme import PALETTE


class FramingPreviewWidget(QWidget):
    """Canvas de prévia 9:16 que desenha Encaixar ou Preencher com limites de recorte."""

    def __init__(
        self,
        pixmap: QPixmap | None,
        src_w: int,
        src_h: int,
        *,
        preview_error: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._pixmap = pixmap
        self._preview_error = (preview_error or "").strip() or None
        self._src_w = max(1, src_w)
        self._src_h = max(1, src_h)
        self._mode = "fit"
        self._offset = 0.0
        self._loading = False
        self.setMinimumSize(216, 384)
        self.setAccessibleName("Prévia de enquadramento 9 por 16")

    def has_pixmap(self) -> bool:
        return bool(self._pixmap and not self._pixmap.isNull())

    def set_framing(self, mode: str, offset: float) -> None:
        self._mode = mode
        self._offset = max(-1.0, min(1.0, float(offset)))
        self.update()

    def set_preview(self, pixmap: QPixmap | None, error: str | None = None) -> None:
        self._pixmap = pixmap
        self._preview_error = (error or "").strip() or None
        self._loading = False
        self.update()

    def set_loading(self, loading: bool) -> None:
        self._loading = bool(loading)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        w, h = self.width(), self.height()
        target_ratio = 9 / 16
        src_ratio = self._src_w / self._src_h
        margin = (
            56
            if (self._mode == "fill" and src_ratio > target_ratio and w >= 200)
            else 16
        )
        avail_w = max(72, w - margin)
        avail_h = max(128, h - 16)
        if avail_w / avail_h > target_ratio:
            frame_h = avail_h
            frame_w = int(frame_h * target_ratio)
        else:
            frame_w = avail_w
            frame_h = int(frame_w / target_ratio)
        fx = (w - frame_w) / 2
        fy = (h - frame_h) / 2
        frame_rect = QRectF(fx, fy, frame_w, frame_h)

        p.fillRect(self.rect(), QColor(PALETTE["bg"]))
        p.setBrush(QColor(PALETTE["preview_canvas"]))
        p.setPen(QPen(QColor(PALETTE["border"]), 2))
        p.drawRoundedRect(frame_rect, 10, 10)

        if self._loading:
            p.setPen(QColor(PALETTE["text_secondary"]))
            p.drawText(
                frame_rect.adjusted(10, 10, -10, -10),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                "Recarregando prévia…",
            )
        elif self._pixmap and not self._pixmap.isNull():
            if self._mode == "fit":
                p.save()
                p.setClipRect(frame_rect.adjusted(2, 2, -2, -2))
                if src_ratio > target_ratio:
                    draw_w = float(frame_w)
                    draw_h = draw_w / src_ratio
                else:
                    draw_h = float(frame_h)
                    draw_w = draw_h * src_ratio
                dx = fx + (frame_w - draw_w) / 2
                dy = fy + (frame_h - draw_h) / 2
                p.drawPixmap(
                    QRectF(dx, dy, draw_w, draw_h),
                    self._pixmap,
                    QRectF(self._pixmap.rect()),
                )
                p.restore()
            else:
                info = compute_crop_rect(self._src_w, self._src_h, "fill", self._offset)
                if src_ratio > target_ratio:
                    draw_h = float(frame_h)
                    draw_w = draw_h * src_ratio
                    dx = fx - info["crop_x"] * draw_w
                    dy = fy
                else:
                    draw_w = float(frame_w)
                    draw_h = draw_w / src_ratio
                    dx = fx
                    dy = fy - info["crop_y"] * draw_h
                full_rect = QRectF(dx, dy, draw_w, draw_h)
                p.save()
                p.setClipRect(self.rect().adjusted(4, 4, -4, -4))
                p.setOpacity(0.28)
                p.drawPixmap(full_rect, self._pixmap, QRectF(self._pixmap.rect()))
                p.restore()
                p.save()
                p.setClipRect(frame_rect.adjusted(2, 2, -2, -2))
                p.drawPixmap(full_rect, self._pixmap, QRectF(self._pixmap.rect()))
                p.restore()
        else:
            p.setPen(
                QColor(
                    PALETTE["attention"]
                    if self._preview_error
                    else PALETTE["text_secondary"]
                )
            )
            msg = self._preview_error or "Prévia local\nindisponível"
            p.drawText(
                frame_rect.adjusted(10, 10, -10, -10),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                msg,
            )

        border_color = (
            PALETTE["primary"]
            if (self.has_pixmap() or self._loading)
            else PALETTE["attention"]
        )
        pen = QPen(QColor(border_color), 2, Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(frame_rect.adjusted(1, 1, -1, -1), 10, 10)
        p.end()
