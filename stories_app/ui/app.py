"""Janela principal e ícone da bandeja do Windows (PySide6/Qt)."""
from __future__ import annotations

import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QThread, QTimer
from PySide6.QtGui import QAction, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QMenu,
    QMessageBox,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import stories
from stories_app.framing import FramedCopyResult
from stories_app.scheduler_info import update_task_time
from stories_app.ui.actions import WindowActionsMixin
from stories_app.ui.backend import AppBackend
from stories_app.ui.crash_log import install_crash_log
from stories_app.ui.demo import create_demo_backend
from stories_app.ui.history_tab import HistoryTab
from stories_app.ui.next_tab import NextTab
from stories_app.ui.queue_tab import QueueTab
from stories_app.ui.settings_tabs import ConfigTab, DiagnosticsTab
from stories_app.ui.shell_widgets import FooterBar, HeaderBar, ShellBanners
from stories_app.ui.single_instance import SingleInstanceGuard
from stories_app.ui.theme import APP_QSS, PALETTE
from stories_app.ui.widgets import (
    FramingDialog,
    TwoFactorBridge,
    create_tray_icon,
    update_badge,
)
from stories_app.ui.workers import SnapshotWorker, WorkerPool

__all__ = ['AppBackend', 'FramingDialog', 'MainWindow', 'QMessageBox', 'run_gui']

_TAB_ATTR_ALIASES = {'next_stack': 'stack', '_setup_rows': 'rows'}
_WARN_NOTIF_KINDS = ('uncertain_attempt', 'session_expired', 'scheduled_failed')


class MainWindow(WindowActionsMixin, QMainWindow):
    """Painel principal com abas Próximo, Fila, Histórico, Configuração e Diagnóstico."""

    def __init__(self, backend: AppBackend, *, tray_available: bool = True) -> None:
        super().__init__()
        self.backend, self.tray_available, self.allow_quit = backend, tray_available, False
        self.snapshot: dict = {}
        self.current_thumb: QPixmap | None = None
        self.framed_thumb: QPixmap | None = None
        self.active_framed_copy: FramedCopyResult | None = None
        self._busy = self._framing_busy = self._shutting_down = self._snapshot_pending = False
        self._snapshot_seq = self._applied_snapshot_seq = 0
        self._snapshot_worker: SnapshotWorker | None = None
        self._tray: QSystemTrayIcon | None = None
        self._tray_pause_status_action: QAction | None = None
        self._tray_pause_action: QAction | None = None
        self._last_notif_tab = 'history'
        self._worker_pool = WorkerPool(self)
        self._two_factor_bridge = TwoFactorBridge(parent=self)
        if not self.backend.is_demo and self.backend.two_factor_code_provider is None:
            self.backend.two_factor_code_provider = self._two_factor_bridge.request_code

        self.setWindowTitle('Stories Pessoal' + (' · Demonstração' if backend.is_demo else ''))
        self.setMinimumSize(760, 560)
        self.resize(960, 740)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)

        self.header = HeaderBar()
        self.header.sync_requested.connect(self.trigger_sync)
        self.header.pause_requested.connect(self.trigger_pause_or_resume)
        root.addWidget(self.header)

        self.banners = ShellBanners()
        root.addWidget(self.banners)
        self._build_tabs(root)

        self.footer = FooterBar()
        self.footer.register_task_requested.connect(self.trigger_register_task)
        self.footer.startup_toggled.connect(self._on_startup_toggled)
        root.addWidget(self.footer)

        self._setup_shortcuts()

        # Atualização periódica somente leitura (nunca cria rodada nem publica)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(60_000)
        self.poll_timer.timeout.connect(self.refresh_snapshot)
        self.poll_timer.start()

        self.refresh_snapshot()
        self._startup_diag_timer = QTimer(self)
        self._startup_diag_timer.setSingleShot(True)
        self._startup_diag_timer.timeout.connect(self.diag_tab.run_offline)
        self._startup_diag_timer.start(1500)

    @property
    def _workers(self) -> list[QThread]:
        return self._worker_pool.workers

    @property
    def history_page(self) -> int:
        return self.history_tab.page

    @history_page.setter
    def history_page(self, value: int) -> None:
        self.history_tab.page = value

    def __getattr__(self, name: str) -> Any:
        target = _TAB_ATTR_ALIASES.get(name, name)
        next_tab = self.__dict__.get('next_tab')
        for src in (
            self.__dict__.get('header'), self.__dict__.get('banners'), self.__dict__.get('footer'),
            next_tab, getattr(next_tab, 'onboarding', None),
            self.__dict__.get('queue_tab'), self.__dict__.get('history_tab'),
        ):
            if src is not None and hasattr(src, target):
                return getattr(src, target)
        raise AttributeError(f'{type(self).__name__!r} object has no attribute {name!r}')

    def _build_tabs(self, root: QVBoxLayout) -> None:
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName('Navegação principal do painel')
        root.addWidget(self.tabs, 1)

        self.next_tab = NextTab()
        self.next_tab.configure_account_requested.connect(lambda: self.show_tab('config'))
        self.next_tab.login_requested.connect(self.trigger_login)
        self.next_tab.sync_requested.connect(self.trigger_sync)
        self.next_tab.register_task_requested.connect(self.trigger_register_task)
        self.next_tab.open_video_folder_requested.connect(self._open_video_folder)
        self.next_tab.watch_video_requested.connect(self._open_local_video)
        self.next_tab.frame_video_requested.connect(self._open_framing_dialog)
        self.next_tab.publish_requested.connect(self._open_publish_confirmation)

        self.queue_tab = QueueTab()
        self.queue_tab.sync_requested.connect(self.trigger_sync)
        self.queue_tab.open_video_folder_requested.connect(self._open_video_folder)

        self.history_tab = HistoryTab()
        self.history_tab.filters_changed.connect(self.refresh_snapshot)
        self.history_tab.resolve_requested.connect(self._open_resolve_dialog)
        self.history_tab.goto_next_requested.connect(lambda: self.show_tab('next'))

        service = self.backend.health_service
        self.config_tab = ConfigTab(service, task_time_fn=None if self.backend.is_demo else update_task_time)
        self.diag_tab = DiagnosticsTab(service)
        self.diag_tab.request_sync.connect(self.trigger_sync)
        self.diag_tab.goto_config.connect(lambda: self.show_tab('config'))
        self.diag_tab.task_registered.connect(self.refresh_snapshot)
        self.diag_tab.login_succeeded.connect(self.refresh_snapshot)
        self.diag_tab.finished.connect(self._on_diagnostics_finished)
        self.config_tab.saved.connect(self._on_config_saved)

        for widget, label in (
            (self.next_tab, 'Próximo'), (self.queue_tab, 'Fila'), (self.history_tab, 'Histórico'),
            (self.config_tab, 'Configuração'), (self.diag_tab, 'Diagnóstico'),
        ):
            self.tabs.addTab(widget, label)

        self._tab_map: dict[str, QWidget] = {
            'next': self.next_tab, 'queue': self.queue_tab, 'history': self.history_tab,
            'config': self.config_tab, 'diagnostics': self.diag_tab, 'diag': self.diag_tab,
        }

    def _on_config_saved(self) -> None:
        self.diag_tab.run_offline()
        self.refresh_snapshot()

    def _on_diagnostics_finished(self, level: str) -> None:
        idx = self.tabs.indexOf(self.diag_tab)
        self.tabs.setTabText(idx, 'Diagnóstico' + {'fail': ' ⚠', 'warn': ' •'}.get(level, ''))

    def _setup_shortcuts(self) -> None:
        self._shortcuts: dict[str, QShortcut] = {}

        def _add(key: str, slot: Callable[[], None], parent: QWidget | None = None) -> None:
            sc = QShortcut(QKeySequence(key), parent or self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(slot)
            self._shortcuts[key] = sc

        def _sync_if_enabled() -> None:
            if self.header.btn_sync.isEnabled():
                self.trigger_sync()

        def _save_config_if_active() -> None:
            if self.tabs.currentWidget() is self.config_tab and self.config_tab.btn_save.isEnabled():
                self.config_tab.save()

        _add('F5', _sync_if_enabled)
        _add('Ctrl+R', _sync_if_enabled)
        for key, tab_name in (('Ctrl+1', 'next'), ('Ctrl+2', 'queue'), ('Ctrl+3', 'history'), ('Ctrl+4', 'config'), ('Ctrl+5', 'diagnostics')):
            def _open_tab(name: str = tab_name) -> None:
                if self.tabs.isEnabled():
                    self.show_tab(name)
            _add(key, _open_tab)
        _add('Ctrl+S', _save_config_if_active, parent=self.config_tab)

    def show_tab(self, name: str) -> None:
        self.show_and_focus()
        self.tabs.setCurrentWidget(self._tab_map.get(name, self.next_tab))

    def attach_tray(
        self, tray: QSystemTrayIcon, *, pause_status_action: QAction | None = None, pause_action: QAction | None = None,
    ) -> None:
        self._tray = tray
        self._tray_pause_status_action = pause_status_action
        self._tray_pause_action = pause_action
        self._tray.messageClicked.connect(lambda: self.show_tab(self._last_notif_tab))
        if self.snapshot:
            self._sync_tray_pause_menu(self.snapshot.get('pause') or {})

    def _set_tray_status(self, state: str, label: str) -> None:
        if self._tray is not None:
            self._tray.setIcon(create_tray_icon(state))
            self._tray.setToolTip(f'Stories Pessoal — {label}')

    def _sync_tray_pause_menu(self, pause: dict) -> None:
        is_paused = bool(pause.get('active'))
        if self._tray_pause_status_action is not None:
            self._tray_pause_status_action.setVisible(is_paused)
            if is_paused:
                self._tray_pause_status_action.setText(f'Pausado até {pause.get("pause_until_display") or ""}')
        if self._tray_pause_action is not None:
            self._tray_pause_action.setText('Retomar agendamento' if is_paused else 'Pausar até…')

    def show_and_focus(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def shutdown_workers(self, *, wait_for_completion: bool = False) -> None:
        self._shutting_down = self._snapshot_pending = False
        self._shutting_down = True
        self.poll_timer.stop()
        self._startup_diag_timer.stop()
        self.banners.stop_timers()
        self._two_factor_bridge.cancel_pending()
        self.config_tab.wait()
        self.diag_tab.wait()
        self._worker_pool.wait_all(None if wait_for_completion else 2000)

    def closeEvent(self, event) -> None:
        if not self.allow_quit and self.tray_available and self._tray is not None and self._tray.isVisible():
            event.ignore()
            self.hide()
            return
        self.shutdown_workers()
        event.accept()

    def refresh_snapshot(self) -> int:
        self._snapshot_seq += 1
        req_id = self._snapshot_seq
        if self._snapshot_worker is not None and self._snapshot_worker.isRunning():
            self._snapshot_pending = True
            return req_id
        self._start_snapshot_worker(req_id)
        return req_id

    def _start_snapshot_worker(self, req_id: int) -> None:
        self._snapshot_pending = False
        worker = SnapshotWorker(
            self.backend, self.history_tab.page, self.history_tab.status_filter(), self.history_tab.date_filter(),
            request_id=req_id,
        )
        worker.loaded.connect(lambda rid, snap, thumb, notif: self._apply_snapshot(snap, thumb, notif, request_id=rid))
        worker.failed.connect(self._on_snapshot_failed)
        worker.finished.connect(self._on_snapshot_worker_finished)
        self._snapshot_worker = worker
        self._worker_pool.start(worker)

    def _on_snapshot_worker_finished(self) -> None:
        if self._snapshot_worker is not None and not self._snapshot_worker.isRunning():
            self._snapshot_worker = None
        if self._snapshot_pending and not self._shutting_down and self._snapshot_worker is None:
            self._start_snapshot_worker(self._snapshot_seq)

    def _on_snapshot_failed(self, request_id: int, msg: str) -> None:
        if request_id < self._snapshot_seq:
            return
        if not self._busy:
            self.header.lbl_subtitle.setText(f'Erro ao ler painel: {msg}')
            update_badge(self.header.lbl_status_pill, 'Erro ao atualizar', PALETTE['attention'], PALETTE['attention_bg'])
            self._set_tray_status('needs_attention', 'Erro ao atualizar')
        self.banners.banner.show_message(
            f'Não foi possível atualizar o painel: {msg}', tone='attention',
            action_text='Tentar novamente', on_action=self.refresh_snapshot,
        )

    def _apply_snapshot(self, snap: dict, thumb_file: object, notif: object, *, request_id: int | None = None) -> None:
        if request_id is not None and (request_id < self._snapshot_seq or request_id < self._applied_snapshot_seq):
            return
        if request_id is not None:
            self._applied_snapshot_seq = request_id
        self.snapshot = snap
        self.current_thumb = QPixmap(str(thumb_file)) if thumb_file and Path(str(thumb_file)).is_file() else None
        cand = snap.get('next_candidate')
        if self.active_framed_copy is not None and (not cand or cand['sha256'] != self.active_framed_copy.original_sha256):
            self.active_framed_copy = self.framed_thumb = None

        if not self._busy:
            self.header.lbl_subtitle.setText(snap.get('headline') or '')
            self.header.update_status_badge(snap)
        self._update_banner(snap)
        self._update_next_tab(snap)
        self.queue_tab.update_view(snap)
        self.history_tab.update_view(snap)
        self.footer.update_from_snapshot(snap)

        pause = snap.get('pause') or {}
        self.header.btn_pause.setText('Retomar agendamento' if pause.get('active') else 'Pausar até…')
        self._sync_tray_pause_menu(pause)
        self._set_tray_status(snap.get('tray_state', 'ready'), snap.get('tray_label', 'Pronto'))
        if self._tray is not None and isinstance(notif, dict):
            self._last_notif_tab = notif.get('target_tab', 'history')
            icon = QSystemTrayIcon.MessageIcon.Warning if notif.get('kind') in _WARN_NOTIF_KINDS else QSystemTrayIcon.MessageIcon.Information
            self._tray.showMessage(notif['title'], notif['body'], icon, 8000)

    def _update_banner(self, snap: dict) -> None:
        self.banners.update_from_snapshot(
            snap, tray_available=self.tray_available,
            on_resolve=self._open_blocking_resolution, on_login=self.trigger_login,
        )

    def _update_next_tab(self, snap: dict) -> None:
        subtitle = self.next_tab.update_view(
            snap, backend=self.backend, current_thumb=self.current_thumb, framed_thumb=self.framed_thumb,
            active_framed_copy=self.active_framed_copy, busy=self._busy, framing_busy=self._framing_busy,
        )
        if subtitle is not None:
            self.header.lbl_subtitle.setText(subtitle)

    def _set_busy(
        self, busy: bool, status_text: str | None = None, *, publishing: bool = False, syncing: bool = False,
    ) -> None:
        self._busy = busy
        for btn in (self.header.btn_sync, self.header.btn_pause, self.banners.btn_banner_action, self.footer.btn_register_task):
            btn.setEnabled(not busy)
        self.next_tab.set_busy(busy)
        if busy:
            self.banners.progress_bar.start(status_text or 'Processando em segundo plano…', cancellable=False)
            if status_text:
                self.header.lbl_subtitle.setText(status_text)
            if publishing:
                update_badge(self.header.lbl_status_pill, 'Em envio', PALETTE['scheduled'], PALETTE['scheduled_bg'])
                self._set_tray_status('publishing', 'Em envio')
            elif syncing:
                update_badge(self.header.lbl_status_pill, 'Sincronizando', PALETTE['scheduled'], PALETTE['scheduled_bg'])
            return
        self.banners.progress_bar.stop()
        if self.snapshot:
            self.header.lbl_subtitle.setText(self.snapshot.get('headline') or '')
            self.header.update_status_badge(self.snapshot)
            self._update_next_tab(self.snapshot)
            self._set_tray_status(self.snapshot.get('tray_state', 'ready'), self.snapshot.get('tray_label', 'Pronto'))
        else:
            self.header.lbl_subtitle.setText('')
            update_badge(self.header.lbl_status_pill, 'Pronto', PALETTE['success'], PALETTE['success_bg'])
            self._set_tray_status('ready', 'Pronto')


def _setup_tray(win: MainWindow, app: QApplication) -> QSystemTrayIcon:
    tray = QSystemTrayIcon(create_tray_icon('ready'), parent=win)
    menu = QMenu(win)
    act_open, act_sync = QAction('Abrir painel', menu), QAction('Atualizar fila', menu)
    act_pause_status, act_pause = QAction('Pausado até …', menu), QAction('Pausar até…', menu)
    act_pause_status.setEnabled(False)
    act_pause_status.setVisible(False)
    act_config, act_test, act_quit = QAction('Configuração…', menu), QAction('Testar se está tudo ok', menu), QAction('Sair', menu)
    for item in (act_open, act_sync, None, act_config, act_test, None, act_pause_status, act_pause, None, act_quit):
        menu.addSeparator() if item is None else menu.addAction(item)

    def _open_diagnostics() -> None:
        win.show_tab('diagnostics')
        win.diag_tab.run_all()

    def _quit_app() -> None:
        win.allow_quit = True
        tray.hide()
        app.quit()

    act_open.triggered.connect(win.show_and_focus)
    act_sync.triggered.connect(win.trigger_sync)
    act_pause.triggered.connect(win.trigger_pause_or_resume)
    act_config.triggered.connect(lambda: win.show_tab('config'))
    act_test.triggered.connect(_open_diagnostics)
    act_quit.triggered.connect(_quit_app)
    tray.activated.connect(
        lambda r: win.show_and_focus()
        if r in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick)
        else None
    )
    tray.setContextMenu(menu)
    tray.show()
    win.attach_tray(tray, pause_status_action=act_pause_status, pause_action=act_pause)
    return tray


def run_gui(*, minimized: bool = False, demo: bool = False) -> int:
    if not demo:
        install_crash_log(stories.ROOT / 'logs')
    inst = QApplication.instance()
    app = inst if isinstance(inst, QApplication) else QApplication(sys.argv)
    app.setApplicationName('Stories Pessoal')
    app.setStyleSheet(APP_QSS)

    demo_tmp = tempfile.TemporaryDirectory(prefix='stories_demo_') if demo else None
    backend = create_demo_backend(Path(demo_tmp.name)) if demo_tmp else AppBackend()
    guard = SingleInstanceGuard('demo' if demo else stories.current_profile_name())
    if not guard.try_acquire():
        return 0

    tray_available = QSystemTrayIcon.isSystemTrayAvailable()
    win = MainWindow(backend, tray_available=tray_available)
    guard.activate_requested.connect(win.show_and_focus)
    if tray_available:
        _setup_tray(win, app)
    app.setQuitOnLastWindowClosed(not tray_available)
    if not minimized or not tray_available:
        win.show()
    try:
        return app.exec()
    finally:
        try:
            if demo_tmp is not None:
                win.shutdown_workers(wait_for_completion=True)
                demo_tmp.cleanup()
        finally:
            guard.close()


if __name__ == '__main__':
    sys.exit(run_gui())
