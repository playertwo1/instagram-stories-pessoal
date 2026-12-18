"""Janela principal e ícone da bandeja do Windows (PySide6/Qt)."""
from __future__ import annotations

import contextlib
import copy
import os
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import TypeVar

from PySide6.QtCore import (
    QDate,
    QLocale,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
    qInstallMessageHandler,
)
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import stories
from stories_app import health, pipeline, settings_store
from stories_app.engine import (
    Clock,
    IncidentTracker,
    clear_pause,
    get_dashboard_snapshot,
    get_history_page,
    publish_confirmed,
    resolve_attempt,
    set_pause_until,
    sync_queue,
)
from stories_app.framing import FramedCopyResult, cleanup_abandoned_copies
from stories_app.health import HealthService
from stories_app.scheduler_info import (
    inspect_windows_task,
    invalidate_windows_task_cache,
    set_start_with_windows,
    update_task_time,
)
from stories_app.ui.controller import UIStateController, confirm_instagram_login
from stories_app.ui.settings_tabs import ConfigTab, DiagnosticsTab
from stories_app.ui.single_instance import SingleInstanceGuard
from stories_app.ui.theme import APP_QSS, PALETTE
from stories_app.ui.widgets import (
    ActionBanner,
    AsyncProgressBar,
    ConfirmPublishDialog,
    EmptyStateCard,
    FramingDialog,
    PauseDialog,
    ResolveAttemptDialog,
    TechnicalDetailsDisclosure,
    TwoFactorBridge,
    create_tray_icon,
    make_badge,
    update_badge,
)
from stories_app.ui.workers import CallableWorker

_T = TypeVar('_T')


class AppBackend:
    """Ponte entre a UI e o motor SQLite/FFmpeg (suporta ambiente real ou isolado de testes)."""

    def __init__(
        self,
        *,
        db_path: Path | None = None,
        video_dir: Path | None = None,
        work_dir: Path | None = None,
        thumb_dir: Path | None = None,
        lock_path: Path | None = None,
        session_path: Path | None = None,
        clock: Clock | None = None,
        drive_sync_fn: Callable[[], None] | None = None,
        uploader: Callable[[Path, Path, str], object] | None = None,
        schedule_inspector: Callable[[], dict] | None = None,
        open_video_fn: Callable[[Path], None] | None = None,
        startup_toggle_fn: Callable[[bool], bool] | None = None,
        health_service: HealthService | None = None,
        two_factor_code_provider: Callable[[], str | None] | None = None,
        register_task_fn: Callable[[str], tuple[bool, str]] | None = None,
        is_demo: bool = False,
    ) -> None:
        self.db_path = db_path or stories.DB_PATH
        self.video_dir = video_dir or stories.VIDEO_DIR
        self.work_dir = work_dir or stories.WORK_DIR
        self.thumb_dir = thumb_dir or (stories.STATE_DIR / 'ui_thumbs')
        self.lock_path = lock_path or (stories.STATE_DIR / 'process.lock')
        self.session_path = session_path or stories.SESSION_PATH
        self.clock = clock or Clock()
        self.drive_sync_fn = drive_sync_fn
        self.uploader = uploader
        self.schedule_inspector = schedule_inspector
        self.open_video_fn = open_video_fn or self._default_open_video
        self.startup_toggle_fn = startup_toggle_fn or (lambda enabled: set_start_with_windows(enabled, stories.ROOT))
        self.two_factor_code_provider = two_factor_code_provider
        self.register_task_fn = register_task_fn
        self.is_demo = is_demo
        self._health_service = health_service
        self._cached_schedule: dict | None = None

    @property
    def health_service(self) -> HealthService:
        """Serviço de configuração/diagnóstico; por padrão usa o .env e o ambiente reais."""
        if self._health_service is None:
            self._health_service = HealthService(
                env_path=stories.ROOT / '.env',
                video_dir=self.video_dir,
                state_dir=self.db_path.parent,
                session_path=self.session_path,
                db_path=self.db_path,
                stories_module=stories,
                schedule_inspector=self.schedule_inspector or inspect_windows_task,
                register_task_fn=self.register_task_fn,
                login_fn=lambda: stories.auth_client(interactive=False, code_provider=self.two_factor_code_provider),
                app_root=stories.ROOT,
            )
        return self._health_service

    def _connect(self) -> sqlite3.Connection:
        return stories.database(self.db_path)

    def _default_open_video(self, path: Path) -> None:
        if os.name == 'nt':
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def load_snapshot(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        status_filter: str | None = None,
        date_filter: str | None = None,
        probe_media: bool = True,
        light_poll: bool = False,
    ) -> tuple[dict, str | None, dict | None]:
        conn = self._connect()
        try:
            effective_probe = False if light_poll else probe_media
            allow_schedule_subprocess = not light_poll
            effective_schedule_inspector = self.schedule_inspector
            if light_poll and self.schedule_inspector is not None:
                cached = self._cached_schedule
                if cached is not None:
                    cached_copy = dict(cached)
                    effective_schedule_inspector = lambda: dict(cached_copy)  # noqa: E731
                else:
                    effective_schedule_inspector = lambda: {  # noqa: E731
                        'supported': os.name == 'nt',
                        'task_name': 'InstagramStoriesPessoal',
                        'exists': False,
                        'enabled': False,
                        'state': 'unknown',
                        'last_run_at': None,
                        'next_run_at': None,
                        'last_result': None,
                        'timezone_mismatch': False,
                        'stale': True,
                        'error': None,
                    }
            snap = get_dashboard_snapshot(
                conn,
                page=page,
                page_size=page_size,
                status_filter=status_filter,
                date_filter=date_filter,
                video_dir=self.video_dir,
                clock=self.clock,
                schedule_inspector=effective_schedule_inspector,
                probe_media=effective_probe,
                allow_schedule_subprocess=allow_schedule_subprocess,
                session_path=self.session_path,
            )
            if not light_poll and isinstance(snap.get('schedule'), dict):
                self._cached_schedule = dict(snap['schedule'])
            thumb_file: str | None = None
            if not light_poll:
                cand = snap.get('next_candidate')
                if cand and Path(cand['path']).is_file():
                    target_thumb: Path | None = self.thumb_dir / f'{cand["sha256"][:16]}.jpg'
                    if target_thumb is not None and not target_thumb.is_file():
                        try:
                            stories.make_thumbnail(Path(cand['path']), output_path=target_thumb)
                        except (OSError, RuntimeError, subprocess.SubprocessError):
                            target_thumb = None
                    if target_thumb and target_thumb.is_file():
                        thumb_file = str(target_thumb)
            notif = IncidentTracker(conn, clock=self.clock).pending_notification(snap)
            if not self.is_demo:
                service = self.health_service
                cfg = service.settings()
                errors = settings_store.validate(cfg)
                username = cfg.get('IG_USERNAME', '').strip()
                user_valid = bool(username) and 'IG_USERNAME' not in errors
                pwd_ok = user_valid and service.has_password(username=username)
                try:
                    mp4_count = (
                        sum(1 for p in self.video_dir.iterdir() if p.suffix.lower() == '.mp4')
                        if self.video_dir.is_dir()
                        else 0
                    )
                except OSError:
                    mp4_count = 0
                snap['setup_state'] = {
                    'username': username,
                    'user_valid': user_valid,
                    'has_password': pwd_ok,
                    'mp4_count': mp4_count,
                    'post_time': cfg.get('POST_TIME') or '09:00',
                }
            else:
                snap['setup_state'] = None
            return snap, thumb_file, notif
        finally:
            conn.close()

    def load_history_page(
        self,
        *,
        page: int = 1,
        page_size: int = 10,
        status_filter: str | None = None,
        date_filter: str | None = None,
    ) -> dict:
        conn = self._connect()
        try:
            return get_history_page(
                conn,
                page=page,
                page_size=page_size,
                status_filter=status_filter,
                date_filter=date_filter,
                clock=self.clock,
            )
        finally:
            conn.close()

    def sync_now(self) -> dict:
        conn = self._connect()
        try:
            return sync_queue(
                conn,
                video_dir=self.video_dir,
                lock_path=self.lock_path,
                drive_sync_fn=self.drive_sync_fn,
                clock=self.clock,
            )
        finally:
            conn.close()

    def publish(self, candidate_identity: dict, *, allow_during_pause: bool = False) -> dict:
        conn = self._connect()
        try:
            return publish_confirmed(
                conn,
                candidate_identity,
                allow_during_pause=allow_during_pause,
                do_sync=False,
                drive_sync_fn=self.drive_sync_fn,
                uploader=self.uploader,
                clock=self.clock,
                video_dir=self.video_dir,
                work_dir=self.work_dir,
                thumb_dir=self.thumb_dir,
                lock_path=self.lock_path,
            )
        finally:
            conn.close()

    def resolve(self, attempt_id: int, resolution: str) -> dict:
        conn = self._connect()
        try:
            return resolve_attempt(
                conn,
                attempt_id,
                resolution,
                work_dir=self.work_dir,
                clock=self.clock,
            )
        finally:
            conn.close()

    def pause_until(self, day_iso: str) -> dict:
        conn = self._connect()
        try:
            return set_pause_until(conn, day_iso, clock=self.clock)
        finally:
            conn.close()

    def resume(self) -> dict:
        conn = self._connect()
        try:
            return clear_pause(conn, clock=self.clock)
        finally:
            conn.close()

    def load_framed_thumb(self, framed_copy: FramedCopyResult) -> str | None:
        if not framed_copy.copy_path.is_file():
            return None
        target_thumb = self.thumb_dir / f'framed_{framed_copy.copy_sha256[:16]}.jpg'
        if not target_thumb.is_file():
            try:
                stories.make_thumbnail(framed_copy.copy_path, output_path=target_thumb)
            except (OSError, RuntimeError, subprocess.SubprocessError):
                return None
        return str(target_thumb) if target_thumb.is_file() else None

    def protected_framed_hashes(self) -> set[str]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT framed_copy_sha256 FROM attempts WHERE status IN ('claimed', 'unknown') AND framed_copy_sha256 IS NOT NULL"
            ).fetchall()
            return {str(r['framed_copy_sha256']) for r in rows if r['framed_copy_sha256']}
        finally:
            conn.close()


class _SnapshotWorker(QThread):
    loaded = Signal(int, dict, object, object, bool)
    failed = Signal(int, str)

    def __init__(
        self,
        backend: AppBackend,
        page: int,
        status_filter: str,
        date_filter: str,
        request_id: int = 0,
        *,
        light_poll: bool = False,
    ) -> None:
        super().__init__()
        self.backend = backend
        self.page = page
        self.status_filter = status_filter
        self.date_filter = date_filter
        self.request_id = request_id
        self.light_poll = light_poll

    def run(self) -> None:
        try:
            if self.light_poll:
                snap, thumb_file, notif = self.backend.load_snapshot(
                    page=self.page,
                    page_size=10,
                    status_filter=self.status_filter,
                    date_filter=self.date_filter or None,
                    light_poll=True,
                )
            else:
                snap, thumb_file, notif = self.backend.load_snapshot(
                    page=self.page,
                    page_size=10,
                    status_filter=self.status_filter,
                    date_filter=self.date_filter or None,
                )
            self.loaded.emit(self.request_id, snap, thumb_file, notif, self.light_poll)
        except Exception as exc:  # noqa: BLE001  # UI boundary: surface snapshot load error without crashing thread
            self.failed.emit(self.request_id, str(exc))


class _HistoryWorker(QThread):
    loaded = Signal(int, dict)
    failed = Signal(int, str)

    def __init__(
        self,
        backend: AppBackend,
        page: int,
        status_filter: str,
        date_filter: str,
        request_id: int = 0,
    ) -> None:
        super().__init__()
        self.backend = backend
        self.page = page
        self.status_filter = status_filter
        self.date_filter = date_filter
        self.request_id = request_id

    def run(self) -> None:
        try:
            hist = self.backend.load_history_page(
                page=self.page,
                page_size=10,
                status_filter=self.status_filter,
                date_filter=self.date_filter or None,
            )
            self.loaded.emit(self.request_id, hist)
        except Exception as exc:  # noqa: BLE001  # UI boundary: surface history load error without crashing thread
            self.failed.emit(self.request_id, str(exc))


class MainWindow(QMainWindow):
    """Painel principal com abas Próximo, Fila e Histórico."""

    def __init__(self, backend: AppBackend, *, tray_available: bool = True) -> None:
        super().__init__()
        self.backend = backend
        self.tray_available = tray_available
        self.allow_quit = False
        self.snapshot: dict = {}
        self.current_thumb: QPixmap | None = None
        self.framed_thumb: QPixmap | None = None
        self.active_framed_copy: FramedCopyResult | None = None
        self.history_page = 1
        self.ui_controller = UIStateController(self)
        self._framing_busy = False
        self._shutting_down = False
        self._snapshot_seq = 0
        self._applied_snapshot_seq = 0
        self._snapshot_worker: _SnapshotWorker | None = None
        self._snapshot_pending = False
        self._snapshot_pending_light: bool | None = None
        self._history_seq = 0
        self._applied_history_seq = 0
        self._history_worker: _HistoryWorker | None = None
        self._history_pending = False
        self._was_hidden_in_tray = False
        self._needs_full_refresh_on_show = False
        self._pixmap_cache: dict[tuple[str, int, int], QPixmap] = {}
        self._scaled_thumb_cache: dict[tuple[tuple[str, int, int], int, int], QPixmap] = {}
        self._current_thumb_key: tuple[str, int, int] | None = None
        self._framed_thumb_key: tuple[str, int, int] | None = None
        self._last_rendered_thumb_key: tuple[str, tuple[str, int, int] | None] | None = None
        self._last_tray_state: str | None = None
        self._last_tray_tooltip: str | None = None
        self._last_queue_header_sig: object = None
        self._last_queue_list_sig: object = None
        self._last_history_sig: object = None
        self._tray: QSystemTrayIcon | None = None
        self._tray_sync_action: QAction | None = None
        self._tray_pause_status_action: QAction | None = None
        self._tray_pause_action: QAction | None = None
        self._tray_test_action: QAction | None = None
        self._history_resolve_buttons: list[QPushButton] = []
        self._queue_sync_buttons: list[QPushButton] = []
        self._last_notif_tab = 'history'
        self._workers: list[QThread] = []
        self._setup_steps: list[dict] = []
        self._setup_strip_visible = False
        self._setup_strip_collapsed = False
        self._setup_account_done = False
        self._setup_collapsible = False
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

        # Cabeçalho
        header = QHBoxLayout()
        title_box = QVBoxLayout()
        self.lbl_title = QLabel('Stories Pessoal')
        self.lbl_title.setObjectName('Title')
        self.lbl_title.setWordWrap(True)
        self.lbl_subtitle = QLabel('Carregando estado…')
        self.lbl_subtitle.setObjectName('Muted')
        self.lbl_subtitle.setWordWrap(True)
        self.lbl_subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title_box.addWidget(self.lbl_title)
        title_box.addWidget(self.lbl_subtitle)
        header.addLayout(title_box, 1)

        self.lbl_status_pill = make_badge('Pronto', PALETTE['success'], PALETTE['success_bg'])
        header.addWidget(self.lbl_status_pill, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_pause = QPushButton('Pausar até…')
        self.btn_pause.setAccessibleName('Pausar ou retomar agendamento')
        self.btn_sync = QPushButton('Atualizar fila')
        self.btn_sync.setAccessibleName('Atualizar fila do cache')
        header.addWidget(self.btn_pause)
        header.addWidget(self.btn_sync)
        root.addLayout(header)

        # Banner de aviso (incidente incerto / erro de atualização / sessão / sem bandeja)
        self.banner = ActionBanner()
        self.lbl_banner = self.banner.lbl_message
        self.btn_banner_action = self.banner.btn_action
        root.addWidget(self.banner)

        # Confirmação breve não bloqueante (ex.: sincronização concluída)
        self.feedback_banner = ActionBanner(dismissible=True)
        root.addWidget(self.feedback_banner)
        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.timeout.connect(self.feedback_banner.hide_banner)
        self.feedback_banner.dismissed.connect(self._feedback_timer.stop)

        # Barra de progresso indeterminada compartilhada (envio, sincronização, gravações)
        self.progress_bar = AsyncProgressBar()
        self.busy_bar_card = self.progress_bar
        self.lbl_busy_detail = self.progress_bar.lbl_status
        self.busy_progress = self.progress_bar.progress
        root.addWidget(self.progress_bar)

        # Abas principais
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName('Navegação principal do painel')
        root.addWidget(self.tabs, 1)

        self._build_next_tab()
        self._build_queue_tab()
        self._build_history_tab()
        self._build_settings_tabs()
        self._tab_map: dict[str, QWidget] = {
            'next': self.next_tab,
            'queue': self.queue_tab,
            'history': self.history_tab,
            'config': self.config_tab,
            'diagnostics': self.diag_tab,
            'diag': self.diag_tab,
        }

        # Rodapé (Agendamento Windows + iniciar com Windows opt-in)
        self.footer = QFrame()
        self.footer.setObjectName('Card')
        foot_lay = QHBoxLayout(self.footer)
        foot_lay.setContentsMargins(16, 12, 16, 12)
        foot_lay.setSpacing(12)
        self.lbl_schedule = QLabel('Agendamento do Windows: consultando…')
        self.lbl_schedule.setObjectName('Muted')
        self.lbl_schedule.setWordWrap(True)
        self.lbl_schedule.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        foot_lay.addWidget(self.lbl_schedule, 1)

        self.btn_register_task = QPushButton('Ativar agendamento')
        self.btn_register_task.setAccessibleName('Ativar agendamento diário no Windows')
        self.btn_register_task.setVisible(False)
        foot_lay.addWidget(self.btn_register_task)

        self.chk_startup = QCheckBox('Iniciar painel na bandeja com o Windows')
        self.chk_startup.setAccessibleName('Iniciar painel na bandeja com o Windows')
        foot_lay.addWidget(self.chk_startup)
        root.addWidget(self.footer)

        # Conexões
        self.ui_controller.busy_changed.connect(self._on_busy_changed)
        self.ui_controller.feedback_requested.connect(self._show_feedback_banner)
        self.btn_sync.clicked.connect(self.trigger_sync)
        self.btn_pause.clicked.connect(self.trigger_pause_or_resume)
        self.btn_register_task.clicked.connect(self.trigger_register_task)
        self.chk_startup.toggled.connect(self._on_startup_toggled)
        self._setup_shortcuts()

        # Atualização periódica somente leitura (nunca cria rodada nem publica)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(60_000)
        self.poll_timer.timeout.connect(self._on_poll_timer)
        self.poll_timer.start()

        self.refresh_snapshot()
        # Checagem local adiada: não disputa CPU/cofre com a primeira leitura e some com a janela.
        self._startup_diag_timer = QTimer(self)
        self._startup_diag_timer.setSingleShot(True)
        self._startup_diag_timer.timeout.connect(self.diag_tab.run_offline)
        self._startup_diag_timer.start(1500)

    @property
    def _busy(self) -> bool:
        return self.ui_controller.is_busy

    def _show_feedback_banner(self, message: str, tone: str = 'success', timeout_ms: int = 6000) -> None:
        if not message:
            return
        self.feedback_banner.show_message(message, tone=tone)
        self._feedback_timer.start(timeout_ms)

    def _build_settings_tabs(self) -> None:
        service = self.backend.health_service
        self.config_tab = ConfigTab(
            service,
            task_time_fn=None if self.backend.is_demo else update_task_time,
            controller=self.ui_controller,
        )
        self.diag_tab = DiagnosticsTab(service, controller=self.ui_controller)
        self.diag_tab.request_sync.connect(self.trigger_sync)
        self.tabs.addTab(self.config_tab, 'Configuração')
        self.tabs.addTab(self.diag_tab, 'Diagnóstico')
        self.diag_tab.goto_config.connect(lambda: self.show_tab('config'))
        self.diag_tab.task_registered.connect(self.refresh_snapshot)
        self.diag_tab.login_succeeded.connect(self.refresh_snapshot)
        self.diag_tab.finished.connect(self._on_diagnostics_finished)
        self.config_tab.saved.connect(self._on_config_saved)

    def _on_config_saved(self) -> None:
        invalidate_windows_task_cache()
        if not self._busy:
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

        def _trigger_sync_if_enabled() -> None:
            if self.btn_sync.isEnabled():
                self.trigger_sync()

        def _save_config_if_active() -> None:
            if self.tabs.currentWidget() is self.config_tab and self.config_tab.btn_save.isEnabled():
                self.config_tab._save()

        _add('F5', _trigger_sync_if_enabled)
        _add('Ctrl+R', _trigger_sync_if_enabled)
        for key, tab_name in (
            ('Ctrl+1', 'next'),
            ('Ctrl+2', 'queue'),
            ('Ctrl+3', 'history'),
            ('Ctrl+4', 'config'),
            ('Ctrl+5', 'diagnostics'),
        ):
            def _open_tab(name: str = tab_name) -> None:
                if self.tabs.isEnabled():
                    self.show_tab(name)

            _add(key, _open_tab)
        _add('Ctrl+S', _save_config_if_active, parent=self.config_tab)

    def show_tab(self, name: str) -> None:
        target = self._tab_map.get(name, self.next_tab)
        self.show_and_focus()
        self.tabs.setCurrentWidget(target)

    def _build_next_tab(self) -> None:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        next_page = QWidget()
        next_root = QVBoxLayout(next_page)
        next_root.setContentsMargins(14, 14, 14, 14)
        next_root.setSpacing(12)

        # Faixa recolhível de configuração inicial acima da prévia
        self.setup_card = QFrame()
        self.setup_card.setObjectName('Card')
        card_lay = QVBoxLayout(self.setup_card)
        card_lay.setContentsMargins(0, 0, 0, 0)
        card_lay.setSpacing(0)

        hdr = QWidget()
        hdr.setObjectName('Row')
        hdr_outer = QHBoxLayout(hdr)
        hdr_outer.setContentsMargins(20, 14, 20, 14)
        hdr_outer.setSpacing(12)

        hdr_lay = QVBoxLayout()
        hdr_lay.setSpacing(4)
        self.lbl_setup_title = QLabel('Prepare o envio diário')
        self.lbl_setup_title.setObjectName('SectionTitle')
        self.lbl_setup_subtitle = QLabel('Conclua os passos abaixo para ativar a publicação automática no Windows.')
        self.lbl_setup_subtitle.setObjectName('Muted')
        self.lbl_setup_subtitle.setWordWrap(True)
        hdr_lay.addWidget(self.lbl_setup_title)
        hdr_lay.addWidget(self.lbl_setup_subtitle)
        hdr_outer.addLayout(hdr_lay, 1)

        self.btn_setup_toggle = QPushButton('Recolher')
        self.btn_setup_toggle.setAccessibleName('Recolher ou expandir lista de configuração inicial')
        self.btn_setup_toggle.setVisible(False)
        self.btn_setup_toggle.clicked.connect(self._toggle_setup_strip)
        hdr_outer.addWidget(self.btn_setup_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        card_lay.addWidget(hdr)

        self.setup_body = QWidget()
        self.setup_body.setObjectName('Row')
        body_lay = QVBoxLayout(self.setup_body)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(0)

        self._setup_rows: dict[str, dict] = {}
        step_specs = (
            ('account', '1', 'Conta e senha do Instagram', 'Configurar conta', lambda: self.show_tab('config')),
            ('session', '2', 'Sessão do Instagram', 'Entrar no Instagram', self.trigger_login),
            ('videos', '3', 'Vídeos no cache', 'Atualizar fila', self.trigger_sync),
            ('schedule', '4', 'Agendamento diário no Windows', 'Ativar agendamento', self.trigger_register_task),
        )
        for step_id, num, title_txt, btn_txt, handler in step_specs:
            line = QFrame()
            line.setObjectName('Hairline')
            body_lay.addWidget(line)

            row_w = QWidget()
            row_w.setObjectName('Row')
            rlay = QHBoxLayout(row_w)
            rlay.setContentsMargins(20, 12, 20, 12)
            rlay.setSpacing(14)

            indicator = QLabel(num)
            indicator.setAlignment(Qt.AlignmentFlag.AlignCenter)
            indicator.setFixedSize(32, 32)
            rlay.addWidget(indicator)

            text_col = QVBoxLayout()
            text_col.setSpacing(2)
            lbl_t = QLabel(title_txt)
            lbl_t.setStyleSheet('font-weight: 600;')
            lbl_d = QLabel('')
            lbl_d.setObjectName('Muted')
            lbl_d.setWordWrap(True)
            text_col.addWidget(lbl_t)
            text_col.addWidget(lbl_d)
            rlay.addLayout(text_col, 1)

            badge_done = make_badge('Concluído', PALETTE['success'], PALETTE['success_bg'])
            badge_done.setVisible(False)
            rlay.addWidget(badge_done)

            btn_action = QPushButton(btn_txt)
            btn_action.setMinimumHeight(36)
            btn_action.clicked.connect(lambda _=False, fn=handler: fn())
            rlay.addWidget(btn_action)

            body_lay.addWidget(row_w)
            self._setup_rows[step_id] = {
                'row': row_w,
                'num': num,
                'indicator': indicator,
                'title': lbl_t,
                'detail': lbl_d,
                'badge': badge_done,
                'button': btn_action,
            }

        card_lay.addWidget(self.setup_body)
        self.setup_card.setVisible(False)
        next_root.addWidget(self.setup_card)

        # Prévia vertical local + ações de publicação (sempre acessível abaixo da faixa)
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setSpacing(18)
        layout.setContentsMargins(0, 0, 0, 0)

        # Prévia vertical local
        left_card = QFrame()
        left_card.setObjectName('CardAlt')
        left_lay = QVBoxLayout(left_card)
        left_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_thumb = QLabel('Prévia local')
        self.lbl_thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_thumb.setMinimumSize(216, 384)
        self.lbl_thumb.setStyleSheet(f'background-color: {PALETTE["bg"]}; border-radius: 10px; border: 1px solid {PALETTE["border"]};')
        self.lbl_duration = QLabel('')
        self.lbl_duration.setObjectName('Muted')
        self.lbl_duration.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_lay.addWidget(self.lbl_thumb)
        left_lay.addWidget(self.lbl_duration)
        layout.addWidget(left_card, 0)

        # Detalhes e ações
        right = QVBoxLayout()
        right.setSpacing(10)
        self.lbl_next_badge = make_badge('PRÓXIMO PREVISTO', PALETTE['scheduled'], PALETTE['scheduled_bg'])
        right.addWidget(self.lbl_next_badge, 0, Qt.AlignmentFlag.AlignLeft)

        self.lbl_next_title = QLabel('Nenhum vídeo selecionado')
        self.lbl_next_title.setObjectName('Title')
        self.lbl_next_title.setWordWrap(True)
        self.lbl_next_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        right.addWidget(self.lbl_next_title)

        self.lbl_next_account = QLabel('')
        self.lbl_next_account.setObjectName('Muted')
        self.lbl_next_account.setWordWrap(True)
        right.addWidget(self.lbl_next_account)

        self.lbl_next_pos = QLabel('')
        self.lbl_next_pos.setObjectName('Muted')
        self.lbl_next_pos.setWordWrap(True)
        right.addWidget(self.lbl_next_pos)

        self.lbl_next_sync = QLabel('')
        self.lbl_next_sync.setObjectName('Subtle')
        self.lbl_next_sync.setWordWrap(True)
        right.addWidget(self.lbl_next_sync)

        self.media_box = QFrame()
        self.media_box.setObjectName('CardAlt')
        mbox_lay = QVBoxLayout(self.media_box)
        self.lbl_media_status = QLabel('Verificando mídia local…')
        self.lbl_media_status.setStyleSheet(f'font-weight: 700; color: {PALETTE["text_secondary"]};')
        self.lbl_media_detail = QLabel('')
        self.lbl_media_detail.setObjectName('Muted')
        self.lbl_media_detail.setWordWrap(True)
        mbox_lay.addWidget(self.lbl_media_status)
        mbox_lay.addWidget(self.lbl_media_detail)
        right.addWidget(self.media_box)

        self.next_empty_card = EmptyStateCard(
            'Nenhum vídeo elegível na fila',
            'Adicione vídeos .mp4 na pasta local ou clique em Atualizar fila para carregar a rodada.',
            actions=[
                ('Atualizar fila', self.trigger_sync, True),
                ('Abrir pasta de vídeos', self._open_video_folder, False),
            ],
        )
        self.next_empty_card.setVisible(False)
        right.addWidget(self.next_empty_card)

        self.lbl_framed_active = QLabel('')
        self.lbl_framed_active.setStyleSheet(f'color: {PALETTE["primary"]}; font-weight: 600;')
        self.lbl_framed_active.setWordWrap(True)
        self.lbl_framed_active.setVisible(False)
        right.addWidget(self.lbl_framed_active)

        self.framing_progress_bar = AsyncProgressBar()
        self.framing_progress_box = self.framing_progress_bar
        self.lbl_framing_progress = self.framing_progress_bar.lbl_status
        self.framing_progress = self.framing_progress_bar.progress
        right.addWidget(self.framing_progress_bar)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_watch = QPushButton('Ver vídeo')
        self.btn_watch.setAccessibleName('Abrir vídeo local no player padrão')
        self.btn_frame = QPushButton('Enquadrar 9:16')
        self.btn_frame.setAccessibleName('Ajustar enquadramento 9 por 16')
        self.btn_publish = QPushButton('Publicar agora')
        self.btn_publish.setObjectName('PrimaryButton')
        self.btn_publish.setAccessibleName('Publicar agora com confirmação')
        actions.addWidget(self.btn_watch)
        actions.addWidget(self.btn_frame)
        actions.addWidget(self.btn_publish)
        actions.addStretch(1)
        right.addLayout(actions)

        self.lbl_confirm_hint = QLabel('Você confirma o vídeo e a conta antes de enviar.')
        self.lbl_confirm_hint.setObjectName('Subtle')
        self.lbl_confirm_hint.setWordWrap(True)
        right.addWidget(self.lbl_confirm_hint)
        right.addStretch(1)

        layout.addLayout(right, 1)
        next_root.addWidget(container, 1)

        scroll.setWidget(next_page)
        self.next_tab = scroll
        self.tabs.addTab(self.next_tab, 'Próximo')

        self.btn_watch.clicked.connect(self._open_local_video)
        self.btn_frame.clicked.connect(self._open_framing_dialog)
        self.btn_publish.clicked.connect(self._open_publish_confirmation)

    def _build_queue_tab(self) -> None:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        self.queue_layout = QVBoxLayout(container)
        self.queue_layout.setContentsMargins(14, 14, 14, 14)
        self.queue_layout.setSpacing(10)
        self.lbl_queue_header = QLabel('Ordem da rodada, sem reordenar.')
        self.lbl_queue_header.setObjectName('Muted')
        self.lbl_queue_header.setWordWrap(True)
        self.queue_layout.addWidget(self.lbl_queue_header)
        self.queue_list_container = QVBoxLayout()
        self.queue_layout.addLayout(self.queue_list_container)
        self.queue_layout.addStretch(1)
        scroll.setWidget(container)
        self.queue_tab = scroll
        self.tabs.addTab(self.queue_tab, 'Fila')

    def _build_history_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        filters = QHBoxLayout()
        self.lbl_status_filter = QLabel('Situação:')
        self.cmb_status = QComboBox()
        self.cmb_status.setAccessibleName('Filtrar histórico por situação')
        self.lbl_status_filter.setBuddy(self.cmb_status)
        self.cmb_status.addItem('Todas as situações', 'all')
        self.cmb_status.addItem('Publicado', 'posted')
        self.cmb_status.addItem('Falhou antes do envio', 'failed')
        self.cmb_status.addItem('Resultado incerto', 'unknown')
        self.cmb_status.addItem('Em andamento', 'claimed')
        self.chk_date_filter = QCheckBox('Filtrar por data')
        self.chk_date_filter.setAccessibleName('Ativar filtro por data no histórico')
        self.lbl_date_filter = QLabel('Data:')
        self.date_filter_edit = QDateEdit()
        self.date_filter_edit.setCalendarPopup(True)
        self.date_filter_edit.setDisplayFormat('dd/MM/yyyy')
        self.date_filter_edit.setLocale(QLocale(QLocale.Language.Portuguese, QLocale.Country.Brazil))
        today = self.backend.clock.local_now().date()
        self.date_filter_edit.setDate(QDate(today.year, today.month, today.day))
        self.date_filter_edit.setEnabled(False)
        self.date_filter_edit.setAccessibleName('Filtrar histórico por data, formato dd/MM/aaaa')
        self.lbl_date_filter.setBuddy(self.date_filter_edit)
        self.date_filter_edit.setMaximumWidth(150)
        self.btn_filter = QPushButton('Filtrar')
        self.btn_filter.setAccessibleName('Aplicar filtros do histórico')
        self.btn_clear_filters = QPushButton('Limpar filtros')
        self.btn_clear_filters.setAccessibleName('Limpar filtros do histórico')
        filters.addWidget(self.lbl_status_filter)
        filters.addWidget(self.cmb_status)
        filters.addWidget(self.chk_date_filter)
        filters.addWidget(self.lbl_date_filter)
        filters.addWidget(self.date_filter_edit)
        filters.addWidget(self.btn_filter)
        filters.addWidget(self.btn_clear_filters)
        filters.addStretch(1)
        layout.addLayout(filters)

        self.lbl_history_filter_error = QLabel('')
        self.lbl_history_filter_error.setWordWrap(True)
        self.lbl_history_filter_error.setStyleSheet(f'color: {PALETTE["attention"]}; font-weight: 600;')
        self.lbl_history_filter_error.setVisible(False)
        layout.addWidget(self.lbl_history_filter_error)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        list_widget = QWidget()
        self.history_list_layout = QVBoxLayout(list_widget)
        self.history_list_layout.setSpacing(8)
        self.history_list_layout.addStretch(1)
        scroll.setWidget(list_widget)
        layout.addWidget(scroll, 1)

        pager = QHBoxLayout()
        self.btn_prev_page = QPushButton('← Anterior')
        self.btn_prev_page.setAccessibleName('Página anterior do histórico')
        self.lbl_page = QLabel('Página 1')
        self.lbl_page.setObjectName('Muted')
        self.lbl_page.setAccessibleName('Indicador de página do histórico')
        self.btn_next_page = QPushButton('Próxima →')
        self.btn_next_page.setAccessibleName('Próxima página do histórico')
        pager.addStretch(1)
        pager.addWidget(self.btn_prev_page)
        pager.addWidget(self.lbl_page)
        pager.addWidget(self.btn_next_page)
        layout.addLayout(pager)

        self.history_tab = tab
        self.tabs.addTab(self.history_tab, 'Histórico')

        self.btn_filter.clicked.connect(self._reset_history_page_and_refresh)
        self.btn_clear_filters.clicked.connect(self._clear_history_filters)
        self.chk_date_filter.toggled.connect(self._on_date_filter_toggled)
        self.cmb_status.currentIndexChanged.connect(self._reset_history_page_and_refresh)
        self.btn_prev_page.clicked.connect(self._prev_history_page)
        self.btn_next_page.clicked.connect(self._next_history_page)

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
        self._tray_sync_action = sync_action
        self._last_tray_state = None
        self._last_tray_tooltip = None
        self._tray_pause_status_action = pause_status_action
        self._tray_pause_action = pause_action
        self._tray_test_action = test_action
        self._tray.messageClicked.connect(self._on_tray_message_clicked)
        self._sync_tray_actions_enabled(self._busy)
        if self.snapshot:
            self._sync_tray_pause_menu(self.snapshot.get('pause') or {})

    def _sync_tray_actions_enabled(self, busy: bool) -> None:
        for action in (self._tray_sync_action, self._tray_pause_action, self._tray_test_action):
            if action is not None:
                action.setEnabled(not busy)

    def _sync_tray_pause_menu(self, pause: dict) -> None:
        is_paused = bool(pause.get('active'))
        if self._tray_pause_status_action is not None:
            self._tray_pause_status_action.setVisible(is_paused)
            if is_paused:
                self._tray_pause_status_action.setText(f'Pausado até {pause.get("pause_until_display") or ""}')
        if self._tray_pause_action is not None:
            self._tray_pause_action.setText('Retomar agendamento' if is_paused else 'Pausar até…')

    def _on_tray_message_clicked(self) -> None:
        self.show_tab(self._last_notif_tab)

    def show_and_focus(self) -> None:
        was_visible = self.isVisible()
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if was_visible and (self._was_hidden_in_tray or self._needs_full_refresh_on_show):
            self._was_hidden_in_tray = False
            self._needs_full_refresh_on_show = False
            self.refresh_snapshot()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._was_hidden_in_tray or self._needs_full_refresh_on_show:
            self._was_hidden_in_tray = False
            self._needs_full_refresh_on_show = False
            self.refresh_snapshot()

    def shutdown_workers(self, *, wait_for_completion: bool = False) -> None:
        self._shutting_down = True
        self._snapshot_pending = False
        self._snapshot_pending_light = None
        self._history_pending = False
        self.poll_timer.stop()
        self._startup_diag_timer.stop()
        self._feedback_timer.stop()
        self._two_factor_bridge.cancel_pending()
        self.config_tab.wait()
        self.diag_tab.wait()
        for w in list(self._workers):
            if wait_for_completion:
                w.wait()
            else:
                w.wait(2000)

    def closeEvent(self, event) -> None:
        if not self.allow_quit and self.tray_available and self._tray is not None and self._tray.isVisible():
            event.ignore()
            self._was_hidden_in_tray = True
            self.hide()
            return
        self.shutdown_workers()
        event.accept()

    def _track_worker(self, worker: QThread) -> None:
        # Método do QObject => roda na thread principal. Soltar a última referência de dentro da
        # própria thread (como fazia um lambda aqui) destrói o QThread ainda rodando e o Qt aborta o app.
        self._workers.append(worker)
        worker.finished.connect(self._reap_workers)
        worker.start()

    def _run_worker(
        self,
        fn: Callable[[], _T],
        on_completed: Callable[[_T], None],
        on_failed: Callable[[str], None] | None = None,
    ) -> CallableWorker:
        worker = CallableWorker(fn)
        worker.completed.connect(on_completed)
        worker.failed.connect(on_failed or self._on_action_failed)
        self._track_worker(worker)
        return worker

    def _reap_workers(self) -> None:
        for w in list(self._workers):
            if w.isFinished():
                w.wait()
                self._workers.remove(w)

    def _on_poll_timer(self) -> None:
        if not self.isVisible():
            self.refresh_snapshot(light_poll=True)
        else:
            self.refresh_snapshot(light_poll=False)

    def refresh_snapshot(self, *, light_poll: bool = False) -> int:
        self._snapshot_seq += 1
        req_id = self._snapshot_seq
        if self._snapshot_worker is not None and self._snapshot_worker.isRunning():
            self._snapshot_pending = True
            if self._snapshot_pending_light is None:
                self._snapshot_pending_light = light_poll
            else:
                self._snapshot_pending_light = self._snapshot_pending_light and light_poll
            return req_id
        self._start_snapshot_worker(req_id, light_poll=light_poll)
        return req_id

    def _start_snapshot_worker(self, req_id: int, *, light_poll: bool = False) -> None:
        self._snapshot_pending = False
        self._snapshot_pending_light = None
        worker = _SnapshotWorker(
            self.backend,
            self.history_page,
            str(self.cmb_status.currentData() or 'all'),
            self._selected_history_date_iso(),
            request_id=req_id,
            light_poll=light_poll,
        )
        worker.loaded.connect(self._on_snapshot_loaded)
        worker.failed.connect(self._on_snapshot_failed)
        worker.finished.connect(self._on_snapshot_worker_finished)
        self._snapshot_worker = worker
        self._track_worker(worker)

    def _on_snapshot_loaded(
        self,
        request_id: int,
        snap: dict,
        thumb_file: object,
        notif: object,
        light_poll: bool = False,
    ) -> None:
        self._apply_snapshot(snap, thumb_file, notif, request_id=request_id, light_poll=light_poll)

    def _on_snapshot_worker_finished(self) -> None:
        if self._snapshot_worker is not None and not self._snapshot_worker.isRunning():
            self._snapshot_worker = None
        if self._snapshot_pending and not self._shutting_down and self._snapshot_worker is None:
            pending_light = bool(self._snapshot_pending_light) if self._snapshot_pending_light is not None else False
            self._start_snapshot_worker(self._snapshot_seq, light_poll=pending_light)

    def refresh_history(self) -> int:
        self._history_seq += 1
        req_id = self._history_seq
        if self._history_worker is not None and self._history_worker.isRunning():
            self._history_pending = True
            return req_id
        self._start_history_worker(req_id)
        return req_id

    def _start_history_worker(self, req_id: int) -> None:
        self._history_pending = False
        worker = _HistoryWorker(
            self.backend,
            self.history_page,
            str(self.cmb_status.currentData() or 'all'),
            self._selected_history_date_iso(),
            request_id=req_id,
        )
        worker.loaded.connect(self._on_history_loaded)
        worker.failed.connect(self._on_history_failed)
        worker.finished.connect(self._on_history_worker_finished)
        self._history_worker = worker
        self._track_worker(worker)

    def _on_history_loaded(self, request_id: int, hist: dict) -> None:
        if request_id < self._history_seq or request_id < self._applied_history_seq:
            return
        self._applied_history_seq = request_id
        if self.snapshot:
            self.snapshot['history'] = hist
        else:
            self.snapshot = {'history': hist}
        self._update_history_tab({'history': hist})

    def _on_history_worker_finished(self) -> None:
        if self._history_worker is not None and not self._history_worker.isRunning():
            self._history_worker = None
        if self._history_pending and not self._shutting_down and self._history_worker is None:
            self._start_history_worker(self._history_seq)

    def _on_history_failed(self, request_id: int, msg: str) -> None:
        if request_id < self._history_seq:
            return
        self.banner.show_message(
            f'Não foi possível atualizar o histórico: {msg}',
            tone='attention',
            action_text='Tentar novamente',
            on_action=self.refresh_history,
        )

    def _update_tray_appearance(self, state: str, tooltip: str) -> None:
        if self._tray is None:
            return
        if state != self._last_tray_state:
            self._tray.setIcon(create_tray_icon(state))
            self._last_tray_state = state
        if tooltip != self._last_tray_tooltip:
            self._tray.setToolTip(tooltip)
            self._last_tray_tooltip = tooltip

    def _load_cached_pixmap(self, thumb_file: object) -> tuple[QPixmap | None, tuple[str, int, int] | None]:
        if not thumb_file:
            return None, None
        path = Path(str(thumb_file))
        try:
            st = path.stat()
            resolved = str(path.resolve())
        except OSError:
            return None, None
        key = (resolved, st.st_mtime_ns, st.st_size)
        cached = self._pixmap_cache.get(key)
        if cached is not None:
            return cached, key
        pm = QPixmap(str(path))
        if pm.isNull():
            return None, None
        if len(self._pixmap_cache) >= 32:
            self._pixmap_cache.pop(next(iter(self._pixmap_cache)))
        self._pixmap_cache[key] = pm
        return pm, key

    def _get_scaled_pixmap(
        self,
        pixmap: QPixmap,
        key: tuple[str, int, int] | None,
        width: int,
        height: int,
    ) -> QPixmap:
        if key is None:
            return pixmap.scaled(
                width,
                height,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        scaled_key = (key, width, height)
        cached = self._scaled_thumb_cache.get(scaled_key)
        if cached is not None:
            return cached
        scaled = pixmap.scaled(
            width,
            height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        if len(self._scaled_thumb_cache) >= 32:
            self._scaled_thumb_cache.pop(next(iter(self._scaled_thumb_cache)))
        self._scaled_thumb_cache[scaled_key] = scaled
        return scaled

    def _on_snapshot_failed(self, request_id: int, msg: str) -> None:
        if request_id < self._snapshot_seq:
            return
        if not self._busy:
            self.lbl_subtitle.setText(f'Erro ao ler painel: {msg}')
            self._set_status_pill('Erro ao atualizar', PALETTE['attention'], PALETTE['attention_bg'])
            self._update_tray_appearance('needs_attention', 'Stories Pessoal — Erro ao atualizar')
        self.banner.show_message(
            f'Não foi possível atualizar o painel: {msg}',
            tone='attention',
            action_text='Tentar novamente',
            on_action=self.refresh_snapshot,
        )

    def _apply_snapshot(
        self,
        snap: dict,
        thumb_file: object,
        notif: object,
        *,
        request_id: int | None = None,
        light_poll: bool = False,
    ) -> None:
        if request_id is not None and (request_id < self._snapshot_seq or request_id < self._applied_snapshot_seq):
            return
        if request_id is not None:
            self._applied_snapshot_seq = request_id

        pause = snap.get('pause') or {}
        if light_poll:
            self._needs_full_refresh_on_show = True
            self._sync_tray_pause_menu(pause)
            if self._tray is not None:
                self._update_tray_appearance(
                    snap.get('tray_state', 'ready'),
                    f'Stories Pessoal — {snap.get("tray_label", "Pronto")}',
                )
                if isinstance(notif, dict):
                    self._last_notif_tab = notif.get('target_tab', 'history')
                    icon_type = (
                        QSystemTrayIcon.MessageIcon.Warning
                        if notif.get('kind') in ('uncertain_attempt', 'session_expired', 'scheduled_failed')
                        else QSystemTrayIcon.MessageIcon.Information
                    )
                    self._tray.showMessage(notif['title'], notif['body'], icon_type, 8000)
            return

        self.snapshot = snap
        self.current_thumb, self._current_thumb_key = self._load_cached_pixmap(thumb_file)

        # Se o candidato mudou ou sumiu, invalidar eventual cópia enquadrada da V2.
        cand = snap.get('next_candidate')
        if self.active_framed_copy is not None and (not cand or cand['sha256'] != self.active_framed_copy.original_sha256):
            self.active_framed_copy = None
            self.framed_thumb = None
            self._framed_thumb_key = None

        if not self._busy:
            self.lbl_subtitle.setText(snap.get('headline') or '')
            self._update_status_badge(snap)
        self._update_next_tab(snap)
        self._update_banner(snap)
        self._update_queue_tab(snap)
        self._update_history_tab(snap)
        self._update_footer(snap)

        self.btn_pause.setText('Retomar agendamento' if pause.get('active') else 'Pausar até…')
        self._sync_tray_pause_menu(pause)

        if self._tray is not None:
            if not self._busy:
                self._update_tray_appearance(
                    snap.get('tray_state', 'ready'),
                    f'Stories Pessoal — {snap.get("tray_label", "Pronto")}',
                )
            if isinstance(notif, dict):
                self._last_notif_tab = notif.get('target_tab', 'history')
                icon_type = (
                    QSystemTrayIcon.MessageIcon.Warning
                    if notif.get('kind') in ('uncertain_attempt', 'session_expired', 'scheduled_failed')
                    else QSystemTrayIcon.MessageIcon.Information
                )
                self._tray.showMessage(notif['title'], notif['body'], icon_type, 8000)

    @staticmethod
    def _badge_colors_for_tray_state(state: str) -> tuple[str, str]:
        if state == 'needs_attention':
            return PALETTE['attention'], PALETTE['attention_bg']
        if state == 'paused':
            return PALETTE['paused'], PALETTE['paused_bg']
        if state in ('no_videos', 'offline'):
            return PALETTE['text_secondary'], PALETTE['surface_alt']
        if state == 'publishing':
            return PALETTE['scheduled'], PALETTE['scheduled_bg']
        return PALETTE['success'], PALETTE['success_bg']

    def _set_status_pill(self, label: str, fg: str, bg: str) -> None:
        update_badge(self.lbl_status_pill, label, fg, bg)

    def _update_status_badge(self, snap: dict) -> None:
        state = snap.get('tray_state', 'ready')
        label = snap.get('tray_label', 'Pronto')
        fg, bg = self._badge_colors_for_tray_state(state)
        self._set_status_pill(label, fg, bg)

    @staticmethod
    def _set_button_primary(btn: QPushButton, is_primary: bool) -> None:
        target = 'PrimaryButton' if is_primary else ''
        if btn.objectName() != target:
            btn.setObjectName(target)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _is_setup_strip_expanded(self) -> bool:
        return self._setup_strip_visible and not self._setup_strip_collapsed

    def _setup_step_visible_in_strip(self, step_id: str) -> bool:
        if not self._is_setup_strip_expanded():
            return False
        return any(s['id'] == step_id and not s['done'] for s in self._setup_steps)

    def _toggle_setup_strip(self) -> None:
        if not self._setup_collapsible:
            return
        self._setup_strip_collapsed = not self._setup_strip_collapsed
        if self._setup_steps:
            self._apply_setup_checklist(self._setup_steps)
        if not self._busy and self.snapshot and self._setup_strip_collapsed:
            self.lbl_subtitle.setText(self.snapshot.get('headline') or '')
        self._sync_next_primary_buttons()
        if self.snapshot:
            self._update_banner(self.snapshot)
            self._update_footer(self.snapshot)

    def _sync_next_primary_buttons(self) -> None:
        strip_owns_primary = self._is_setup_strip_expanded() and any(not s['done'] for s in self._setup_steps)
        self._set_button_primary(self.btn_publish, not strip_owns_primary)
        if self.next_empty_card.buttons:
            self._set_button_primary(self.next_empty_card.buttons[0], not strip_owns_primary)

    def _update_banner(self, snap: dict) -> None:
        block = snap.get('blocking_reason')
        if block and block.get('code') == 'uncertain_attempt':
            self.banner.show_message(
                f'Atenção: {block["filename"]} ({block.get("started_hhmm") or ""}) — {block["message"]}',
                tone='attention',
                action_text='Registrar verificação →',
                on_action=self._open_blocking_resolution,
            )
            return

        if snap.get('session_warning'):
            suppress_session_banner = False
            if not self.backend.is_demo:
                steps = self._setup_steps or self._compute_setup_steps(snap)
                account_done = any(s['id'] == 'account' and s['done'] for s in steps)
                session_in_strip = self._setup_step_visible_in_strip('session')
                suppress_session_banner = (not account_done) or session_in_strip
            if not suppress_session_banner:
                self.banner.show_message(
                    snap['session_warning'],
                    tone='attention',
                    action_text='Entrar no Instagram',
                    on_action=self.trigger_login,
                )
                return

        if not self.tray_available:
            self.banner.show_message(
                'Bandeja do sistema indisponível neste ambiente; mantendo a janela principal acessível.',
                tone='attention',
            )
        else:
            self.banner.hide_banner()

    def _compute_setup_steps(self, snap: dict) -> list[dict]:
        setup = snap.get('setup_state') or {}
        username = str(setup.get('username') or '').strip()
        user_valid = bool(setup.get('user_valid'))
        pwd_ok = user_valid and bool(setup.get('has_password'))
        account_done = user_valid and pwd_ok
        if account_done:
            account_detail = f'@{username} · Senha guardada no cofre do Windows'
        elif user_valid:
            account_detail = f'@{username} · Guarde a senha no cofre do Windows.'
        else:
            account_detail = 'Informe seu usuário e senha do Instagram para conectar a conta.'

        session_done = bool(snap.get('session_ready'))
        session_detail = (
            'Sessão validada neste computador.'
            if session_done
            else 'Valide o login com suporte a código 2FA direto no aplicativo.'
        )

        cand = snap.get('next_candidate')
        mp4_count = int(setup.get('mp4_count') or 0)
        videos_done = cand is not None or mp4_count > 0
        if videos_done:
            videos_detail = f'{max(1, mp4_count)} vídeo(s) MP4 no cache local.'
        else:
            videos_detail = 'Nenhum vídeo MP4 no cache local ainda.'

        sched = snap.get('schedule') or {}
        post_time = str(setup.get('post_time') or '09:00')
        if not sched.get('supported', True):
            sched_done = True
            sched_detail = 'Agendamento automático disponível apenas no Windows.'
        elif sched.get('exists') and sched.get('enabled'):
            sched_done = True
            sched_detail = f'Agendamento diário ativo ({post_time}).'
        elif sched.get('exists'):
            sched_done = False
            sched_detail = f'Agendamento diário está desativado ({post_time}).'
        else:
            sched_done = False
            sched_detail = f'Agendamento diário ainda não registrado ({post_time}).'

        return [
            {'id': 'account', 'done': account_done, 'detail': account_detail},
            {'id': 'session', 'done': session_done, 'detail': session_detail},
            {'id': 'videos', 'done': videos_done, 'detail': videos_detail},
            {'id': 'schedule', 'done': sched_done, 'detail': sched_detail},
        ]

    def _apply_setup_checklist(self, steps: list[dict]) -> None:
        done_count = sum(1 for s in steps if s['done'])
        account_done = any(s['id'] == 'account' and s['done'] for s in steps)
        self._setup_account_done = account_done

        required_pending = any(not s['done'] for s in steps if s['id'] != 'schedule')
        self._setup_collapsible = not required_pending
        if not self._setup_collapsible:
            self._setup_strip_collapsed = False

        self.btn_setup_toggle.setVisible(self._setup_collapsible)
        self.btn_setup_toggle.setText('Mostrar passos' if self._setup_strip_collapsed else 'Recolher')
        self.setup_body.setVisible(not self._setup_strip_collapsed)
        if self._setup_strip_collapsed:
            self.lbl_setup_subtitle.setText(
                f'{done_count} de {len(steps)} etapas concluídas · Agendamento diário opcional pendente.'
            )
        else:
            self.lbl_setup_subtitle.setText(
                'Conclua os passos abaixo para ativar a publicação automática no Windows.'
            )

        if not self._busy and not self._setup_strip_collapsed:
            self.lbl_subtitle.setText(f'Configuração inicial pendente · {done_count} de {len(steps)} etapas concluídas')

        first_pending_seen = False
        for step in steps:
            row_info = self._setup_rows[step['id']]
            done = bool(step['done'])
            is_next = (not done) and (not first_pending_seen)
            if not done:
                first_pending_seen = True

            detail_txt = step['detail']
            if step['id'] == 'session' and not done and not account_done:
                detail_txt = 'Salve usuário e senha na etapa 1 para liberar o login.'
            row_info['detail'].setText(detail_txt)
            row_info['badge'].setVisible(done)
            btn: QPushButton = row_info['button']
            btn.setVisible(not done)
            step_enabled = (not self._busy) and (step['id'] != 'session' or account_done)
            btn.setEnabled(step_enabled)
            self._set_button_primary(btn, is_next)

            ind: QLabel = row_info['indicator']
            if done:
                ind.setText('✓')
                ind.setStyleSheet(
                    f'background-color: {PALETTE["success_bg"]}; color: {PALETTE["success"]}; '
                    f'border: 1px solid {PALETTE["success"]}; border-radius: 16px; font-weight: 700;'
                )
                row_info['row'].setStyleSheet('QWidget#Row { background-color: transparent; }')
            elif is_next:
                ind.setText(row_info['num'])
                ind.setStyleSheet(
                    f'background-color: {PALETTE["tint"]}; color: {PALETTE["primary"]}; '
                    f'border: 1px solid {PALETTE["primary"]}; border-radius: 16px; font-weight: 700;'
                )
                row_info['row'].setStyleSheet(f'QWidget#Row {{ background-color: {PALETTE["surface_alt"]}; }}')
            else:
                ind.setText(row_info['num'])
                ind.setStyleSheet(
                    f'background-color: {PALETTE["surface_alt"]}; color: {PALETTE["text_secondary"]}; '
                    f'border: 1px solid {PALETTE["border"]}; border-radius: 16px; font-weight: 600;'
                )
                row_info['row'].setStyleSheet('QWidget#Row { background-color: transparent; }')

    def _update_next_tab(self, snap: dict) -> None:
        cand = snap.get('next_candidate')
        block = snap.get('blocking_reason')
        today_posted = snap.get('today_status') == 'posted'
        sync_info = snap.get('last_sync') or {}
        sync_txt = f'Última atualização: {sync_info.get("last_success_local") or "não registrada"}'
        if sync_info.get('stale'):
            sync_txt += ' (em cache — última tentativa falhou)'
        self.lbl_next_sync.setText(sync_txt)

        if self.backend.is_demo:
            self._setup_steps = []
            self._setup_strip_visible = False
            self._setup_strip_collapsed = False
            self._setup_collapsible = False
            self._setup_account_done = False
            self.setup_card.setVisible(False)
        else:
            steps = self._compute_setup_steps(snap)
            self._setup_steps = steps
            incomplete_steps = any(not s['done'] for s in steps)
            self._setup_strip_visible = incomplete_steps
            if incomplete_steps:
                self.setup_card.setVisible(True)
                self._apply_setup_checklist(steps)
            else:
                self._setup_strip_collapsed = False
                self._setup_collapsible = False
                self._setup_account_done = any(s['id'] == 'account' and s['done'] for s in steps)
                self.setup_card.setVisible(False)
        self._sync_next_primary_buttons()

        if cand is None:
            self._last_rendered_thumb_key = None
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText('Sem vídeo')
            self.lbl_duration.setText('')
            empty_state = snap.get('tray_state') or 'no_videos'
            if empty_state == 'ready':
                empty_state = 'no_videos'
            fg, bg = self._badge_colors_for_tray_state(empty_state)
            update_badge(self.lbl_next_badge, 'FILA', fg, bg)
            empty_msg = (snap.get('queue') or {}).get('empty_message') or 'Nenhum vídeo elegível'
            self.lbl_next_title.setText(empty_msg)
            self.lbl_next_account.setText(f'Conta de destino: @{snap.get("account", "")}')
            self.lbl_next_pos.setText('')
            self.lbl_media_status.setText('Sem arquivo para validar')
            self.lbl_media_status.setStyleSheet(f'font-weight: 700; color: {PALETTE["text_secondary"]};')
            self.lbl_media_detail.setText('Adicione vídeos MP4 no cache ou clique em Atualizar fila.')
            self.next_empty_card.set_content(
                empty_msg,
                'Adicione arquivos .mp4 na pasta de vídeos ou clique em Atualizar fila para carregar a rodada.',
            )
            self.next_empty_card.setVisible(True)
            self.btn_watch.setEnabled(False)
            self.btn_frame.setEnabled(False)
            self.btn_publish.setEnabled(False)
            self.lbl_confirm_hint.setText('Publicação indisponível: não há vídeo elegível na fila.')
            self.lbl_framed_active.setVisible(False)
            return

        self.next_empty_card.setVisible(False)

        use_framed = self.active_framed_copy is not None and self.framed_thumb is not None and not self.framed_thumb.isNull()
        active_thumb = self.framed_thumb if use_framed else self.current_thumb
        active_thumb_key = self._framed_thumb_key if use_framed else self._current_thumb_key
        render_key = (('framed' if use_framed else 'orig'), active_thumb_key) if active_thumb and not active_thumb.isNull() else None
        if active_thumb and not active_thumb.isNull():
            if render_key is None or render_key != self._last_rendered_thumb_key or self.lbl_thumb.pixmap().isNull():
                self.lbl_thumb.setPixmap(self._get_scaled_pixmap(active_thumb, active_thumb_key, 216, 384))
                self._last_rendered_thumb_key = render_key
        else:
            self._last_rendered_thumb_key = None
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText('Prévia local\nindisponível')

        mc = cand['media_check']
        dur = mc.get('duration') or 0.0
        self.lbl_duration.setText(f'00:{int(dur):02d}' if dur < 60 else f'{int(dur)}s')
        fg, bg = self._badge_colors_for_tray_state(snap.get('tray_state', 'ready'))
        update_badge(self.lbl_next_badge, snap.get('tray_label', 'PRÓXIMO').upper(), fg, bg)
        self.lbl_next_title.setText(cand['filename'])
        self.lbl_next_account.setText(f'Conta de destino  @{cand["account"]}')
        self.lbl_next_pos.setText(f'Vídeo {cand["position"]} de {cand["total_in_cycle"]}  ·  Rodada {cand["cycle_id"]}')

        if self.active_framed_copy is not None:
            self.lbl_media_status.setText('Cópia local 9:16 pronta')
            self.lbl_media_status.setStyleSheet(f'font-weight: 700; color: {PALETTE["success"]};')
            mode_pt = 'Encaixar' if self.active_framed_copy.mode == 'fit' else 'Preencher'
            self.lbl_media_detail.setText(
                f'{mode_pt} · {self.active_framed_copy.width} × {self.active_framed_copy.height} · pronto para envio'
            )
            self.lbl_framed_active.setText('Cópia local pronta para envio confirmado (original intacto).')
            self.lbl_framed_active.setVisible(True)
            media_ready = True
        else:
            self.lbl_framed_active.setVisible(False)
            if mc['ok']:
                self.lbl_media_status.setText('Vídeo verificado')
                self.lbl_media_status.setStyleSheet(f'font-weight: 700; color: {PALETTE["success"]};')
                media_ready = True
            elif mc['status'] == 'warning':
                self.lbl_media_status.setText('Precisa de enquadramento 9:16')
                self.lbl_media_status.setStyleSheet(f'font-weight: 700; color: {PALETTE["attention"]};')
                media_ready = False
            else:
                self.lbl_media_status.setText('Bloqueado na validação local')
                self.lbl_media_status.setStyleSheet(f'font-weight: 700; color: {PALETTE["danger"]};')
                media_ready = False
            self.lbl_media_detail.setText(mc.get('summary') or '')

        file_ok = Path(cand['path']).is_file()
        session_ok = self.backend.is_demo or bool(snap.get('session_ready'))
        self.btn_watch.setEnabled(not self._busy and not self._framing_busy and file_ok)
        self.btn_frame.setEnabled(
            not self._busy
            and not self._framing_busy
            and file_ok
            and mc.get('duration', 0) >= 1
            and mc.get('duration', 0) <= 60
        )
        can_publish = (
            not self._busy
            and not self._framing_busy
            and file_ok
            and media_ready
            and session_ok
            and not today_posted
            and (block is None or block.get('code') != 'uncertain_attempt')
        )
        self.btn_publish.setEnabled(can_publish)
        if can_publish:
            self.lbl_confirm_hint.setText('Você confirma o vídeo e a conta antes de enviar.')
        elif self._busy:
            self.lbl_confirm_hint.setText('Aguarde a operação atual terminar para publicar.')
        elif self._framing_busy:
            self.lbl_confirm_hint.setText('Aguarde o enquadramento terminar para publicar.')
        elif block is not None and block.get('code') == 'uncertain_attempt':
            self.lbl_confirm_hint.setText('Publicação bloqueada: confirme primeiro a tentativa incerta no aviso acima.')
        elif today_posted:
            self.lbl_confirm_hint.setText('Já existe um Story publicado hoje; o próximo envio será liberado amanhã.')
        elif not file_ok:
            self.lbl_confirm_hint.setText('Publicação indisponível: o arquivo de vídeo não foi encontrado no cache.')
        elif not media_ready and mc.get('status') == 'warning':
            self.lbl_confirm_hint.setText('Publicação bloqueada: use "Enquadrar 9:16" para ajustar o vídeo antes de enviar.')
        elif not media_ready:
            detail = mc.get('summary') or 'verifique o arquivo de mídia.'
            self.lbl_confirm_hint.setText(f'Publicação bloqueada na validação local: {detail}')
        elif not session_ok:
            self.lbl_confirm_hint.setText('Publicação bloqueada: entre no Instagram para validar a sessão antes de enviar.')
        else:
            self.lbl_confirm_hint.setText('Publicação indisponível no momento.')

    def _clear_layout(self, lay: QVBoxLayout) -> None:
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()

    def _update_queue_tab(self, snap: dict) -> None:
        q = snap.get('queue') or {}
        cyc = snap.get('cycle')
        sync_info = snap.get('last_sync') or {}
        header_sig = (
            cyc,
            sync_info.get('last_success_local'),
            bool(sync_info.get('stale')),
            q.get('empty_message'),
        )
        if header_sig != self._last_queue_header_sig:
            self._last_queue_header_sig = copy.deepcopy(header_sig)
            sync_txt = f'Última atualização: {sync_info.get("last_success_local") or "não registrada"}'
            if sync_info.get('stale'):
                sync_txt += ' (dados em cache — última tentativa falhou)'
            if cyc:
                self.lbl_queue_header.setText(
                    f'Rodada {cyc["id"]} · {cyc["remaining"]} restante(s) · {cyc["completed"]} publicado(s). {sync_txt}'
                )
            else:
                self.lbl_queue_header.setText(f'{q.get("empty_message") or "Sem rodada ativa"}. {sync_txt}')

        queue_list_sig = (
            q.get('remaining') or [],
            q.get('unavailable') or [],
            q.get('pending_next_cycle') or [],
            q.get('empty_message'),
        )
        if queue_list_sig == self._last_queue_list_sig:
            return
        self._last_queue_list_sig = copy.deepcopy(queue_list_sig)
        self._clear_layout(self.queue_list_container)
        self._queue_sync_buttons.clear()

        for idx, item in enumerate(q.get('remaining') or []):
            card = QFrame()
            card.setObjectName('CardAlt')
            lay = QHBoxLayout(card)
            pos_lbl = QLabel(f'{item["position"]:02d}')
            pos_lbl.setStyleSheet(
                f'font-weight: 700; color: {PALETTE["primary"] if idx == 0 else PALETTE["text_secondary"]};'
            )
            name_lbl = QLabel(item['filename'])
            name_lbl.setWordWrap(True)
            name_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            status_lbl = QLabel('Próximo' if idx == 0 else ('No cache' if item['file_exists'] else 'Arquivo ausente'))
            status_lbl.setObjectName('Muted')
            lay.addWidget(pos_lbl)
            lay.addWidget(name_lbl, 1)
            lay.addWidget(status_lbl)
            self.queue_list_container.addWidget(card)

        unavail = q.get('unavailable') or []
        if unavail:
            hdr = QLabel('Indisponíveis nesta rodada:')
            hdr.setObjectName('SectionTitle')
            self.queue_list_container.addWidget(hdr)
            for item in unavail:
                lbl = QLabel(f'  {item["position"]:02d} · {item["filename"]} (indisponível)')
                lbl.setObjectName('Muted')
                lbl.setWordWrap(True)
                lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                self.queue_list_container.addWidget(lbl)

        pending = q.get('pending_next_cycle') or []
        if pending:
            hdr = QLabel('Entram na próxima rodada:')
            hdr.setObjectName('SectionTitle')
            self.queue_list_container.addWidget(hdr)
            for item in pending:
                lbl = QLabel(f'  • {item["filename"]}')
                lbl.setObjectName('Muted')
                lbl.setWordWrap(True)
                lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                self.queue_list_container.addWidget(lbl)

        if not (q.get('remaining') or []) and not unavail and not pending:
            empty_card = EmptyStateCard(
                q.get('empty_message') or 'Fila vazia',
                'Adicione vídeos .mp4 na pasta local ou clique em Atualizar fila para montar a fila.',
                actions=[
                    ('Atualizar fila', self.trigger_sync, True),
                    ('Abrir pasta de vídeos', self._open_video_folder, False),
                ],
            )
            self.queue_list_container.addWidget(empty_card)
            if empty_card.buttons:
                empty_card.buttons[0].setEnabled(not self._busy)
                self._queue_sync_buttons.append(empty_card.buttons[0])

    def _update_history_tab(self, snap: dict) -> None:
        hist = snap.get('history') or {}
        items = hist.get('items') or []
        has_filter = (self.cmb_status.currentData() or 'all') != 'all' or bool(self._selected_history_date_iso())
        total = int(hist.get('total') or 0)
        psize = max(1, int(hist.get('page_size') or 10))
        history_sig = (items, total, psize, self.history_page, has_filter)
        if history_sig == self._last_history_sig:
            return
        self._last_history_sig = copy.deepcopy(history_sig)
        self._history_resolve_buttons.clear()

        # Remove todos widgets exceto o stretch final
        while self.history_list_layout.count() > 1:
            item = self.history_list_layout.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()

        if not items:
            has_filter = (self.cmb_status.currentData() or 'all') != 'all' or self.chk_date_filter.isChecked()
            if has_filter:
                empty_card = EmptyStateCard(
                    'Nenhuma tentativa encontrada para este filtro.',
                    'Ajuste a situação ou a data selecionada, ou limpe os filtros para ver todo o histórico.',
                    actions=[('Limpar filtros', self._clear_history_filters, False)],
                )
            else:
                empty_card = EmptyStateCard(
                    'Nenhuma tentativa registrada ainda.',
                    'Quando um Story for publicado ou tentado, o histórico aparecerá aqui.',
                )
            self.history_list_layout.insertWidget(0, empty_card)
        for row_idx, item in enumerate(items):
            card = QFrame()
            card.setObjectName('CardAlt')
            lay = QVBoxLayout(card)
            top = QHBoxLayout()
            st = item['status']
            if st == 'posted':
                fg, bg = PALETTE['success'], PALETTE['success_bg']
            elif st in ('unknown', 'claimed'):
                fg, bg = PALETTE['attention'], PALETTE['attention_bg']
            elif st == 'failed':
                fg, bg = PALETTE['danger'], PALETTE['danger_bg']
            else:
                fg, bg = PALETTE['text_secondary'], PALETTE['surface']
            top.addWidget(make_badge(item['status_label'], fg, bg))
            top.addStretch(1)
            ts_lbl = QLabel(f'{item["origin_label"]} · {item.get("observed_at_local") or item.get("started_at_local") or item["local_day"]}')
            ts_lbl.setObjectName('Muted')
            ts_lbl.setWordWrap(True)
            top.addWidget(ts_lbl)
            lay.addLayout(top)

            fname_lbl = QLabel(item['filename'])
            fname_lbl.setStyleSheet('font-weight: 600;')
            fname_lbl.setWordWrap(True)
            fname_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lay.addWidget(fname_lbl)

            if item.get('error_message'):
                err_lbl = QLabel(item['error_message'])
                err_lbl.setObjectName('Muted')
                err_lbl.setWordWrap(True)
                lay.addWidget(err_lbl)
            elif st == 'posted':
                is_manual_confirmed = item.get('story_pk') == pipeline.MANUAL_POSTED_STORY_PK
                posted_lbl = QLabel('Confirmado manualmente' if is_manual_confirmed else 'Publicado no Instagram')
                posted_lbl.setObjectName('Muted')
                posted_lbl.setWordWrap(True)
                lay.addWidget(posted_lbl)

            if st in ('unknown', 'claimed'):
                btn_res = QPushButton('Registrar verificação →')
                btn_res.setObjectName('PrimaryButton')
                btn_res.setEnabled(not self._busy)
                btn_res.clicked.connect(lambda _=False, att=item: self._open_resolve_dialog(att))
                self._history_resolve_buttons.append(btn_res)
                lay.addWidget(btn_res, 0, Qt.AlignmentFlag.AlignLeft)
            elif item.get('can_retry_manual'):
                btn_retry = QPushButton('Ir para Próximo (nova confirmação)')
                btn_retry.clicked.connect(lambda: self.show_tab('next'))
                lay.addWidget(btn_retry, 0, Qt.AlignmentFlag.AlignLeft)

            tech_parts = [f'Registro {item["id"]}']
            if item.get('framing_mode'):
                fmode = 'Encaixar' if item['framing_mode'] == 'fit' else 'Preencher'
                tech_parts.append(f'Cópia local 9:16 aplicada ({fmode})')
            if item.get('story_pk'):
                if item['story_pk'] == pipeline.MANUAL_POSTED_STORY_PK:
                    tech_parts.append('Confirmação manual registrada')
                else:
                    tech_parts.append(f'Story ID: {item["story_pk"]}')
            lay.addWidget(
                TechnicalDetailsDisclosure(
                    ' · '.join(tech_parts),
                    align_right=True,
                    accessible_name=f'Detalhes técnicos de {item["filename"]}',
                )
            )

            self.history_list_layout.insertWidget(row_idx, card)

        total = int(hist.get('total') or 0)
        psize = max(1, int(hist.get('page_size') or 10))
        total_pages = max(1, (total + psize - 1) // psize)
        self.lbl_page.setText(f'Página {self.history_page} de {total_pages} ({total} itens)')
        self.btn_prev_page.setEnabled(self.history_page > 1)
        self.btn_next_page.setEnabled(self.history_page < total_pages)

    def _update_footer(self, snap: dict) -> None:
        sched = snap.get('schedule') or {}
        schedule_in_strip = (not self.backend.is_demo) and self._setup_step_visible_in_strip('schedule')
        if sched.get('exists'):
            estado = 'Ativo' if sched.get('enabled') else 'Desabilitado'
            txt = (
                f'Agendamento diário: {estado} · '
                f'Próxima: {sched.get("next_run_at") or "—"} · Última: {sched.get("last_run_at") or "—"}'
            )
            if sched.get('timezone_mismatch'):
                txt += ' · ATENÇÃO: fuso horário do Windows diverge de Brasília!'
            self.btn_register_task.setVisible(not bool(sched.get('enabled')) and not schedule_in_strip)
        elif sched.get('supported'):
            txt = 'Agendamento diário: não registrado'
            self.btn_register_task.setVisible(not schedule_in_strip)
        else:
            txt = 'Agendamento diário: indisponível fora do Windows.'
            self.btn_register_task.setVisible(False)
        self.lbl_schedule.setText(txt)

        self.chk_startup.blockSignals(True)
        self.chk_startup.setChecked(bool(sched.get('start_with_windows')))
        self.chk_startup.blockSignals(False)

    def _on_startup_toggled(self, checked: bool) -> None:
        try:
            self.backend.startup_toggle_fn(checked)
        except Exception as exc:  # noqa: BLE001  # UI boundary: warn user on startup preference error
            self.chk_startup.blockSignals(True)
            self.chk_startup.setChecked(not checked)
            self.chk_startup.blockSignals(False)
            QMessageBox.warning(self, 'Inicialização', f'Não foi possível alterar a preferência: {exc}')

    def _selected_history_date_iso(self) -> str:
        if not self.chk_date_filter.isChecked():
            return ''
        qd = self.date_filter_edit.date()
        return date(qd.year(), qd.month(), qd.day()).isoformat()

    def _on_date_filter_toggled(self, checked: bool) -> None:
        self.date_filter_edit.setEnabled(checked)

    def _clear_history_filters(self) -> None:
        self.cmb_status.blockSignals(True)
        self.cmb_status.setCurrentIndex(0)
        self.cmb_status.blockSignals(False)
        self.chk_date_filter.blockSignals(True)
        self.chk_date_filter.setChecked(False)
        self.chk_date_filter.blockSignals(False)
        self.date_filter_edit.setEnabled(False)
        self.lbl_history_filter_error.setText('')
        self.lbl_history_filter_error.setVisible(False)
        self.history_page = 1
        self.refresh_history()

    def _reset_history_page_and_refresh(self) -> None:
        self.lbl_history_filter_error.setText('')
        self.lbl_history_filter_error.setVisible(False)
        self.history_page = 1
        self.refresh_history()

    def _open_video_folder(self) -> None:
        try:
            self.backend.video_dir.mkdir(parents=True, exist_ok=True)
            self.backend.open_video_fn(self.backend.video_dir)
        except Exception as exc:  # noqa: BLE001  # UI boundary: warn user on video folder open failure
            QMessageBox.warning(self, 'Pasta de vídeos', f'Não foi possível abrir a pasta de vídeos: {exc}')

    def _prev_history_page(self) -> None:
        if self.history_page > 1:
            self.history_page -= 1
            self.refresh_history()

    def _next_history_page(self) -> None:
        self.history_page += 1
        self.refresh_history()

    def _open_local_video(self) -> None:
        cand = self.snapshot.get('next_candidate')
        if not cand:
            return
        target = self.active_framed_copy.copy_path if self.active_framed_copy else Path(cand['path'])
        if target.is_file():
            self.backend.open_video_fn(target)

    def _open_framing_dialog(self) -> None:
        if self._busy or self._framing_busy:
            return
        cand = self.snapshot.get('next_candidate')
        if not cand:
            return
        framed_dir = self.backend.work_dir / 'framed'
        dlg = FramingDialog(
            Path(cand['path']),
            cand['filename'],
            cand['sha256'],
            cand['media_check'],
            self.current_thumb,
            out_dir=framed_dir,
            open_video_fn=self.backend.open_video_fn,
            parent=self,
        )
        if dlg.exec() == FramingDialog.DialogCode.Accepted and dlg.result_copy is not None:
            framed_copy = dlg.result_copy
            self.active_framed_copy = framed_copy
            self.framed_thumb = None
            self._framing_busy = True
            self.framing_progress_bar.start('Atualizando prévia do vídeo enquadrado…', cancellable=False)
            self._update_next_tab(self.snapshot)

            def _postprocess() -> dict:
                thumb_file = self.backend.load_framed_thumb(framed_copy)
                cleanup_abandoned_copies(
                    framed_dir,
                    protected_paths={framed_copy.copy_path},
                    protected_hashes=self.backend.protected_framed_hashes(),
                )
                return {'thumb_file': thumb_file, 'framed_copy': framed_copy}

            self._run_worker(
                _postprocess,
                self._on_framing_postprocess_done,
                self._on_framing_postprocess_failed,
            )

    def _on_framing_postprocess_done(self, res: dict) -> None:
        self._framing_busy = False
        self.framing_progress_bar.stop()
        framed_copy = res.get('framed_copy')
        thumb_file = res.get('thumb_file')
        if self.active_framed_copy == framed_copy:
            self.framed_thumb, self._framed_thumb_key = self._load_cached_pixmap(thumb_file)
        if self.snapshot:
            self._update_next_tab(self.snapshot)

    def _on_framing_postprocess_failed(self, msg: str) -> None:
        self._framing_busy = False
        self.framing_progress_bar.stop()
        if self.snapshot:
            self._update_next_tab(self.snapshot)
        QMessageBox.warning(self, 'Prévia enquadrada', f'Não foi possível atualizar a prévia local: {msg}')

    def _open_publish_confirmation(self) -> None:
        if self._busy:
            return
        cand = self.snapshot.get('next_candidate')
        if not cand:
            return
        framed_at_open = self.active_framed_copy
        pause_state = self.snapshot.get('pause') or {}
        confirm_thumb = (
            self.framed_thumb
            if (framed_at_open is not None and self.framed_thumb and not self.framed_thumb.isNull())
            else self.current_thumb
        )
        dlg = ConfirmPublishDialog(
            cand,
            confirm_thumb,
            framed_copy=framed_at_open,
            pause_state=pause_state,
            parent=self,
        )
        if dlg.exec() != ConfirmPublishDialog.DialogCode.Accepted:
            return

        current_cand = self.snapshot.get('next_candidate')
        if (
            not current_cand
            or current_cand.get('identity') != cand.get('identity')
            or self.active_framed_copy != framed_at_open
        ):
            QMessageBox.warning(
                self,
                'Atenção',
                'O vídeo ou enquadramento mudou após a prévia. Confira novamente antes de enviar.',
            )
            return

        identity = dict(cand['identity'])
        if framed_at_open is not None:
            identity['framed_copy_path'] = str(framed_at_open.copy_path)
            identity['framed_copy_sha256'] = framed_at_open.copy_sha256
            identity['framing_mode'] = framed_at_open.mode

        allow_pause = bool(pause_state.get('active'))
        if not self._set_busy(True, 'Enviando vídeo confirmado…', op_id='publish', publishing=True):
            return
        self._run_worker(
            lambda: self.backend.publish(identity, allow_during_pause=allow_pause),
            self._on_publish_done,
        )

    def _on_publish_done(self, res: dict) -> None:
        self._set_busy(False)
        if res.get('ok'):
            self.active_framed_copy = None
            self.framed_thumb = None
            self._framed_thumb_key = None
            self.ui_controller.notify_feedback(res.get('message') or 'Story publicado.')
        else:
            QMessageBox.warning(self, 'Atenção', res.get('message') or 'Não foi possível concluir a publicação.')
        self.refresh_snapshot()

    def trigger_sync(self) -> None:
        if not self._set_busy(True, 'Atualizando fila…', op_id='sync', syncing=True):
            return
        self._run_worker(self.backend.sync_now, self._on_sync_done)

    def _on_sync_done(self, res: dict) -> None:
        self._set_busy(False)
        if not res.get('ok'):
            QMessageBox.warning(self, 'Atualização da fila', res.get('message') or 'Falha ao atualizar fila.')
        else:
            msg = res.get('message') or 'Fila atualizada com sucesso.'
            self.ui_controller.notify_feedback(msg)
        self.refresh_snapshot()

    def trigger_pause_or_resume(self) -> None:
        if self._busy:
            return
        pause = self.snapshot.get('pause') or {}
        if pause.get('active'):
            if not self._set_busy(True, 'Retomando agendamento…', op_id='resume'):
                return
            self._run_worker(self.backend.resume, self._on_resume_done)
            return
        dlg = PauseDialog(self.backend.clock.local_now(), stories.POST_TIME, parent=self)
        if dlg.exec() == PauseDialog.DialogCode.Accepted:
            day_iso = dlg.selected_iso_day()
            if not self._set_busy(True, 'Salvando pausa do agendamento…', op_id='pause'):
                return
            self._run_worker(lambda: self.backend.pause_until(day_iso), self._on_pause_done)

    def _on_resume_done(self, _res: dict) -> None:
        self._set_busy(False)
        self.ui_controller.notify_feedback('Agendamento retomado. Nenhum vídeo foi publicado agora.')
        self.refresh_snapshot()

    def _on_pause_done(self, res: dict) -> None:
        self._set_busy(False)
        until = res.get('pause_until_display') if isinstance(res, dict) else ''
        msg = f'Agendamento pausado até {until}.' if until else 'Agendamento pausado.'
        self.ui_controller.notify_feedback(msg)
        self.refresh_snapshot()

    def trigger_login(self) -> None:
        if self._busy:
            return
        if not confirm_instagram_login(self):
            return
        if not self._set_busy(True, 'Entrando no Instagram…', op_id='login'):
            return
        self._run_worker(self.backend.health_service.login, self._on_login_done)

    def _on_login_done(self, result: object) -> None:
        self._set_busy(False)
        if isinstance(result, health.CheckResult) and result.status != health.OK:
            msg = '\n\n'.join(part for part in (result.detail, result.fix) if part) or 'Não foi possível entrar no Instagram.'
            QMessageBox.warning(self, 'Login no Instagram', msg)
        else:
            ok_msg = (
                result.detail
                if isinstance(result, health.CheckResult) and result.detail
                else 'Login no Instagram validado e sessão salva.'
            )
            self.ui_controller.notify_feedback(ok_msg)
        self.diag_tab.run_offline()
        self.refresh_snapshot()

    def trigger_register_task(self) -> None:
        if not self._set_busy(True, 'Ativando agendamento diário no Windows…', op_id='register_task'):
            return
        self._run_worker(self.backend.health_service.register_task, self._on_register_task_done)

    def _on_register_task_done(self, result: object) -> None:
        self._set_busy(False)
        ok, message = result if isinstance(result, tuple) else (False, 'Falha ao ativar agendamento.')
        if ok:
            self.ui_controller.notify_feedback(str(message) or 'Agendamento diário ativado no Windows.')
        else:
            QMessageBox.warning(self, 'Agendamento do Windows', str(message))
        self.refresh_snapshot()
        self.diag_tab._start(
            lambda: self.backend.health_service.offline(include_schedule=True),
            self.diag_tab._show_results,
            status_text='Verificando agendamento…',
            update_subtitle=False,
            acquire_global_lock=False,
        )

    def _open_blocking_resolution(self) -> None:
        block = self.snapshot.get('blocking_reason') or {}
        attempt_id = block.get('attempt_id')
        for item in (self.snapshot.get('history') or {}).get('items') or []:
            if item['id'] == attempt_id:
                self._open_resolve_dialog(item)
                return
        if attempt_id is not None:
            self._open_resolve_dialog({
                'id': attempt_id,
                'filename': block.get('filename', ''),
                'local_day': block.get('local_day', ''),
                'started_hhmm': block.get('started_hhmm', ''),
                'origin_label': block.get('origin_label', 'Legado'),
            })
            return
        self.show_tab('history')

    def _open_resolve_dialog(self, attempt: dict) -> None:
        if self._busy:
            return
        dlg = ResolveAttemptDialog(attempt, parent=self)
        if dlg.exec() == ResolveAttemptDialog.DialogCode.Accepted and dlg.chosen_resolution:
            attempt_id = attempt['id']
            resolution = dlg.chosen_resolution
            if not self._set_busy(True, 'Registrando verificação…', op_id='resolve'):
                return
            self._run_worker(lambda: self.backend.resolve(attempt_id, resolution), self._on_resolve_done)

    def _on_resolve_done(self, res: dict) -> None:
        self._set_busy(False)
        if isinstance(res, dict) and res.get('ok') is False:
            QMessageBox.warning(self, 'Verificação', res.get('message') or 'Não foi possível registrar a verificação.')
        else:
            msg = res.get('message') if isinstance(res, dict) else ''
            self.ui_controller.notify_feedback(msg or 'Verificação registrada.')
        self.refresh_snapshot()

    def _set_busy(
        self,
        busy: bool,
        status_text: str | None = None,
        *,
        op_id: str = 'main',
        publishing: bool = False,
        syncing: bool = False,
    ) -> bool:
        if busy:
            pill_label = 'Em envio' if publishing else ('Sincronizando' if syncing else None)
            tray_state = 'publishing' if publishing else None
            tray_label = 'Em envio' if publishing else None
            return self.ui_controller.begin_operation(
                op_id,
                status_text or 'Processando em segundo plano…',
                pill_label=pill_label,
                tray_state=tray_state,
                tray_label=tray_label,
                show_main_progress=True,
                update_subtitle=True,
            )
        self.ui_controller.end_operation()
        return True

    def _on_busy_changed(self, busy: bool) -> None:
        self.btn_sync.setEnabled(not busy)
        self.btn_pause.setEnabled(not busy)
        self.btn_banner_action.setEnabled(not busy)
        self.btn_register_task.setEnabled(not busy)
        self.chk_startup.setEnabled(not busy)
        self._sync_tray_actions_enabled(busy)
        for step_id, row_info in getattr(self, '_setup_rows', {}).items():
            row_info['button'].setEnabled(
                (not busy) and (step_id != 'session' or getattr(self, '_setup_account_done', False))
            )
        for btn in self._history_resolve_buttons:
            btn.setEnabled(not busy)
        if self.next_empty_card.buttons:
            self.next_empty_card.buttons[0].setEnabled(not busy)
        for btn in self._queue_sync_buttons:
            btn.setEnabled(not busy)
        if busy:
            self.btn_watch.setEnabled(False)
            self.btn_publish.setEnabled(False)
            self.btn_frame.setEnabled(False)
            status_text = self.ui_controller.status_text
            if self.ui_controller.show_main_progress:
                self.progress_bar.start(status_text or 'Processando em segundo plano…', cancellable=False)
            if status_text and self.ui_controller.update_subtitle:
                self.lbl_subtitle.setText(status_text)
            if self.ui_controller.pill_label:
                update_badge(
                    self.lbl_status_pill,
                    self.ui_controller.pill_label,
                    PALETTE['scheduled'],
                    PALETTE['scheduled_bg'],
                )
            if self._tray is not None and self.ui_controller.tray_state:
                self._tray.setIcon(create_tray_icon(self.ui_controller.tray_state))
                self._tray.setToolTip(f'Stories Pessoal — {self.ui_controller.tray_label or "Processando"}')
        else:
            self.progress_bar.stop()
            if self.snapshot:
                self.lbl_subtitle.setText(self.snapshot.get('headline') or '')
                self._update_status_badge(self.snapshot)
                self._update_next_tab(self.snapshot)
                self._update_banner(self.snapshot)
                self._update_footer(self.snapshot)
                self._update_tray_appearance(
                    self.snapshot.get('tray_state', 'ready'),
                    f'Stories Pessoal — {self.snapshot.get("tray_label", "Pronto")}',
                )
            else:
                self.lbl_subtitle.setText('')
                self._set_status_pill('Pronto', PALETTE['success'], PALETTE['success_bg'])
                self._update_tray_appearance('ready', 'Stories Pessoal — Pronto')

    def _on_action_failed(self, msg: str) -> None:
        self._set_busy(False)
        QMessageBox.warning(self, 'Erro', msg)
        self.refresh_snapshot()


def _make_synthetic_mp4(dest: Path, width: int, height: int, color: str) -> None:
    cmd = [
        'ffmpeg', '-hide_banner', '-loglevel', 'error', '-y',
        '-f', 'lavfi', '-i', f'color=c={color}:s={width}x{height}:d=2:r=30',
        '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo',
        '-t', '2', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac',
        str(dest),
    ]
    res = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        dest.write_bytes(f'synthetic-{dest.name}'.encode())


def _create_demo_backend(tmp_dir: Path) -> AppBackend:
    """Cria banco e vídeos sintéticos isolados para o modo --demo (zero conta/mídia real)."""
    vdir = tmp_dir / 'cache'
    vdir.mkdir(parents=True, exist_ok=True)
    db_path = tmp_dir / 'demo.sqlite3'
    conn = stories.database(db_path)
    try:
        _make_synthetic_mp4(vdir / 'fim_de_tarde_demo.mp4', 1080, 1920, '#3a2d4c')
        _make_synthetic_mp4(vdir / 'praia_horizontal_demo.mp4', 1280, 720, '#26354a')
        _make_synthetic_mp4(vdir / 'depois_da_chuva_demo.mp4', 1080, 1920, '#1c332b')
    except (OSError, subprocess.SubprocessError):
        (vdir / 'fim_de_tarde_demo.mp4').write_bytes(b'demo-video-1')
        (vdir / 'praia_horizontal_demo.mp4').write_bytes(b'demo-video-2')
        (vdir / 'depois_da_chuva_demo.mp4').write_bytes(b'demo-video-3')
    stories.sync_files(conn, vdir)
    with conn:
        stories.ensure_cycle(conn)
    conn.close()
    demo_env = tmp_dir / 'demo.env'
    demo_env.write_text(
        'IG_USERNAME=conta_demo\nDRIVE_ENABLED=false\nPOST_TIME=09:00\nTIMEZONE=America/Sao_Paulo\n',
        encoding='utf-8',
    )
    demo_vault: dict[tuple[str, str], str] = {}  # cofre simulado: nada vai ao Windows
    schedule_demo = lambda: {  # noqa: E731
        'supported': True, 'task_name': 'InstagramStoriesPessoal (Demo)', 'exists': True, 'enabled': True,
        'state': 'Ready', 'last_run_at': None, 'next_run_at': '09:00 (simulado)', 'last_result': 0,
        'timezone_mismatch': False, 'stale': False, 'error': None,
    }
    demo_health = HealthService(
        env_path=demo_env, video_dir=vdir, state_dir=tmp_dir / 'state', session_path=tmp_dir / 'no_session.json',
        db_path=db_path, stories_module=None, schedule_inspector=schedule_demo,
        password_get=lambda svc, user: demo_vault.get((svc, user)),
        password_set=lambda svc, user, pwd: demo_vault.__setitem__((svc, user), pwd),
        login_fn=None, enable_active=False,
    )
    return AppBackend(
        health_service=demo_health,
        db_path=db_path,
        video_dir=vdir,
        work_dir=tmp_dir / 'work',
        thumb_dir=tmp_dir / 'thumbs',
        lock_path=tmp_dir / 'demo.lock',
        session_path=tmp_dir / 'no_session.json',
        drive_sync_fn=lambda: None,
        uploader=lambda staged, thumb, mode: type('FakeStory', (), {'pk': 'demo-story-001'})(),
        schedule_inspector=lambda: {
            'supported': True,
            'task_name': 'InstagramStoriesPessoal (Demo)',
            'exists': True,
            'enabled': True,
            'state': 'Ready',
            'last_run_at': None,
            'next_run_at': '09:00 (simulado)',
            'last_result': 0,
            'timezone_mismatch': False,
            'stale': False,
            'error': None,
        },
        startup_toggle_fn=lambda enabled: enabled,
        is_demo=True,
    )


def _install_crash_log(log_dir: Path) -> None:
    """Sem console (pythonw/exe), quedas sumiam sem rastro: grava erros e avisos fatais em logs/."""
    import faulthandler
    import traceback

    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log = open(log_dir / 'painel_erros.log', 'a', encoding='utf-8', buffering=1)
    except OSError:
        return
    faulthandler.enable(log)

    def _write(text: str) -> None:
        with contextlib.suppress(OSError):
            log.write(f'[{datetime.now().isoformat(timespec="seconds")}] {text}\n')

    def _excepthook(exc_type, exc, tb) -> None:
        _write('Exceção não tratada:\n' +''.join(traceback.format_exception(exc_type, exc, tb)))

    def _qt_messages(mode, _context, message) -> None:
        if 'QThread' in message or 'fatal' in str(mode).lower() or 'critical' in str(mode).lower():
            _write(f'Qt {mode}: {message}')

    sys.excepthook = _excepthook
    qInstallMessageHandler(_qt_messages)


def run_gui(*, minimized: bool = False, demo: bool = False) -> int:
    if not demo:
        _install_crash_log(stories.ROOT / 'logs')
    inst = QApplication.instance()
    app = inst if isinstance(inst, QApplication) else QApplication(sys.argv)
    app.setApplicationName('Stories Pessoal')
    app.setStyleSheet(APP_QSS)

    demo_tmp = tempfile.TemporaryDirectory(prefix='stories_demo_') if demo else None
    backend = _create_demo_backend(Path(demo_tmp.name)) if demo_tmp else AppBackend()

    profile = 'demo' if demo else stories.current_profile_name()
    guard = SingleInstanceGuard(profile)
    if not guard.try_acquire():
        return 0

    tray_available = QSystemTrayIcon.isSystemTrayAvailable()
    win = MainWindow(backend, tray_available=tray_available)
    guard.activate_requested.connect(win.show_and_focus)

    tray: QSystemTrayIcon | None = None
    if tray_available:
        tray = QSystemTrayIcon(create_tray_icon('ready'), parent=win)
        menu = QMenu(win)
        act_open = QAction('Abrir painel', menu)
        act_sync = QAction('Atualizar fila', menu)
        act_pause_status = QAction('Pausado até …', menu)
        act_pause_status.setEnabled(False)
        act_pause_status.setVisible(False)
        act_pause = QAction('Pausar até…', menu)
        act_config = QAction('Configuração…', menu)
        act_test = QAction('Testar se está tudo ok', menu)
        act_quit = QAction('Sair', menu)
        menu.addAction(act_open)
        menu.addAction(act_sync)
        menu.addSeparator()
        menu.addAction(act_config)
        menu.addAction(act_test)
        menu.addSeparator()
        menu.addAction(act_pause_status)
        menu.addAction(act_pause)
        menu.addSeparator()
        menu.addAction(act_quit)

        act_open.triggered.connect(win.show_and_focus)
        act_sync.triggered.connect(win.trigger_sync)
        act_pause.triggered.connect(win.trigger_pause_or_resume)
        def _open_diagnostics() -> None:
            win.show_tab('diagnostics')
            win.diag_tab.run_all()

        act_config.triggered.connect(lambda: win.show_tab('config'))
        act_test.triggered.connect(_open_diagnostics)

        def _quit_app() -> None:
            win.allow_quit = True
            tray.hide()
            app.quit()

        act_quit.triggered.connect(_quit_app)
        tray.activated.connect(lambda reason: win.show_and_focus() if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        tray.setContextMenu(menu)
        tray.show()
        win.attach_tray(
            tray,
            sync_action=act_sync,
            pause_status_action=act_pause_status,
            pause_action=act_pause,
            test_action=act_test,
        )
        app.setQuitOnLastWindowClosed(False)
    else:
        app.setQuitOnLastWindowClosed(True)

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
