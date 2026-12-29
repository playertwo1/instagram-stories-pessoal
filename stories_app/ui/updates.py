"""Aviso e instalação de atualizações no painel, na aba Configuração e na bandeja."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QSignalBlocker, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from stories_app import updater
from stories_app.ui.theme import PALETTE
from stories_app.ui.widgets import TechnicalDetailsDisclosure
from stories_app.updater import UpdateError, UpdateInfo, UpdatePreferences

if TYPE_CHECKING:
    from stories_app.ui.app import MainWindow

FIRST_CHECK_DELAY_MS = 15_000
RECHECK_INTERVAL_MS = 60 * 60 * 1000


class _DownloadWorker(QThread):
    """Baixa o instalador em segundo plano sem bloquear as abas do painel."""

    progress = Signal(int, int)
    completed = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        info: UpdateInfo,
        lock_path: Path,
        *,
        is_shutting_down: Callable[[], bool],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._info = info
        self._lock_path = lock_path
        self._is_shutting_down = is_shutting_down
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def _is_cancelled(self) -> bool:
        return self._cancel_event.is_set() or self._is_shutting_down()

    def run(self) -> None:
        try:
            if not updater.engine_is_idle(self._lock_path):
                self.failed.emit(
                    "Há um envio ou sincronização em andamento. Atualize quando terminar."
                )
                return
            path = updater.download_installer(
                self._info,
                cancelled=self._is_cancelled,
                on_progress=self.progress.emit,
            )
        except Exception as exc:  # noqa: BLE001  # UI boundary: report download failure or cancellation
            if self._is_cancelled():
                self.cancelled.emit()
            else:
                self.failed.emit(str(exc))
            return
        if self._is_cancelled():
            self.cancelled.emit()
        else:
            self.completed.emit(path)


class UpdateBar(QFrame):
    """Faixa inline de atualização com estados checking, available, downloading, ready e error."""

    install_requested = Signal()
    cancel_requested = Signal()
    retry_requested = Signal()
    manual_download_requested = Signal()
    release_notes_requested = Signal()
    dismissed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CardAlt")
        self._state = "hidden"
        self._details: TechnicalDetailsDisclosure | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 8, 14, 8)
        outer.setSpacing(6)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.label = QLabel()
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)

        self.btn_notes = QPushButton("Ver novidades")
        self.btn_manual = QPushButton("Baixar manualmente")
        self.btn_later = QPushButton("Depois")
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_retry = QPushButton("Tentar novamente")
        self.btn_retry.setObjectName("PrimaryButton")
        self.btn_install = QPushButton("Atualizar agora")
        self.btn_install.setObjectName("PrimaryButton")
        self.btn_dismiss = QPushButton("Fechar")
        self.btn_dismiss.setAccessibleName("Fechar aviso de atualização")

        row.addWidget(self.label, 1)
        for btn in (
            self.btn_notes,
            self.btn_manual,
            self.btn_later,
            self.btn_cancel,
            self.btn_retry,
            self.btn_install,
            self.btn_dismiss,
        ):
            row.addWidget(btn)
        outer.addLayout(row)

        self._progress_row = QWidget()
        prog_lay = QHBoxLayout(self._progress_row)
        prog_lay.setContentsMargins(0, 0, 0, 0)
        prog_lay.setSpacing(10)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.lbl_progress = QLabel("")
        self.lbl_progress.setObjectName("Muted")
        prog_lay.addWidget(self.progress, 1)
        prog_lay.addWidget(self.lbl_progress)
        self._progress_row.setVisible(False)
        outer.addWidget(self._progress_row)

        self._details_slot = QVBoxLayout()
        self._details_slot.setContentsMargins(0, 0, 0, 0)
        outer.addLayout(self._details_slot)

        self.btn_install.clicked.connect(self.install_requested)
        self.btn_cancel.clicked.connect(self.cancel_requested)
        self.btn_retry.clicked.connect(self.retry_requested)
        self.btn_manual.clicked.connect(self.manual_download_requested)
        self.btn_notes.clicked.connect(self.release_notes_requested)
        self.btn_later.clicked.connect(self.dismiss)
        self.btn_dismiss.clicked.connect(self.dismiss)
        self.hide()

    @property
    def state(self) -> str:
        return self._state

    def _clear_details(self) -> None:
        if self._details is not None:
            self._details_slot.removeWidget(self._details)
            self._details.setParent(None)
            self._details.deleteLater()
            self._details = None

    def _reset_visuals(self, *, border_color: str | None = None) -> None:
        self._clear_details()
        if border_color:
            self.setStyleSheet(
                f"QFrame#CardAlt {{ border: 1px solid {border_color}; }}"
            )
        else:
            self.setStyleSheet("")
        for btn in (
            self.btn_notes,
            self.btn_manual,
            self.btn_later,
            self.btn_cancel,
            self.btn_retry,
            self.btn_install,
            self.btn_dismiss,
        ):
            btn.setVisible(False)
        self._progress_row.setVisible(False)

    def dismiss(self) -> None:
        self._state = "hidden"
        self._clear_details()
        self.hide()
        self.dismissed.emit()

    def show_checking(self) -> None:
        self._state = "checking"
        self._reset_visuals()
        self.label.setText("Procurando atualizações…")
        self.progress.setRange(0, 0)
        self.lbl_progress.setText("")
        self._progress_row.setVisible(True)
        self.show()

    def show_version(
        self,
        version: str,
        *,
        current_version: str | None = None,
        size_bytes: int | None = None,
    ) -> None:
        self._state = "available"
        self._reset_visuals()
        details: list[str] = []
        if current_version and current_version != version:
            details.append(f"atual {current_version}")
        if size_bytes is not None and size_bytes > 0:
            details.append(updater.format_size(size_bytes))
        meta = f" ({', '.join(details)})" if details else ""
        self.label.setText(
            f"A versão {version}{meta} está disponível. "
            "O painel fecha, atualiza e abre de novo. Seus dados são mantidos."
        )
        self.btn_install.setText("Atualizar agora")
        self.btn_notes.setVisible(True)
        self.btn_later.setVisible(True)
        self.btn_install.setVisible(True)
        self.show()

    def show_downloading(self, version: str, received: int = 0, total: int = 0) -> None:
        self._state = "downloading"
        self._reset_visuals()
        self.label.setText(f"Baixando a versão {version}…")
        self.btn_cancel.setText("Cancelar")
        self.btn_cancel.setEnabled(True)
        self.btn_cancel.setVisible(True)
        self._progress_row.setVisible(True)
        self.update_progress(received, total)
        self.show()

    def update_progress(self, received: int, total: int) -> None:
        if total > 0:
            pct = max(0, min(100, int((received / total) * 100)))
            self.progress.setRange(0, 100)
            self.progress.setValue(pct)
            self.lbl_progress.setText(
                f"{pct}% · {updater.format_size(received)} de {updater.format_size(total)}"
            )
        else:
            self.progress.setRange(0, 0)
            self.lbl_progress.setText(updater.format_size(received) if received else "")

    def set_cancelling(self) -> None:
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.setText("Cancelando…")

    def show_ready_to_install(self, version: str, message: str | None = None) -> None:
        self._state = "ready_to_install"
        self._reset_visuals(border_color=PALETTE["scheduled"])
        self.label.setText(
            message
            or f"A versão {version} já foi baixada e verificada. Clique em Instalar agora para concluir."
        )
        self.btn_install.setText("Instalar agora")
        self.btn_later.setVisible(True)
        self.btn_install.setVisible(True)
        self.show()

    def show_error(
        self,
        message: str,
        *,
        retry_text: str = "Tentar novamente",
        technical_details: str | None = None,
        show_manual: bool = True,
    ) -> None:
        self._state = "error"
        self._reset_visuals(border_color=PALETTE["attention"])
        self.label.setText(message)
        self.btn_retry.setText(retry_text)
        self.btn_retry.setVisible(True)
        self.btn_manual.setVisible(show_manual)
        self.btn_dismiss.setVisible(True)
        if technical_details and technical_details.strip():
            self._details = TechnicalDetailsDisclosure(
                technical_details.strip(),
                accessible_name="Detalhes técnicos do erro de atualização",
            )
            self._details_slot.addWidget(self._details)
        self.show()


class UpdateManager(QObject):
    """Consulta o GitHub em segundo plano e conduz download e instalação sem travar a UI."""

    auto_check_changed = Signal(bool)

    def __init__(self, win: MainWindow, state_dir: Path, app_dir: Path) -> None:
        super().__init__(win)
        self.win, self.state_dir, self.app_dir = win, state_dir, app_dir
        self.lock_path = state_dir / "process.lock"
        self.prefs = UpdatePreferences(state_dir / updater.STATE_FILE_NAME)
        self.available: UpdateInfo | None = None
        self._downloaded_path: Path | None = None
        self._download_worker: _DownloadWorker | None = None
        self._checking = False
        self._launching = False
        self._manual = False
        self._act_check: QAction | None = None
        self._act_auto: QAction | None = None
        self._last_error_action: Callable[[], None] | None = None

        self.bar = UpdateBar(win)
        self.bar.install_requested.connect(self.install)
        self.bar.cancel_requested.connect(self.cancel_download)
        self.bar.retry_requested.connect(self._on_retry_clicked)
        self.bar.manual_download_requested.connect(self._open_releases_page)
        self.bar.release_notes_requested.connect(self._open_releases_page)
        self.bar.dismissed.connect(self._sync_footer_pill)
        win.ui_controller.busy_changed.connect(self._sync_enabled)

        self._timer = QTimer(self)
        self._timer.setInterval(RECHECK_INTERVAL_MS)
        self._timer.timeout.connect(self.check_if_due)

    def bind_ui(self) -> None:
        """Conecta UpdateManager ao FooterBar e à aba Configuração e verifica falha anterior."""
        version = updater.current_version()
        self.win.footer.set_version(version)
        self.win.footer.update_pill_clicked.connect(self._on_footer_pill_clicked)

        is_demo = self.win.backend.is_demo
        self.win.config_tab.set_update_controls(
            version=version,
            auto_check=self.prefs.auto_check,
            show_actions=not is_demo,
        )
        if not is_demo:
            self.win.config_tab.check_updates_requested.connect(
                self._on_config_check_clicked
            )
            self.win.config_tab.release_notes_requested.connect(
                self._open_releases_page
            )
            self.win.config_tab.auto_updates_toggled.connect(self.set_auto_check)
            self._check_handoff_failure()

    def _check_handoff_failure(self) -> None:
        failure = updater.consume_handoff_failure(self.state_dir)
        if failure is None:
            return
        info = failure.get("info")
        path = failure.get("installer_path")
        version = str(failure.get("version") or "")
        if isinstance(info, UpdateInfo):
            self.available = info
            if isinstance(path, Path) and path.is_file():
                self._downloaded_path = path
        ver_txt = f" para {version}" if version else ""
        self._last_error_action = (
            self.install
            if self.available is not None
            else lambda: self.check(manual=True)
        )
        self.bar.show_error(
            f"A atualização{ver_txt} não pôde ser concluída porque o aplicativo ou um envio ainda estava em andamento. "
            "Sua versão anterior foi mantida.",
            retry_text="Tentar instalar agora",
            show_manual=True,
        )
        self._sync_footer_pill()

    def start(self) -> None:
        """Liga a consulta automática (somente no executável empacotado)."""
        if updater.can_self_update():
            QTimer.singleShot(FIRST_CHECK_DELAY_MS, self, self.check_if_due)
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        worker = self._download_worker
        if worker is not None and worker.isRunning():
            worker.request_cancel()
            worker.wait(5000)

    def add_menu_actions(self, menu: QMenu, before: QAction) -> None:
        self._act_check = QAction("Procurar atualizações", menu)
        self._act_check.triggered.connect(self._on_menu_clicked)
        self._act_auto = QAction("Procurar atualizações automaticamente", menu)
        self._act_auto.setCheckable(True)
        self._act_auto.setChecked(self.prefs.auto_check)
        self._act_auto.toggled.connect(self.set_auto_check)
        menu.insertAction(before, self._act_check)
        menu.insertAction(before, self._act_auto)
        menu.insertSeparator(before)

    def set_auto_check(self, enabled: bool) -> None:
        value = bool(enabled)
        changed = value != self.prefs.auto_check
        self.prefs.auto_check = value
        if changed:
            try:
                self.prefs.save()
            except OSError:
                self._feedback("Não foi possível salvar a preferência.", "attention")
        if self._act_auto is not None:
            with QSignalBlocker(self._act_auto):
                self._act_auto.setChecked(value)
        if hasattr(self.win, "config_tab"):
            self.win.config_tab.set_update_controls(auto_check=value)
        if changed:
            self.auto_check_changed.emit(value)

    def _set_auto_check(self, enabled: bool) -> None:
        self.set_auto_check(enabled)

    def _feedback(self, message: str, tone: str = "success") -> None:
        self.win.ui_controller.notify_feedback(message, tone=tone)

    def _open_releases_page(self) -> None:
        QDesktopServices.openUrl(QUrl(updater.RELEASES_PAGE_URL))

    def _sync_footer_pill(self) -> None:
        if not hasattr(self.win, "footer"):
            return
        show_pill = self.available is not None and not self.bar.isVisible()
        self.win.footer.set_update_pill(
            self.available.version if self.available is not None else None,
            visible=show_pill,
        )

    def _show_available_bar(self) -> None:
        info = self.available
        if info is None:
            return
        if self._downloaded_path is not None and self._downloaded_path.is_file():
            self.bar.show_ready_to_install(info.version)
        else:
            self.bar.show_version(
                info.version,
                current_version=updater.current_version(),
                size_bytes=info.size,
            )
        self._sync_footer_pill()

    def _on_footer_pill_clicked(self) -> None:
        self._show_available_bar()

    def _on_config_check_clicked(self) -> None:
        if self.available is not None:
            self._show_available_bar()
        else:
            self.check(manual=True)

    def _on_menu_clicked(self) -> None:
        self.win.show_and_focus()
        if self.available is not None:
            self._show_available_bar()
        else:
            self.check(manual=True)

    def _on_retry_clicked(self) -> None:
        action = self._last_error_action
        if action is not None:
            action()
        elif self.available is not None:
            self.install()
        else:
            self.check(manual=True)

    def check_if_due(self) -> None:
        if self.available is None and self.prefs.is_due():
            self.check()

    def check(self, *, manual: bool = False) -> None:
        if (
            self._checking
            or self._download_worker is not None
            or self._launching
            or self.win._shutting_down
        ):
            return
        if not updater.can_self_update():
            if manual:
                self._open_releases_page()
            return
        from stories_app.ui.workers import CallableWorker

        self._checking = True
        self._manual = manual
        if manual:
            self.bar.show_checking()
            self._sync_footer_pill()
            if hasattr(self.win, "config_tab"):
                self.win.config_tab.set_update_controls(
                    checking=True, status_text="Procurando atualizações…"
                )
        worker = CallableWorker(updater.check_for_update)
        worker.completed.connect(self._on_checked)
        worker.failed.connect(self._on_check_failed)
        self.win._worker_pool.start(worker)

    def _on_checked(self, result: object) -> None:
        self._checking = False
        try:
            self.prefs.mark_checked()
        except OSError:
            pass
        if not isinstance(result, UpdateInfo):
            if self.bar.state == "checking":
                self.bar.hide()
            if self._manual:
                msg = (
                    f"Você já tem a versão mais recente ({updater.current_version()})."
                )
                if hasattr(self.win, "config_tab"):
                    self.win.config_tab.set_update_controls(
                        checking=False, available_version="", status_text=msg
                    )
                self._feedback(msg)
            self._sync_footer_pill()
            return

        if self.available is None or self.available.sha256 != result.sha256:
            self._downloaded_path = None
        self.available = result
        self._show_available_bar()
        if self._act_check is not None:
            self._act_check.setText(f"Atualizar para {result.version}…")
        if hasattr(self.win, "config_tab"):
            self.win.config_tab.set_update_controls(
                checking=False,
                available_version=result.version,
                status_text=f"Nova versão disponível: {result.version} ({updater.format_size(result.size)}).",
            )
        if not self.win.isVisible():
            self.win._emit_tray_notification(
                {
                    "title": "Atualização disponível",
                    "body": f"Stories Pessoal {result.version} pode ser instalado pelo painel.",
                    "target_tab": "next",
                }
            )

    def _on_check_failed(self, message: str) -> None:
        self._checking = False
        if self.bar.state == "checking":
            self.bar.hide()
        if self._manual:
            if hasattr(self.win, "config_tab"):
                self.win.config_tab.set_update_controls(
                    checking=False, status_text=message
                )
            self._last_error_action = lambda: self.check(manual=True)
            self.bar.show_error(message, show_manual=True)
        self._sync_footer_pill()

    def _sync_enabled(self, busy: bool) -> None:
        self.bar.btn_install.setEnabled(not busy and not self._launching)

    def _check_unsaved_config(self, *, downloaded: bool) -> bool:
        if not self.win.config_tab.has_unsaved_changes():
            return True
        self.win.show_tab("config")
        if downloaded and self.available is not None:
            self.bar.show_ready_to_install(
                self.available.version,
                "Atualização baixada. Salve ou descarte as alterações da Configuração e clique em Instalar agora.",
            )
        else:
            self._feedback(
                "Salve ou descarte as alterações da Configuração antes de atualizar.",
                "attention",
            )
        self._sync_footer_pill()
        return False

    def install(self) -> None:
        info = self.available
        if (
            info is None
            or self._download_worker is not None
            or self._launching
            or self.win._shutting_down
        ):
            return
        cached = self._downloaded_path
        has_cached = cached is not None and cached.is_file()
        if not self._check_unsaved_config(downloaded=has_cached):
            return
        if has_cached and cached is not None:
            self._start_launch(cached, info)
            return

        worker = _DownloadWorker(
            info,
            self.lock_path,
            is_shutting_down=lambda: self.win._shutting_down,
            parent=self,
        )
        worker.progress.connect(self.bar.update_progress)
        worker.completed.connect(self._on_downloaded)
        worker.failed.connect(self._on_download_failed)
        worker.cancelled.connect(self._on_download_cancelled)
        worker.finished.connect(self._on_download_finished)
        self._download_worker = worker
        self.bar.show_downloading(info.version, 0, info.size)
        self._sync_footer_pill()
        worker.start()

    def cancel_download(self) -> None:
        worker = self._download_worker
        if worker is not None and worker.isRunning():
            self.bar.set_cancelling()
            worker.request_cancel()

    def _on_download_finished(self) -> None:
        worker = self._download_worker
        self._download_worker = None
        if worker is not None:
            worker.deleteLater()

    def _on_download_cancelled(self) -> None:
        if self.win._shutting_down:
            return
        self._show_available_bar()
        self._feedback("Download da atualização cancelado.", "attention")

    def _on_download_failed(self, message: str) -> None:
        if self.win._shutting_down:
            return
        self._last_error_action = self.install
        self.bar.show_error(message, show_manual=True)
        self._sync_footer_pill()

    def _on_downloaded(self, path: object) -> None:
        info = self.available
        if info is None or not isinstance(path, Path) or self.win._shutting_down:
            return
        self._downloaded_path = path
        if not self._check_unsaved_config(downloaded=True):
            return
        self._start_launch(path, info)

    def _start_launch(self, path: Path, info: UpdateInfo) -> None:
        from stories_app.ui.workers import CallableWorker

        self._launching = True
        self._sync_enabled(self.win._busy)

        def _launch_task() -> str:
            if not updater.engine_is_idle(self.lock_path):
                return "busy"
            updater.write_handoff_state(self.state_dir, info, path)
            try:
                updater.launch_installer(path, info, self.app_dir)
            except UpdateError:
                updater.clear_handoff_state(self.state_dir)
                raise
            return "launched"

        worker = CallableWorker(_launch_task)
        worker.completed.connect(self._on_launch_done)
        worker.failed.connect(self._on_launch_failed)
        self.win._worker_pool.start(worker)

    def _on_launch_done(self, status: object) -> None:
        self._launching = False
        self._sync_enabled(self.win._busy)
        if self.win._shutting_down:
            return
        if status == "busy":
            if self.available is not None:
                self.bar.show_ready_to_install(
                    self.available.version,
                    "Há um envio ou sincronização em andamento. A atualização está pronta para instalar quando terminar.",
                )
            self._sync_footer_pill()
            return
        app = QApplication.instance()
        if isinstance(app, QApplication):
            self.win.request_quit(app)

    def _on_launch_failed(self, message: str) -> None:
        self._launching = False
        self._sync_enabled(self.win._busy)
        if self.win._shutting_down:
            return
        self._last_error_action = self.install
        self.bar.show_error(message, show_manual=True)
        self._sync_footer_pill()
