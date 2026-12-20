"""Componentes reutilizáveis, diálogos de confirmação, recuperação e prévia 9:16."""
from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QDate, QObject, QRectF, Qt, QThread, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QDateEdit,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from stories_app.engine import compute_next_scheduled_run
from stories_app.framing import FramedCopyResult, compute_crop_rect, render_framed_copy
from stories_app.ui.theme import PALETTE

_TRAY_ICON_CACHE: dict[str, QIcon] = {}


def clear_tray_icon_cache() -> None:
    """Limpa o cache em memória de ícones da bandeja."""
    _TRAY_ICON_CACHE.clear()


def create_tray_icon(state: str = 'ready') -> QIcon:
    """Desenha ícone vetorial de bandeja sem depender de arquivos externos (em cache por estado)."""
    cached = _TRAY_ICON_CACHE.get(state)
    if cached is not None:
        return cached
    color_map = {
        'ready': PALETTE['success'],
        'paused': PALETTE['paused'],
        'needs_attention': PALETTE['attention'],
        'no_videos': PALETTE['text_secondary'],
        'offline': PALETTE['text_muted'],
        'publishing': PALETTE['scheduled'],
    }
    accent = QColor(color_map.get(state, PALETTE['primary']))
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(PALETTE['surface']))
    p.setPen(QPen(accent, 4))
    p.drawRoundedRect(4, 4, 56, 56, 16, 16)
    # Moldura interna vertical 9:16 estilizada
    p.setBrush(QColor(PALETTE['surface_alt']))
    p.setPen(QPen(QColor(PALETTE['text']), 2.5))
    p.drawRoundedRect(20, 13, 24, 38, 5, 5)
    # Indicador de estado no canto
    p.setBrush(accent)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(42, 42, 14, 14)
    p.end()
    icon = QIcon(pm)
    _TRAY_ICON_CACHE[state] = icon
    return icon


def update_badge(lbl: QLabel, text: str, fg: str, bg: str) -> None:
    lbl.setText(text)
    lbl.setStyleSheet(
        f'background-color: {bg}; color: {fg}; border-radius: 11px; '
        'padding: 4px 12px; font-weight: 600; font-size: 9pt;'
    )


def make_badge(text: str, fg: str, bg: str) -> QLabel:
    lbl = QLabel()
    update_badge(lbl, text, fg, bg)
    return lbl


class AsyncProgressBar(QFrame):
    """Barra de progresso indeterminada reutilizável com mensagem e cancelamento opcional."""

    canceled = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName('CardAlt')
        self._on_cancel: Callable[[], None] | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(10)
        self.lbl_status = QLabel('')
        self.lbl_status.setObjectName('Muted')
        self.lbl_status.setWordWrap(True)
        self.btn_cancel = QPushButton('Cancelar')
        self.btn_cancel.setAccessibleName('Cancelar operação em andamento')
        self.btn_cancel.setVisible(False)
        top.addWidget(self.lbl_status, 1)
        top.addWidget(self.btn_cancel)
        lay.addLayout(top)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        lay.addWidget(self.progress)

        self.btn_cancel.clicked.connect(self._handle_cancel)
        self.setVisible(False)

    def start(
        self,
        message: str = 'Processando…',
        *,
        cancellable: bool = False,
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        self._on_cancel = on_cancel
        self.lbl_status.setText(message)
        self.progress.setRange(0, 0)
        show_cancel = bool(cancellable or on_cancel is not None)
        self.btn_cancel.setVisible(show_cancel)
        self.btn_cancel.setEnabled(True)
        self.setVisible(True)

    def set_canceling(self, message: str = 'Cancelando…') -> None:
        self.lbl_status.setText(message)
        self.btn_cancel.setEnabled(False)

    def stop(self) -> None:
        self._on_cancel = None
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.btn_cancel.setVisible(False)
        self.btn_cancel.setEnabled(True)
        self.lbl_status.setText('')
        self.setVisible(False)

    def _handle_cancel(self) -> None:
        cb = self._on_cancel
        self.canceled.emit()
        if cb is not None:
            cb()


class ActionBanner(QFrame):
    """Faixa inline de aviso, erro recuperável ou confirmação com botão de ação opcional."""

    dismissed = Signal()

    def __init__(self, parent: QWidget | None = None, *, dismissible: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName('CardAlt')
        self._on_action: Callable[[], object] | None = None
        self._dismissible = dismissible

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(12)

        self.lbl_message = QLabel('')
        self.lbl_message.setWordWrap(True)
        self.lbl_message.setStyleSheet(f'color: {PALETTE["attention"]}; font-weight: 600;')
        self.btn_action = QPushButton('')
        self.btn_action.setObjectName('PrimaryButton')
        self.btn_action.setVisible(False)
        self.btn_dismiss = QPushButton('✕')
        self.btn_dismiss.setAccessibleName('Fechar aviso')
        self.btn_dismiss.setFixedSize(28, 28)
        self.btn_dismiss.setStyleSheet(
            f'QPushButton {{ background: transparent; color: {PALETTE["text_secondary"]}; '
            'border: none; padding: 0px; font-weight: 600; }'
            f'QPushButton:hover {{ color: {PALETTE["text"]}; }}'
        )
        self.btn_dismiss.setVisible(False)

        lay.addWidget(self.lbl_message, 1)
        lay.addWidget(self.btn_action)
        lay.addWidget(self.btn_dismiss)

        self.btn_action.clicked.connect(self._handle_action)
        self.btn_dismiss.clicked.connect(self._handle_dismiss)
        self.setVisible(False)

    def show_message(
        self,
        text: str,
        *,
        tone: str = 'attention',
        action_text: str | None = None,
        on_action: Callable[[], object] | None = None,
    ) -> None:
        color_map = {
            'attention': PALETTE['attention'],
            'success': PALETTE['success'],
            'info': PALETTE['primary'],
        }
        fg = color_map.get(tone, PALETTE['attention'])
        if tone == 'success':
            self.setStyleSheet(
                f'QFrame#CardAlt {{ background-color: {PALETTE["success_bg"]}; '
                f'border: 1px solid {PALETTE["success"]}; border-radius: 10px; }}'
            )
        else:
            self.setStyleSheet('')
        self.lbl_message.setStyleSheet(f'color: {fg}; font-weight: 600;')
        self.lbl_message.setText(text)
        self._on_action = on_action
        if action_text and on_action is not None:
            self.btn_action.setText(action_text)
            self.btn_action.setVisible(True)
        else:
            self.btn_action.setVisible(False)
        self.btn_dismiss.setVisible(self._dismissible)
        self.setVisible(True)

    def hide_banner(self) -> None:
        self._on_action = None
        self.lbl_message.setText('')
        self.btn_action.setVisible(False)
        self.btn_dismiss.setVisible(False)
        self.setStyleSheet('')
        self.setVisible(False)

    def _handle_action(self) -> None:
        if self._on_action is not None:
            self._on_action()

    def _handle_dismiss(self) -> None:
        self.hide_banner()
        self.dismissed.emit()


class TechnicalDetailsDisclosure(QWidget):
    """Bloco colapsado por padrão para detalhes técnicos sob demanda."""

    def __init__(
        self,
        details: str | list[str],
        *,
        title: str = 'Detalhes técnicos',
        align_right: bool = False,
        accessible_name: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        text = '\n'.join(line for line in details if line) if isinstance(details, list) else str(details).strip()
        self._details_text = text

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        if align_right:
            hdr.addStretch(1)
        self.btn_toggle = QPushButton(f'{self._title} ▸')
        self.btn_toggle.setCheckable(True)
        self.btn_toggle.setChecked(False)
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.setAccessibleName(accessible_name or self._title)
        self.btn_toggle.setStyleSheet(
            f'QPushButton {{ background: transparent; color: {PALETTE["text_secondary"]}; '
            'border: 2px solid transparent; border-radius: 6px; padding: 2px 6px; '
            'font-size: 9pt; font-weight: 600; text-align: left; }'
            f'QPushButton:hover {{ color: {PALETTE["text"]}; background-color: {PALETTE["surface_hover"]}; }}'
            f'QPushButton:focus {{ border: 2px solid {PALETTE["primary"]}; }}'
        )
        hdr.addWidget(self.btn_toggle)
        if not align_right:
            hdr.addStretch(1)
        lay.addLayout(hdr)

        self.content_box = QFrame()
        self.content_box.setStyleSheet(
            f'QFrame {{ background-color: {PALETTE["surface_alt"]}; '
            f'border: 1px solid {PALETTE["border"]}; border-radius: 8px; }}'
        )
        box_lay = QVBoxLayout(self.content_box)
        box_lay.setContentsMargins(10, 8, 10, 8)
        box_lay.setSpacing(2)

        self.lbl_details = QLabel(text)
        self.lbl_details.setObjectName('Subtle')
        self.lbl_details.setWordWrap(True)
        self.lbl_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_details.setStyleSheet(f'background: transparent; border: none; color: {PALETTE["text_secondary"]}; font-size: 9pt;')
        box_lay.addWidget(self.lbl_details)

        self.content_box.setVisible(False)
        lay.addWidget(self.content_box)

        self.btn_toggle.toggled.connect(self._on_toggled)

    def _on_toggled(self, expanded: bool) -> None:
        self.content_box.setVisible(expanded)
        self.btn_toggle.setText(f'{self._title} ▾' if expanded else f'{self._title} ▸')

    def is_expanded(self) -> bool:
        return self.btn_toggle.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        self.btn_toggle.setChecked(expanded)

    def details_text(self) -> str:
        return self._details_text


class EmptyStateCard(QFrame):
    """Cartão neutro de estado vazio com explicação e ações diretas de recuperação."""

    def __init__(
        self,
        title: str,
        description: str,
        actions: list[tuple[str, Callable[[], None], bool]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName('CardAlt')
        self.buttons: list[QPushButton] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        self.lbl_title = QLabel(title)
        self.lbl_title.setStyleSheet(f'font-weight: 700; color: {PALETTE["text"]};')
        self.lbl_title.setWordWrap(True)
        lay.addWidget(self.lbl_title)

        self.lbl_description = QLabel(description)
        self.lbl_description.setObjectName('Muted')
        self.lbl_description.setWordWrap(True)
        lay.addWidget(self.lbl_description)

        if actions:
            btn_row = QHBoxLayout()
            btn_row.setSpacing(8)
            for label, callback, is_primary in actions:
                btn = QPushButton(label)
                if is_primary:
                    btn.setObjectName('PrimaryButton')
                btn.clicked.connect(lambda _=False, cb=callback: cb())
                btn_row.addWidget(btn)
                self.buttons.append(btn)
            btn_row.addStretch(1)
            lay.addLayout(btn_row)

    def set_content(self, title: str, description: str) -> None:
        self.lbl_title.setText(title)
        self.lbl_description.setText(description)


class FramingPreviewWidget(QWidget):
    """Canvas de prévia 9:16 que desenha Encaixar ou Preencher com limites de recorte."""

    def __init__(self, pixmap: QPixmap | None, src_w: int, src_h: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pixmap = pixmap
        self._src_w = max(1, src_w)
        self._src_h = max(1, src_h)
        self._mode = 'fit'
        self._offset = 0.0
        self.setMinimumSize(216, 384)
        self.setAccessibleName('Prévia de enquadramento 9 por 16')

    def set_framing(self, mode: str, offset: float) -> None:
        self._mode = mode
        self._offset = max(-1.0, min(1.0, float(offset)))
        self.update()

    def set_pixmap(self, pixmap: QPixmap | None, src_w: int | None = None, src_h: int | None = None) -> None:
        self._pixmap = pixmap
        if src_w and src_h:
            self._src_w = src_w
            self._src_h = src_h
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        w, h = self.width(), self.height()
        target_ratio = 9 / 16
        src_ratio = self._src_w / self._src_h
        margin = 56 if (self._mode == 'fill' and src_ratio > target_ratio and w >= 200) else 16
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

        p.fillRect(self.rect(), QColor(PALETTE['bg']))
        p.setBrush(QColor(PALETTE['preview_canvas']))
        p.setPen(QPen(QColor(PALETTE['border']), 2))
        p.drawRoundedRect(frame_rect, 10, 10)

        if self._pixmap and not self._pixmap.isNull():
            if self._mode == 'fit':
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
                p.drawPixmap(QRectF(dx, dy, draw_w, draw_h), self._pixmap, QRectF(self._pixmap.rect()))
                p.restore()
            else:
                info = compute_crop_rect(self._src_w, self._src_h, 'fill', self._offset)
                if src_ratio > target_ratio:
                    draw_h = float(frame_h)
                    draw_w = draw_h * src_ratio
                    dx = fx - info['crop_x'] * draw_w
                    dy = fy
                else:
                    draw_w = float(frame_w)
                    draw_h = draw_w / src_ratio
                    dx = fx
                    dy = fy - info['crop_y'] * draw_h
                full_rect = QRectF(dx, dy, draw_w, draw_h)
                # Desenha a área que será cortada fora do quadro 9:16 com opacidade reduzida.
                p.save()
                p.setClipRect(self.rect().adjusted(4, 4, -4, -4))
                p.setOpacity(0.28)
                p.drawPixmap(full_rect, self._pixmap, QRectF(self._pixmap.rect()))
                p.restore()
                # Desenha o recorte ativo 9:16 dentro dos limites do Story.
                p.save()
                p.setClipRect(frame_rect.adjusted(2, 2, -2, -2))
                p.drawPixmap(full_rect, self._pixmap, QRectF(self._pixmap.rect()))
                p.restore()
        else:
            p.setPen(QColor(PALETTE['text_secondary']))
            p.drawText(frame_rect, Qt.AlignmentFlag.AlignCenter, 'Prévia local\n9:16')

        # Moldura destacando o limite 9:16 do Story
        pen = QPen(QColor(PALETTE['primary']), 2, Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(frame_rect.adjusted(1, 1, -1, -1), 10, 10)
        p.end()


class _RenderWorker(QThread):
    progress_changed = Signal(int)
    render_done = Signal(object)
    render_failed = Signal(str)

    def __init__(
        self,
        source_path: Path,
        mode: str,
        offset: float,
        original_sha256: str,
        out_dir: Path | None,
        cancel_event: threading.Event,
    ) -> None:
        super().__init__()
        self.source_path = source_path
        self.mode = mode
        self.offset = offset
        self.original_sha256 = original_sha256
        self.out_dir = out_dir
        self.cancel_event = cancel_event

    def run(self) -> None:
        try:
            res = render_framed_copy(
                self.source_path,
                self.mode,
                self.offset,
                out_dir=self.out_dir,
                original_sha256=self.original_sha256,
                progress_cb=self.progress_changed.emit,
                cancel_event=self.cancel_event,
            )
            self.render_done.emit(res)
        except Exception as exc:  # noqa: BLE001  # UI boundary: surface framing render error without crashing thread
            self.render_failed.emit(str(exc))


class FramingDialog(QDialog):
    """Diálogo V2 para enquadramento 9:16 com geração de cópia local (nunca publica)."""

    def __init__(
        self,
        source_path: Path,
        filename: str,
        original_sha256: str,
        media_check: dict,
        thumb_pixmap: QPixmap | None,
        *,
        out_dir: Path | None = None,
        open_video_fn: Callable[[Path], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle('Ajustar para Story (9:16)')
        self.setMinimumSize(720, 520)
        self.source_path = source_path
        self.original_sha256 = original_sha256
        self.out_dir = out_dir
        self.open_video_fn = open_video_fn
        self.result_copy: FramedCopyResult | None = None
        self._cancel_event: threading.Event | None = None
        self._worker: _RenderWorker | None = None

        root = QHBoxLayout(self)
        root.setSpacing(18)

        self.preview = FramingPreviewWidget(
            thumb_pixmap,
            int(media_check.get('width') or 16),
            int(media_check.get('height') or 9),
        )
        root.addWidget(self.preview, 0)

        self.right_scroll = QScrollArea()
        self.right_scroll.setWidgetResizable(True)
        self.right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_container = QWidget()
        right = QVBoxLayout(right_container)
        right.setContentsMargins(0, 0, 4, 0)
        right.setSpacing(10)
        title = QLabel('Ajustar para Story')
        title.setObjectName('SectionTitle')
        right.addWidget(title)

        sub = QLabel(f'{filename} · original {media_check.get("orientation", "")} ({media_check.get("width", 0)}×{media_check.get("height", 0)})')
        sub.setObjectName('Muted')
        sub.setWordWrap(True)
        sub.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        right.addWidget(sub)

        mode_col = QVBoxLayout()
        mode_col.setSpacing(6)
        self.rb_fit = QRadioButton('Encaixar (vídeo inteiro)')
        self.rb_fill = QRadioButton('Preencher (cortar bordas)')
        self.rb_fit.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.rb_fit)
        grp.addButton(self.rb_fill)
        mode_col.addWidget(self.rb_fit)
        mode_col.addWidget(self.rb_fill)
        right.addLayout(mode_col)

        self.offset_label = QLabel('Posição do recorte: centralizado')
        self.offset_label.setObjectName('Muted')
        self.offset_label.setWordWrap(True)
        right.addWidget(self.offset_label)

        self.offset_slider = QSlider(Qt.Orientation.Horizontal)
        self.offset_slider.setRange(-100, 100)
        self.offset_slider.setValue(0)
        self.offset_slider.setEnabled(False)
        self.offset_slider.setAccessibleName('Posição do recorte 9 por 16')
        right.addWidget(self.offset_slider)

        note = QLabel('O arquivo original não será alterado. Gerar a cópia local não publica.')
        note.setStyleSheet(f'color: {PALETTE["success"]};')
        note.setWordWrap(True)
        right.addWidget(note)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        right.addWidget(self.progress)

        self.status_label = QLabel('')
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName('Muted')
        right.addWidget(self.status_label)

        right.addStretch(1)

        btn_row1 = QHBoxLayout()
        self.btn_render = QPushButton('Gerar cópia local')
        self.btn_render.setObjectName('PrimaryButton')
        self.btn_cancel_render = QPushButton('Cancelar')
        self.btn_cancel_render.setVisible(False)
        self.btn_preview_copy = QPushButton('Ver cópia')
        self.btn_preview_copy.setVisible(False)
        btn_row1.addWidget(self.btn_render)
        btn_row1.addWidget(self.btn_cancel_render)
        btn_row1.addWidget(self.btn_preview_copy)
        btn_row1.addStretch(1)
        right.addLayout(btn_row1)

        btn_row2 = QHBoxLayout()
        self.btn_apply = QPushButton('Usar cópia na prévia')
        self.btn_apply.setEnabled(False)
        self.btn_close = QPushButton('Fechar')
        btn_row2.addStretch(1)
        btn_row2.addWidget(self.btn_apply)
        btn_row2.addWidget(self.btn_close)
        right.addLayout(btn_row2)
        self.right_scroll.setWidget(right_container)
        root.addWidget(self.right_scroll, 1)

        self.rb_fit.toggled.connect(self._on_controls_changed)
        self.rb_fill.toggled.connect(self._on_controls_changed)
        self.offset_slider.valueChanged.connect(self._on_controls_changed)
        self.btn_render.clicked.connect(self._start_render)
        self.btn_cancel_render.clicked.connect(self._cancel_render)
        self.btn_preview_copy.clicked.connect(self._open_copy)
        self.btn_apply.clicked.connect(self.accept)
        self.btn_close.clicked.connect(self.reject)

    def _current_mode(self) -> str:
        return 'fill' if self.rb_fill.isChecked() else 'fit'

    def _current_offset(self) -> float:
        return self.offset_slider.value() / 100.0

    def _reset_status_style(self) -> None:
        self.status_label.setStyleSheet('')

    def _set_primary_action(self, apply_ready: bool) -> None:
        self.btn_render.setObjectName('' if apply_ready else 'PrimaryButton')
        self.btn_apply.setObjectName('PrimaryButton' if apply_ready else '')
        for btn in (self.btn_render, self.btn_apply):
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _set_controls_locked(self, locked: bool) -> None:
        self.rb_fit.setEnabled(not locked)
        self.rb_fill.setEnabled(not locked)
        self.offset_slider.setEnabled((not locked) and self._current_mode() == 'fill')
        self.btn_preview_copy.setEnabled(not locked)

    def _on_controls_changed(self) -> None:
        mode = self._current_mode()
        offset = self._current_offset()
        self.offset_slider.setEnabled(mode == 'fill')
        if mode == 'fit':
            self.offset_label.setText('Encaixar mantém o vídeo inteiro com fundo discreto.')
        else:
            self.offset_label.setText(f'Posição do recorte: {int(offset * 100):+d}%')
        self.preview.set_framing(mode, offset)
        self._reset_status_style()
        # Qualquer troca de modo/posição invalida uma cópia gerada antes.
        if self.result_copy is not None:
            self.result_copy = None
            self.btn_apply.setEnabled(False)
            self._set_primary_action(False)
            self.btn_preview_copy.setVisible(False)
            self.status_label.setStyleSheet('')
            self.status_label.setText('Ajuste alterado; gere uma nova cópia local para confirmar.')
        elif self.status_label.styleSheet():
            self.status_label.setStyleSheet('')

    def _start_render(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self._cancel_event = threading.Event()
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self._set_controls_locked(True)
        self.btn_render.setEnabled(False)
        self.btn_apply.setEnabled(False)
        self._set_primary_action(False)
        self.btn_cancel_render.setEnabled(True)
        self.btn_cancel_render.setVisible(True)
        self._reset_status_style()
        self.status_label.setText('Preparando cópia local 1080×1920…')
        self._worker = _RenderWorker(
            self.source_path,
            self._current_mode(),
            self._current_offset(),
            self.original_sha256,
            self.out_dir,
            self._cancel_event,
        )
        self._worker.progress_changed.connect(self.progress.setValue)
        self._worker.render_done.connect(self._on_render_done)
        self._worker.render_failed.connect(self._on_render_failed)
        self._worker.start()

    def _cancel_render(self) -> None:
        self.btn_cancel_render.setEnabled(False)
        self.progress.setVisible(False)
        self._reset_status_style()
        if self._cancel_event is not None:
            self._cancel_event.set()
            self.status_label.setText('Cancelando preparação…')

    def _finish_worker(self) -> None:
        worker = self._worker
        if worker is None:
            return
        if worker.isRunning() and worker is not QThread.currentThread():
            worker.wait(3000)
        if not worker.isRunning():
            self._worker = None

    def _on_render_done(self, res: FramedCopyResult) -> None:
        self._finish_worker()
        self.result_copy = res
        self.progress.setValue(100)
        self._set_controls_locked(False)
        self.btn_render.setEnabled(True)
        self.btn_cancel_render.setVisible(False)
        self.btn_cancel_render.setEnabled(True)
        self.btn_apply.setEnabled(True)
        self._set_primary_action(True)
        self.btn_preview_copy.setVisible(self.open_video_fn is not None)
        audio_txt = 'com áudio' if res.has_audio else 'sem áudio'
        self.status_label.setText(
            f'Cópia local pronta ({res.width}×{res.height}, {res.duration:.1f}s, {audio_txt}).'
        )
        self.status_label.setStyleSheet(f'color: {PALETTE["success"]};')

    def _on_render_failed(self, message: str) -> None:
        self._finish_worker()
        self.result_copy = None
        self.progress.setVisible(False)
        self.progress.setValue(0)
        self._set_controls_locked(False)
        self.btn_render.setEnabled(True)
        self.btn_cancel_render.setVisible(False)
        self.btn_cancel_render.setEnabled(True)
        self.btn_preview_copy.setVisible(False)
        self.btn_apply.setEnabled(False)
        self._set_primary_action(False)
        self.status_label.setText(message)
        self.status_label.setStyleSheet(f'color: {PALETTE["danger"]};')

    def _open_copy(self) -> None:
        if self.result_copy and self.open_video_fn:
            self.open_video_fn(self.result_copy.copy_path)

    def _stop_worker(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
        self._finish_worker()

    def reject(self) -> None:
        self._stop_worker()
        super().reject()

    def closeEvent(self, event) -> None:
        self._stop_worker()
        super().closeEvent(event)


class ConfirmPublishDialog(QDialog):
    """Confirmação explícita vinculada ao vídeo, conta, rodada e eventual cópia V2."""

    def __init__(
        self,
        candidate: dict,
        thumb_pixmap: QPixmap | None,
        *,
        framed_copy: FramedCopyResult | None = None,
        pause_state: dict | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle('Confirmar publicação de Story')
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        title = QLabel('Confirmar envio manual')
        title.setObjectName('SectionTitle')
        layout.addWidget(title)

        card = QFrame()
        card.setObjectName('CardAlt')
        card_lay = QHBoxLayout(card)
        if thumb_pixmap and not thumb_pixmap.isNull():
            img = QLabel()
            img.setPixmap(thumb_pixmap.scaled(90, 160, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            card_lay.addWidget(img)
        info = QVBoxLayout()
        meta_texts = [
            f'Vídeo: {candidate["filename"]}',
            f'Conta de destino: @{candidate["account"]}',
            f'Posição: {candidate["position"]} de {candidate.get("total_in_cycle", "?")} · Rodada {candidate["cycle_id"]}',
        ]
        tech_lines = [
            f'SHA-256 original: {candidate["sha256"][:12]}…',
        ]
        if framed_copy is not None:
            mode_pt = 'Encaixar' if framed_copy.mode == 'fit' else 'Preencher'
            meta_texts.append(f'Enquadramento 9:16: {mode_pt}')
            tech_lines.append(f'Cópia local 9:16 ({mode_pt}): {framed_copy.copy_sha256[:12]}…')
        for text in meta_texts:
            lbl = QLabel(text)
            lbl.setWordWrap(True)
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            info.addWidget(lbl)
        card_lay.addLayout(info, 1)
        layout.addWidget(card)

        self.tech_details = TechnicalDetailsDisclosure(
            tech_lines,
            accessible_name='Detalhes técnicos da verificação do vídeo',
        )
        layout.addWidget(self.tech_details)

        self.pause_checkbox: QCheckBox | None = None
        if pause_state and pause_state.get('active'):
            warn = QLabel(
                f'O agendamento está pausado até {pause_state.get("pause_until_display")}. '
                'Publicar agora envia somente este vídeo e mantém a pausa ativa.'
            )
            warn.setWordWrap(True)
            warn.setStyleSheet(f'color: {PALETTE["attention"]};')
            layout.addWidget(warn)
            self.pause_checkbox = QCheckBox('Confirmo que o agendamento continuará pausado após este envio.')
            layout.addWidget(self.pause_checkbox)

        hint = QLabel('Cancelar não registra tentativa e não consome o vídeo.')
        hint.setObjectName('Muted')
        hint.setWordWrap(True)
        layout.addWidget(hint)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_cancel = QPushButton('Cancelar')
        self.btn_confirm = QPushButton('Confirmar e publicar')
        self.btn_confirm.setObjectName('PrimaryButton')
        if self.pause_checkbox is not None:
            self.btn_confirm.setEnabled(False)
            self.pause_checkbox.toggled.connect(self.btn_confirm.setEnabled)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_confirm)
        layout.addLayout(btns)

        self.btn_cancel.clicked.connect(self.reject)
        self.btn_confirm.clicked.connect(self.accept)


class PauseDialog(QDialog):
    """Diálogo V2 para pausar o agendamento até uma data de retorno."""

    def __init__(self, now_local: datetime, post_time: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle('Pausar agendamento')
        self.setMinimumWidth(400)
        self._now_local = now_local
        self._post_time = post_time

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        title = QLabel('Pausar publicações agendadas')
        title.setObjectName('SectionTitle')
        layout.addWidget(title)

        layout.addWidget(QLabel('Voltar a publicar a partir de (início do dia em Brasília):'))
        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat('dd/MM/yyyy')
        tomorrow = now_local.date() + timedelta(days=1)
        self.date_edit.setMinimumDate(QDate(tomorrow.year, tomorrow.month, tomorrow.day))
        self.date_edit.setDate(QDate(tomorrow.year, tomorrow.month, tomorrow.day))
        layout.addWidget(self.date_edit)

        self.preview_lbl = QLabel('')
        self.preview_lbl.setObjectName('Muted')
        layout.addWidget(self.preview_lbl)

        keep_lbl = QLabel('A fila mantém a mesma ordem; dias pulados não serão repostos em lote.')
        keep_lbl.setStyleSheet(f'color: {PALETTE["success"]};')
        keep_lbl.setWordWrap(True)
        layout.addWidget(keep_lbl)

        btns = QHBoxLayout()
        btns.addStretch(1)
        btn_cancel = QPushButton('Cancelar')
        btn_ok = QPushButton('Confirmar pausa')
        btn_ok.setObjectName('PrimaryButton')
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        layout.addLayout(btns)

        self.date_edit.dateChanged.connect(self._update_preview)
        btn_cancel.clicked.connect(self.reject)
        btn_ok.clicked.connect(self.accept)
        self._update_preview()

    def selected_iso_day(self) -> str:
        qd = self.date_edit.date()
        return date(qd.year(), qd.month(), qd.day()).isoformat()

    def _update_preview(self) -> None:
        next_dt = compute_next_scheduled_run(
            self._now_local,
            self._post_time,
            pause_until_day=self.selected_iso_day(),
        )
        self.preview_lbl.setText(f'Próximo disparo previsto: {next_dt.strftime("%d/%m/%Y às %H:%M")} (Brasília)')


class ResolveAttemptDialog(QDialog):
    """Diálogo dedicado de recuperação após resultado incerto (nunca resolve ao fechar)."""

    def __init__(self, attempt: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle('Conferir tentativa incerta')
        self.setMinimumWidth(460)
        self.chosen_resolution: str | None = None

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        badge = make_badge('NÃO FOI POSSÍVEL CONFIRMAR', PALETTE['attention'], PALETTE['attention_bg'])
        layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignLeft)

        info = QLabel(
            f'{attempt["filename"]}\n'
            f'Data: {attempt.get("local_day", "")} {attempt.get("started_hhmm") or ""} · Origem: {attempt.get("origin_label", "Legado")}'
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        guide = QLabel(
            'Confira na conta correta no aplicativo oficial do Instagram se este Story apareceu.\n'
            'Não tente publicar novamente enquanto houver dúvida. Fechar esta janela mantém o bloqueio.'
        )
        guide.setObjectName('Muted')
        guide.setWordWrap(True)
        layout.addWidget(guide)

        btns = QHBoxLayout()
        btn_yes = QPushButton('Confirmar que apareceu')
        btn_yes.setObjectName('PrimaryButton')
        btn_no = QPushButton('Confirmar que NÃO apareceu')
        btn_close = QPushButton('Fechar sem resolver')
        btns.addWidget(btn_yes)
        btns.addWidget(btn_no)
        btns.addWidget(btn_close)
        layout.addLayout(btns)

        btn_yes.clicked.connect(lambda: self._finish('posted'))
        btn_no.clicked.connect(lambda: self._finish('not-posted'))
        btn_close.clicked.connect(self.reject)

    def _finish(self, res: str) -> None:
        self.chosen_resolution = res
        self.accept()


class TwoFactorDialog(QDialog):
    """Diálogo no aplicativo para informar o código de verificação em duas etapas (2FA)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle('Verificação em duas etapas (2FA)')
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        title = QLabel('Código de verificação do Instagram')
        title.setObjectName('SectionTitle')
        layout.addWidget(title)

        desc = QLabel(
            'Digite o código de 6 dígitos gerado pelo seu aplicativo autenticador '
            'ou enviado por SMS para concluir o login.'
        )
        desc.setObjectName('Muted')
        desc.setWordWrap(True)
        layout.addWidget(desc)

        self.ed_code = QLineEdit()
        self.ed_code.setPlaceholderText('000000')
        self.ed_code.setAccessibleName('Código 2FA do Instagram')
        self.ed_code.setMinimumHeight(38)
        layout.addWidget(self.ed_code)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_cancel = QPushButton('Cancelar')
        self.btn_confirm = QPushButton('Confirmar código')
        self.btn_confirm.setObjectName('PrimaryButton')
        self.btn_confirm.setEnabled(False)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_confirm)
        layout.addLayout(btns)

        self.ed_code.textChanged.connect(lambda txt: self.btn_confirm.setEnabled(bool(txt.strip())))
        self.ed_code.returnPressed.connect(self._try_accept)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_confirm.clicked.connect(self._try_accept)

    def _try_accept(self) -> None:
        if self.ed_code.text().strip():
            self.accept()

    def code(self) -> str:
        return self.ed_code.text().strip()


class TwoFactorBridge(QObject):
    """Ponte segura entre threads de trabalho (QThread) e a thread principal do Qt para pedir código 2FA."""

    _prompt_requested = Signal(object, object)

    def __init__(self, parent: QWidget | None = None, *, dialog_factory: Callable[[QWidget | None], TwoFactorDialog] | None = None) -> None:
        super().__init__(parent)
        self._parent_widget = parent
        self._dialog_factory = dialog_factory or (lambda p: TwoFactorDialog(parent=p))
        self._pending_events: list[threading.Event] = []
        self._lock = threading.Lock()
        self._prompt_requested.connect(self._open_on_main_thread, Qt.ConnectionType.QueuedConnection)

    def request_code(self) -> str | None:
        app = QApplication.instance()
        if app is not None and QThread.currentThread() == app.thread():
            return self._exec_dialog()
        event = threading.Event()
        result_box: list[str | None] = [None]
        with self._lock:
            self._pending_events.append(event)
        try:
            self._prompt_requested.emit(event, result_box)
            event.wait()
            return result_box[0]
        finally:
            with self._lock:
                if event in self._pending_events:
                    self._pending_events.remove(event)

    def _open_on_main_thread(self, event: threading.Event, result_box: list[str | None]) -> None:
        try:
            result_box[0] = self._exec_dialog()
        finally:
            event.set()

    def _exec_dialog(self) -> str | None:
        dlg = self._dialog_factory(self._parent_widget)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            return dlg.code()
        return None

    def cancel_pending(self) -> None:
        with self._lock:
            for ev in list(self._pending_events):
                ev.set()
