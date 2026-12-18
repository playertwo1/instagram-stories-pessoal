"""Coordenador compartilhado de estado ocupado, feedback e confirmação de login da UI desktop."""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMessageBox, QWidget


def confirm_instagram_login(parent: QWidget | None = None) -> bool:
    """Confirmação compartilhada antes de executar um login real no Instagram."""
    ans = QMessageBox.question(
        parent,
        'Entrar no Instagram',
        'Isso faz um login real no Instagram com o usuário e a senha guardados e salva a sessão. '
        'Não publica nada. Logins repetidos podem gerar verificação de segurança; faça só quando precisar.\n\nContinuar?',
    )
    return ans == QMessageBox.StandardButton.Yes


class UIStateController(QObject):
    """Coordena bloqueio de ações concorrentes, estado da bandeja e feedback entre abas."""

    busy_changed = Signal(bool)
    operation_changed = Signal(bool, str, str)
    feedback_requested = Signal(str, str, int)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._active_op: str | None = None
        self._status_text: str = ''
        self._pill_label: str | None = None
        self._tray_state: str | None = None
        self._tray_label: str | None = None
        self._show_main_progress: bool = False
        self._update_subtitle: bool = True

    @property
    def is_busy(self) -> bool:
        return self._active_op is not None

    @property
    def active_operation(self) -> str | None:
        return self._active_op

    @property
    def status_text(self) -> str:
        return self._status_text

    @property
    def pill_label(self) -> str | None:
        return self._pill_label

    @property
    def tray_state(self) -> str | None:
        return self._tray_state

    @property
    def tray_label(self) -> str | None:
        return self._tray_label

    @property
    def show_main_progress(self) -> bool:
        return self._show_main_progress

    @property
    def update_subtitle(self) -> bool:
        return self._update_subtitle

    def begin_operation(
        self,
        op_id: str,
        status_text: str = '',
        *,
        pill_label: str | None = None,
        tray_state: str | None = None,
        tray_label: str | None = None,
        show_main_progress: bool = False,
        update_subtitle: bool = True,
    ) -> bool:
        """Inicia uma operação exclusiva; retorna False se já houver outra em andamento."""
        if self._active_op is not None:
            return False
        self._active_op = op_id
        self._status_text = status_text
        self._pill_label = pill_label
        self._tray_state = tray_state
        self._tray_label = tray_label
        self._show_main_progress = show_main_progress
        self._update_subtitle = update_subtitle
        self.busy_changed.emit(True)
        self.operation_changed.emit(True, op_id, status_text)
        return True

    def end_operation(self, op_id: str | None = None) -> None:
        """Encerra a operação ativa (se corresponder a op_id ou se op_id for None)."""
        if self._active_op is None:
            return
        if op_id is not None and self._active_op != op_id:
            return
        self._active_op = None
        self._status_text = ''
        self._pill_label = None
        self._tray_state = None
        self._tray_label = None
        self._show_main_progress = False
        self._update_subtitle = True
        self.busy_changed.emit(False)
        self.operation_changed.emit(False, '', '')

    def notify_feedback(
        self,
        message: str,
        *,
        tone: str = 'success',
        timeout_ms: int = 6000,
    ) -> None:
        """Publica mensagem breve não bloqueante para o banner superior compartilhado."""
        if not message:
            return
        self.feedback_requested.emit(message, tone, timeout_ms)
