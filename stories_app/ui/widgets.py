"""Componentes reutilizáveis e helpers de bandeja."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from stories_app.ui.theme import PALETTE

__all__ = [
    "ActionBanner",
    "AsyncProgressBar",
    "CurrentPageStackedWidget",
    "EmptyStateCard",
    "TechnicalDetailsDisclosure",
    "clear_tray_icon_cache",
    "configure_dialog_buttons",
    "create_tray_icon",
    "make_badge",
    "update_badge",
]


def configure_dialog_buttons(
    dialog: QDialog,
    *,
    default_button: QPushButton | None = None,
    initial_focus: QWidget | None = None,
) -> None:
    """Desativa autoDefault/default em todos os botões do diálogo e aplica botão padrão/foco."""
    for btn in dialog.findChildren(QPushButton):
        btn.setAutoDefault(False)
        btn.setDefault(False)
    if default_button is not None:
        default_button.setDefault(True)
    if initial_focus is not None:
        initial_focus.setFocus()


_TRAY_ICON_CACHE: dict[str, QIcon] = {}


def clear_tray_icon_cache() -> None:
    """Limpa o cache em memória de ícones da bandeja."""
    _TRAY_ICON_CACHE.clear()


def create_tray_icon(state: str = "ready") -> QIcon:
    """Desenha ícone vetorial de bandeja sem depender de arquivos externos (em cache por estado)."""
    cached = _TRAY_ICON_CACHE.get(state)
    if cached is not None:
        return cached
    color_map = {
        "ready": PALETTE["success"],
        "paused": PALETTE["paused"],
        "needs_attention": PALETTE["attention"],
        "no_videos": PALETTE["text_secondary"],
        "offline": PALETTE["text_muted"],
        "publishing": PALETTE["scheduled"],
    }
    accent = QColor(color_map.get(state, PALETTE["primary"]))
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(PALETTE["surface"]))
    p.setPen(QPen(accent, 4))
    p.drawRoundedRect(4, 4, 56, 56, 16, 16)
    # Moldura interna vertical 9:16 estilizada
    p.setBrush(QColor(PALETTE["surface_alt"]))
    p.setPen(QPen(QColor(PALETTE["text"]), 2.5))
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
        f"background-color: {bg}; color: {fg}; border-radius: 11px; "
        "padding: 4px 12px; font-weight: 600; font-size: 9pt;"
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
        self.setObjectName("CardAlt")
        self._on_cancel: Callable[[], None] | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("Muted")
        self.lbl_status.setWordWrap(True)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setAccessibleName("Cancelar operação em andamento")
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
        message: str = "Processando…",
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

    def set_canceling(self, message: str = "Cancelando…") -> None:
        self.lbl_status.setText(message)
        self.btn_cancel.setEnabled(False)

    def stop(self) -> None:
        self._on_cancel = None
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.btn_cancel.setVisible(False)
        self.btn_cancel.setEnabled(True)
        self.lbl_status.setText("")
        self.setVisible(False)

    def _handle_cancel(self) -> None:
        cb = self._on_cancel
        self.canceled.emit()
        if cb is not None:
            cb()


class ActionBanner(QFrame):
    """Faixa inline de aviso, erro recuperável ou confirmação com botão de ação opcional."""

    dismissed = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        dismissible: bool = False,
        auto_hide_on_action: bool = False,
        dismiss_accessible_name: str = "Fechar aviso",
    ) -> None:
        super().__init__(parent)
        self.setObjectName("CardAlt")
        self._on_action: Callable[[], object] | None = None
        self._on_secondary: Callable[[], object] | None = None
        self._dismissible = dismissible
        self._auto_hide_on_action = auto_hide_on_action

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 10)
        outer.setSpacing(0)
        lay = QHBoxLayout()
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.lbl_message = QLabel("")
        self.lbl_message.setWordWrap(True)
        self.lbl_message.setStyleSheet(
            f"color: {PALETTE['attention']}; font-weight: 600;"
        )
        self.btn_secondary = QPushButton("")
        self.btn_secondary.setVisible(False)
        self.btn_action = QPushButton("")
        self.btn_action.setObjectName("PrimaryButton")
        self.btn_action.setVisible(False)
        self.btn_dismiss = QPushButton("✕")
        self.btn_dismiss.setAccessibleName(dismiss_accessible_name)
        self.btn_dismiss.setFixedSize(28, 28)
        self.btn_dismiss.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {PALETTE['text_secondary']}; "
            "border: 2px solid transparent; border-radius: 6px; padding: 0px; font-weight: 600; }"
            f"QPushButton:hover {{ color: {PALETTE['text']}; }}"
            f"QPushButton:focus {{ border: 2px solid {PALETTE['primary']}; }}"
        )
        self.btn_dismiss.setVisible(False)
        lay.addWidget(self.lbl_message, 1)
        for btn in (self.btn_secondary, self.btn_action, self.btn_dismiss):
            lay.addWidget(btn)
        outer.addLayout(lay)
        self._details_slot = QVBoxLayout()
        self._details_slot.setContentsMargins(0, 0, 0, 0)
        outer.addLayout(self._details_slot)
        self.btn_secondary.clicked.connect(self._handle_secondary)
        self.btn_action.clicked.connect(self._handle_action)
        self.btn_dismiss.clicked.connect(self._handle_dismiss)
        self.setVisible(False)

    def show_message(
        self,
        text: str,
        *,
        tone: str = "attention",
        action_text: str | None = None,
        on_action: Callable[[], object] | None = None,
        secondary_text: str | None = None,
        on_secondary: Callable[[], object] | None = None,
    ) -> None:
        fg = {
            "attention": PALETTE["attention"],
            "danger": PALETTE["danger"],
            "success": PALETTE["success"],
            "info": PALETTE["primary"],
        }.get(tone, PALETTE["attention"])
        bg_map = {
            "success": (PALETTE["success_bg"], PALETTE["success"]),
            "danger": (PALETTE["danger_bg"], PALETTE["danger"]),
        }
        self.setStyleSheet(
            f"QFrame#CardAlt {{ background-color: {bg_map[tone][0]}; "
            f"border: 1px solid {bg_map[tone][1]}; border-radius: 10px; }}"
            if tone in bg_map
            else ""
        )
        self.lbl_message.setStyleSheet(f"color: {fg}; font-weight: 600;")
        self.lbl_message.setText(text)
        self.lbl_message.setVisible(True)
        self._on_action, self._on_secondary = on_action, on_secondary
        for btn, label, cb in (
            (self.btn_secondary, secondary_text, on_secondary),
            (self.btn_action, action_text, on_action),
        ):
            visible = bool(label and cb is not None)
            btn.setVisible(visible)
            if visible and label:
                btn.setText(label)
        self.btn_dismiss.setVisible(self._dismissible)
        self.setVisible(True)

    def hide_banner(self) -> None:
        self._on_action = self._on_secondary = None
        self.lbl_message.setText("")
        for w in (
            self.lbl_message,
            self.btn_secondary,
            self.btn_action,
            self.btn_dismiss,
        ):
            w.setVisible(False)
        self.setStyleSheet("")
        self.setVisible(False)

    def set_actions_enabled(self, enabled: bool) -> None:
        self.btn_action.setEnabled(enabled)
        self.btn_secondary.setEnabled(enabled)

    def _invoke(self, cb: Callable[[], object] | None) -> None:
        if self._auto_hide_on_action:
            self.hide_banner()
        if cb is not None:
            cb()

    def _handle_secondary(self) -> None:
        self._invoke(self._on_secondary)

    def _handle_action(self) -> None:
        self._invoke(self._on_action)

    def _handle_dismiss(self) -> None:
        self.hide_banner()
        self.dismissed.emit()


class TechnicalDetailsDisclosure(QWidget):
    """Bloco colapsado por padrão para detalhes técnicos sob demanda."""

    def __init__(
        self,
        details: str | list[str],
        *,
        title: str = "Detalhes técnicos",
        align_right: bool = False,
        accessible_name: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        text = (
            "\n".join(line for line in details if line)
            if isinstance(details, list)
            else str(details).strip()
        )
        self._details_text = text

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(6)
        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        if align_right:
            hdr.addStretch(1)
        self.btn_toggle = QPushButton(f"{self._title} ▸")
        self.btn_toggle.setAutoDefault(False)
        self.btn_toggle.setDefault(False)
        self.btn_toggle.setCheckable(True)
        self.btn_toggle.setChecked(False)
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.setAccessibleName(accessible_name or self._title)
        self.btn_toggle.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {PALETTE['text_secondary']}; "
            "border: 2px solid transparent; border-radius: 6px; padding: 2px 6px; "
            "font-size: 9pt; font-weight: 600; text-align: left; }"
            f"QPushButton:hover {{ color: {PALETTE['text']}; background-color: {PALETTE['surface_hover']}; }}"
            f"QPushButton:focus {{ border: 2px solid {PALETTE['primary']}; }}"
        )
        hdr.addWidget(self.btn_toggle)
        if not align_right:
            hdr.addStretch(1)
        lay.addLayout(hdr)

        self.content_box = QFrame()
        self.content_box.setStyleSheet(
            f"QFrame {{ background-color: {PALETTE['surface_alt']}; "
            f"border: 1px solid {PALETTE['border']}; border-radius: 8px; }}"
        )
        box_lay = QVBoxLayout(self.content_box)
        box_lay.setContentsMargins(10, 8, 10, 8)
        box_lay.setSpacing(2)
        self.lbl_details = QLabel(text)
        self.lbl_details.setObjectName("Subtle")
        self.lbl_details.setWordWrap(True)
        self.lbl_details.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.lbl_details.setStyleSheet(
            f"background: transparent; border: none; color: {PALETTE['text_secondary']}; font-size: 9pt;"
        )
        box_lay.addWidget(self.lbl_details)
        self.content_box.setVisible(False)
        lay.addWidget(self.content_box)
        self.btn_toggle.toggled.connect(self._on_toggled)

    def _on_toggled(self, expanded: bool) -> None:
        self.content_box.setVisible(expanded)
        self.btn_toggle.setText(f"{self._title} ▾" if expanded else f"{self._title} ▸")

    def is_expanded(self) -> bool:
        return self.btn_toggle.isChecked()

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
        self.setObjectName("CardAlt")
        self.buttons: list[QPushButton] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        self.lbl_title = QLabel(title)
        self.lbl_title.setStyleSheet(f"font-weight: 700; color: {PALETTE['text']};")
        self.lbl_title.setWordWrap(True)
        lay.addWidget(self.lbl_title)
        self.lbl_description = QLabel(description)
        self.lbl_description.setObjectName("Muted")
        self.lbl_description.setWordWrap(True)
        lay.addWidget(self.lbl_description)
        if actions:
            btn_row = QHBoxLayout()
            btn_row.setSpacing(8)
            for label, callback, is_primary in actions:
                btn = QPushButton(label)
                if is_primary:
                    btn.setObjectName("PrimaryButton")
                btn.clicked.connect(lambda _=False, cb=callback: cb())
                btn_row.addWidget(btn)
                self.buttons.append(btn)
            btn_row.addStretch(1)
            lay.addLayout(btn_row)

    def set_content(self, title: str, description: str) -> None:
        self.lbl_title.setText(title)
        self.lbl_description.setText(description)


class CurrentPageStackedWidget(QStackedWidget):
    """QStackedWidget que calcula sizeHint/minimumSizeHint apenas pela página ativa."""

    def sizeHint(self) -> QSize:
        cur = self.currentWidget()
        return cur.sizeHint() if cur is not None else super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        cur = self.currentWidget()
        return cur.minimumSizeHint() if cur is not None else super().minimumSizeHint()
