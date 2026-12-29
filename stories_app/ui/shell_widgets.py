"""Componentes de cabeçalho e rodapé da janela principal."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from stories_app import settings_store, updater
from stories_app.ui.theme import PALETTE
from stories_app.ui.widgets import (
    ActionBanner,
    AsyncProgressBar,
    TechnicalDetailsDisclosure,
    create_tray_icon,
    make_badge,
    update_badge,
)

if TYPE_CHECKING:
    from stories_app.ui.app import MainWindow

_TRAY_BADGE_COLORS = {
    "needs_attention": (PALETTE["attention"], PALETTE["attention_bg"]),
    "paused": (PALETTE["paused"], PALETTE["paused_bg"]),
    "no_videos": (PALETTE["text_secondary"], PALETTE["surface_alt"]),
    "offline": (PALETTE["text_secondary"], PALETTE["surface_alt"]),
    "publishing": (PALETTE["scheduled"], PALETTE["scheduled_bg"]),
}


def badge_colors_for_tray_state(state: str) -> tuple[str, str]:
    """Retorna o par (fg, bg) canônico para o estado da bandeja/pílula."""
    return _TRAY_BADGE_COLORS.get(state, (PALETTE["success"], PALETTE["success_bg"]))


class HeaderBar(QWidget):
    """Cabeçalho da janela principal com título, subtítulo, pílula de estado e ações globais."""

    pause_requested = Signal()
    sync_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        header = QHBoxLayout(self)
        header.setContentsMargins(0, 0, 0, 0)

        title_box = QVBoxLayout()
        self.lbl_title = QLabel("Stories Pessoal")
        self.lbl_title.setObjectName("Title")
        self.lbl_title.setWordWrap(True)
        self.lbl_subtitle = QLabel("Carregando estado…")
        self.lbl_subtitle.setObjectName("Muted")
        self.lbl_subtitle.setWordWrap(True)
        self.lbl_subtitle.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        title_box.addWidget(self.lbl_title)
        title_box.addWidget(self.lbl_subtitle)
        header.addLayout(title_box, 1)

        self.lbl_status_pill = make_badge(
            "Carregando", PALETTE["text_secondary"], PALETTE["surface_alt"]
        )
        header.addWidget(self.lbl_status_pill, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_pause = QPushButton("Pausar até…")
        self.btn_pause.setAccessibleName("Pausar ou retomar agendamento")
        self.btn_pause.setEnabled(False)
        self.btn_sync = QPushButton("Atualizar fila")
        self.btn_sync.setAccessibleName("Atualizar fila do cache")
        header.addWidget(self.btn_pause)
        header.addWidget(self.btn_sync)

        self.btn_pause.clicked.connect(self.pause_requested.emit)
        self.btn_sync.clicked.connect(self.sync_requested.emit)

    def set_loading_state(self) -> None:
        self.lbl_subtitle.setText("Carregando estado…")
        update_badge(
            self.lbl_status_pill,
            "Carregando",
            PALETTE["text_secondary"],
            PALETTE["surface_alt"],
        )

    def set_error_state(self, message: str) -> None:
        self.lbl_subtitle.setText(f"Erro ao ler painel: {message}")
        update_badge(
            self.lbl_status_pill,
            "Erro ao atualizar",
            PALETTE["attention"],
            PALETTE["attention_bg"],
        )

    def update_status_badge(self, snap: dict) -> None:
        fg, bg = badge_colors_for_tray_state(snap.get("tray_state", "ready"))
        update_badge(self.lbl_status_pill, snap.get("tray_label", "Pronto"), fg, bg)


class FooterBar(QFrame):
    """Rodapé com status do Agendador do Windows e preferência de inicialização na bandeja."""

    register_task_requested = Signal()
    startup_toggled = Signal(bool)
    update_pill_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        foot_lay = QVBoxLayout(self)
        foot_lay.setContentsMargins(16, 10, 16, 10)
        foot_lay.setSpacing(8)

        self.lbl_schedule = QLabel("Agendamento do Windows: consultando…")
        self.lbl_schedule.setObjectName("Muted")
        self.lbl_schedule.setWordWrap(True)
        self.lbl_schedule.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        foot_lay.addWidget(self.lbl_schedule)

        controls_row = QHBoxLayout()
        controls_row.setContentsMargins(0, 0, 0, 0)
        controls_row.setSpacing(12)

        self.btn_register_task = QPushButton("Ativar agendamento")
        self.btn_register_task.setAccessibleName("Ativar agendamento diário no Windows")
        self.btn_register_task.setVisible(False)
        controls_row.addWidget(self.btn_register_task)

        self.chk_startup = QCheckBox("Iniciar painel na bandeja com o Windows")
        self.chk_startup.setAccessibleName("Iniciar painel na bandeja com o Windows")
        self.chk_startup.setEnabled(False)
        controls_row.addWidget(self.chk_startup)
        controls_row.addStretch(1)

        self.btn_update_pill = QPushButton("")
        self.btn_update_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_update_pill.setAccessibleName("Abrir aviso de atualização disponível")
        self.btn_update_pill.setStyleSheet(
            f"QPushButton {{ background-color: {PALETTE['scheduled_bg']}; "
            f"color: {PALETTE['scheduled']}; border: 1px solid {PALETTE['scheduled']}; "
            f"border-radius: 10px; padding: 3px 10px; font-weight: 600; }}"
            f"QPushButton:hover {{ background-color: {PALETTE['surface_alt']}; }}"
        )
        self.btn_update_pill.setVisible(False)
        controls_row.addWidget(self.btn_update_pill)

        version = updater.current_version()
        self.lbl_version = QLabel(version)
        self.lbl_version.setObjectName("Subtle")
        self.lbl_version.setAccessibleName(f"Versão instalada: {version}")
        controls_row.addWidget(self.lbl_version)
        foot_lay.addLayout(controls_row)

        self.btn_register_task.clicked.connect(self.register_task_requested.emit)
        self.chk_startup.toggled.connect(self.startup_toggled.emit)
        self.btn_update_pill.clicked.connect(self.update_pill_clicked.emit)

    def set_version(self, version: str) -> None:
        self.lbl_version.setText(version)
        self.lbl_version.setAccessibleName(f"Versão instalada: {version}")

    def set_update_pill(self, version: str | None, *, visible: bool) -> None:
        if visible and version:
            self.btn_update_pill.setText(f"Atualização {version} disponível")
            self.btn_update_pill.setVisible(True)
        else:
            self.btn_update_pill.setVisible(False)

    def set_loading(self) -> None:
        self.lbl_schedule.setStyleSheet("")
        self.lbl_schedule.setText("Agendamento do Windows: consultando…")
        self.btn_register_task.setVisible(False)
        self.chk_startup.setEnabled(False)

    def set_error(self, _message: str = "") -> None:
        self.lbl_schedule.setStyleSheet("")
        self.lbl_schedule.setText(
            "Agendamento do Windows: indisponível até carregar o painel"
        )
        self.btn_register_task.setVisible(False)
        self.chk_startup.setEnabled(False)

    def update_from_snapshot(
        self, snap: dict, *, schedule_in_strip: bool = False
    ) -> None:
        sched = snap.get("schedule") or {}
        time_mismatch = bool(sched.get("time_mismatch"))
        self.lbl_schedule.setStyleSheet("")
        if sched.get("exists"):
            estado = "Ativo" if sched.get("enabled") else "Desabilitado"
            txt = (
                f"Agendamento diário: {estado} · "
                f"Próxima: {sched.get('next_run_at') or '—'} · Última: {sched.get('last_run_at') or '—'}"
            )
            if time_mismatch:
                sched_time = sched.get("scheduled_time")
                cfg_time = (
                    sched.get("configured_post_time")
                    or (snap.get("setup_state") or {}).get("post_time")
                    or ""
                )
                if sched_time and cfg_time:
                    txt += (
                        f" · ATENÇÃO: tarefa no Windows está às {sched_time}, "
                        f"diferente do horário configurado ({cfg_time})!"
                    )
                else:
                    txt += " · ATENÇÃO: horário da tarefa no Windows diverge do configurado!"
                self.lbl_schedule.setStyleSheet(
                    f"color: {PALETTE['attention']}; font-weight: 600;"
                )
            if sched.get("timezone_mismatch"):
                tz_name = (
                    sched.get("expected_timezone")
                    or snap.get("timezone")
                    or settings_store.DEFAULTS["TIMEZONE"]
                )
                txt += f" · ATENÇÃO: fuso horário do Windows diverge de {settings_store.timezone_label(tz_name)}!"
            if time_mismatch and sched.get("enabled"):
                self.btn_register_task.setText("Atualizar agendamento")
                self.btn_register_task.setAccessibleName(
                    "Atualizar horário do agendamento diário no Windows"
                )
                self.btn_register_task.setVisible(not schedule_in_strip)
            else:
                self.btn_register_task.setText("Ativar agendamento")
                self.btn_register_task.setAccessibleName(
                    "Ativar agendamento diário no Windows"
                )
                self.btn_register_task.setVisible(
                    not bool(sched.get("enabled")) and not schedule_in_strip
                )
        elif sched.get("supported"):
            txt = "Agendamento diário: não registrado"
            self.btn_register_task.setText("Ativar agendamento")
            self.btn_register_task.setAccessibleName(
                "Ativar agendamento diário no Windows"
            )
            self.btn_register_task.setVisible(not schedule_in_strip)
        else:
            txt = "Agendamento diário: indisponível fora do Windows."
            self.btn_register_task.setVisible(False)
        self.lbl_schedule.setText(txt)
        self.chk_startup.blockSignals(True)
        self.chk_startup.setChecked(bool(sched.get("start_with_windows")))
        self.chk_startup.blockSignals(False)


class ActionErrorBanner(ActionBanner):
    """Faixa inline descartável de erro de ação com recuperação e detalhes técnicos opcionais."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            dismissible=True,
            auto_hide_on_action=True,
            dismiss_accessible_name="Fechar aviso de erro",
        )
        self.details_disclosure: TechnicalDetailsDisclosure | None = None

    def _clear_details(self) -> None:
        if self.details_disclosure is not None:
            self._details_slot.removeWidget(self.details_disclosure)
            self.details_disclosure.setParent(None)
            self.details_disclosure.deleteLater()
            self.details_disclosure = None
            self._details_slot.setContentsMargins(0, 0, 0, 0)

    def show_error(
        self,
        text: str,
        *,
        action_text: str | None = None,
        on_action: Callable[[], object] | None = None,
        secondary_text: str | None = None,
        on_secondary: Callable[[], object] | None = None,
        technical_details: str | None = None,
    ) -> None:
        self._clear_details()
        super().show_message(
            text,
            tone="danger",
            action_text=action_text,
            on_action=on_action,
            secondary_text=secondary_text,
            on_secondary=on_secondary,
        )
        if technical_details and technical_details.strip():
            self.details_disclosure = TechnicalDetailsDisclosure(
                technical_details.strip(),
                accessible_name="Detalhes técnicos do erro da ação",
            )
            self._details_slot.setContentsMargins(0, 6, 0, 0)
            self._details_slot.addWidget(self.details_disclosure)

    def hide_banner(self) -> None:
        self._clear_details()
        super().hide_banner()


class ShellBanners(QWidget):
    """Agrupa banner de aviso, banner de erro de ação, confirmação breve e progresso."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        self.banner = ActionBanner()
        self.lbl_banner = self.banner.lbl_message
        self.btn_banner_action = self.banner.btn_action
        lay.addWidget(self.banner)

        self.action_error_banner = ActionErrorBanner()
        lay.addWidget(self.action_error_banner)

        self.feedback_banner = ActionBanner(dismissible=True)
        lay.addWidget(self.feedback_banner)
        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.timeout.connect(self.feedback_banner.hide_banner)
        self.feedback_banner.dismissed.connect(self._feedback_timer.stop)

        self.progress_bar = AsyncProgressBar()
        self.busy_bar_card = self.progress_bar
        self.busy_progress = self.progress_bar.progress
        lay.addWidget(self.progress_bar)

    def stop_timers(self) -> None:
        self._feedback_timer.stop()

    def show_action_error(
        self,
        message: str,
        *,
        action_text: str | None = None,
        on_action: Callable[[], object] | None = None,
        secondary_text: str | None = None,
        on_secondary: Callable[[], object] | None = None,
        technical_details: str | None = None,
    ) -> None:
        if not message:
            return
        self.action_error_banner.show_error(
            message,
            action_text=action_text,
            on_action=on_action,
            secondary_text=secondary_text,
            on_secondary=on_secondary,
            technical_details=technical_details,
        )

    def clear_action_error(self) -> None:
        self.action_error_banner.hide_banner()

    def show_feedback(
        self, message: str, tone: str = "success", timeout_ms: int = 6000
    ) -> None:
        if not message:
            return
        self.feedback_banner.show_message(message, tone=tone)
        self._feedback_timer.start(timeout_ms)

    def update_from_snapshot(
        self,
        snap: dict,
        *,
        tray_available: bool,
        on_resolve: Callable[[], None],
        on_login: Callable[[], None],
        suppress_session_banner: bool = False,
    ) -> None:
        block = snap.get("blocking_reason")
        if block and block.get("code") == "uncertain_attempt":
            self.banner.show_message(
                f"Atenção: {block['filename']} ({block.get('started_hhmm') or ''}) — {block['message']}",
                tone="attention",
                action_text="Registrar verificação →",
                on_action=on_resolve,
            )
            return

        if snap.get("session_warning") and not suppress_session_banner:
            self.banner.show_message(
                snap["session_warning"],
                tone="attention",
                action_text="Entrar no Instagram",
                on_action=on_login,
            )
            return

        if not tray_available:
            self.banner.show_message(
                "Bandeja do sistema indisponível neste ambiente; mantendo a janela principal acessível.",
                tone="attention",
            )
        else:
            self.banner.hide_banner()


_WARN_NOTIF_KINDS = ("uncertain_attempt", "session_expired", "scheduled_failed")


class WindowTrayMixin:
    """Mixin com gerenciamento de ícone, menu e notificações da bandeja do sistema."""

    if TYPE_CHECKING:
        snapshot: dict

        @property
        def _busy(self) -> bool: ...
        def show_tab(self, name: str) -> None: ...

    def _init_tray_state(self) -> None:
        self._tray: QSystemTrayIcon | None = None
        self._last_tray_state: str | None = None
        self._last_tray_tooltip: str | None = None
        self._tray_sync_action: QAction | None = None
        self._tray_pause_status_action: QAction | None = None
        self._tray_pause_action: QAction | None = None
        self._tray_test_action: QAction | None = None
        self._last_notif_tab = "history"

    def attach_tray(
        self,
        tray: QSystemTrayIcon,
        *,
        sync_action: QAction | None = None,
        pause_status_action: QAction | None = None,
        pause_action: QAction | None = None,
        test_action: QAction | None = None,
    ) -> None:
        self._tray = tray
        self._tray_sync_action, self._tray_test_action = sync_action, test_action
        self._last_tray_state = self._last_tray_tooltip = None
        self._tray_pause_status_action, self._tray_pause_action = (
            pause_status_action,
            pause_action,
        )
        self._tray.messageClicked.connect(lambda: self.show_tab(self._last_notif_tab))
        self._sync_tray_actions_enabled(self._busy)
        if self.snapshot:
            self._sync_tray_pause_menu(self.snapshot.get("pause") or {})

    def _sync_tray_actions_enabled(self, busy: bool) -> None:
        for action in (
            self._tray_sync_action,
            self._tray_pause_action,
            self._tray_test_action,
        ):
            if action is not None:
                action.setEnabled(not busy)

    def _update_tray_appearance(self, state: str, tooltip: str) -> None:
        if self._tray is None:
            return
        if state != self._last_tray_state:
            self._tray.setIcon(create_tray_icon(state))
            self._last_tray_state = state
        if tooltip != self._last_tray_tooltip:
            self._tray.setToolTip(tooltip)
            self._last_tray_tooltip = tooltip

    def _sync_tray_pause_menu(self, pause: dict) -> None:
        is_paused = bool(pause.get("active"))
        if self._tray_pause_status_action is not None:
            self._tray_pause_status_action.setVisible(is_paused)
            if is_paused:
                self._tray_pause_status_action.setText(
                    f"Pausado até {pause.get('pause_until_display') or ''}"
                )
        if self._tray_pause_action is not None:
            self._tray_pause_action.setText(
                "Retomar agendamento" if is_paused else "Pausar até…"
            )

    def _emit_tray_notification(self, notif: object) -> None:
        if self._tray is not None and isinstance(notif, dict):
            self._last_notif_tab = notif.get("target_tab", "history")
            icon = (
                QSystemTrayIcon.MessageIcon.Warning
                if notif.get("kind") in _WARN_NOTIF_KINDS
                else QSystemTrayIcon.MessageIcon.Information
            )
            self._tray.showMessage(notif["title"], notif["body"], icon, 8000)


def setup_tray(win: MainWindow, app: QApplication) -> QSystemTrayIcon:
    """Cria e conecta o ícone da bandeja do sistema ao MainWindow."""
    tray = QSystemTrayIcon(create_tray_icon("ready"), parent=win)
    menu = QMenu(win)
    act_open, act_sync = QAction("Abrir painel", menu), QAction("Atualizar fila", menu)
    act_folder = QAction("Abrir pasta de vídeos", menu)
    act_pause_status, act_pause = (
        QAction("Pausado até …", menu),
        QAction("Pausar até…", menu),
    )
    act_pause_status.setEnabled(False)
    act_pause_status.setVisible(False)
    act_config = QAction("Configuração…", menu)
    act_test = QAction("Testar se está tudo ok", menu)
    act_quit = QAction("Sair", menu)
    for item in (
        act_open,
        act_sync,
        act_folder,
        None,
        act_config,
        act_test,
        None,
        act_pause_status,
        act_pause,
        None,
        act_quit,
    ):
        menu.addSeparator() if item is None else menu.addAction(item)

    def _open_diagnostics() -> None:
        win.show_tab("diagnostics")
        win.diag_tab.run_all()

    def _quit_app() -> None:
        win.request_quit(app)

    if not win.backend.is_demo:
        win.updates.add_menu_actions(menu, act_quit)

    act_open.triggered.connect(win.show_and_focus)
    act_sync.triggered.connect(win.trigger_sync)
    act_folder.triggered.connect(win._open_video_folder)
    act_pause.triggered.connect(win.trigger_pause_or_resume)
    act_config.triggered.connect(lambda: win.show_tab("config"))
    act_test.triggered.connect(_open_diagnostics)
    act_quit.triggered.connect(_quit_app)
    tray.activated.connect(
        lambda r: (
            win.show_and_focus()
            if r
            in (
                QSystemTrayIcon.ActivationReason.Trigger,
                QSystemTrayIcon.ActivationReason.DoubleClick,
            )
            else None
        )
    )
    tray.setContextMenu(menu)
    tray.show()
    win.attach_tray(
        tray,
        sync_action=act_sync,
        pause_status_action=act_pause_status,
        pause_action=act_pause,
        test_action=act_test,
    )
    return tray
