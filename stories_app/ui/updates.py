"""Aviso e instalação de atualizações no painel e na bandeja."""

from __future__ import annotations

import functools
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QWidget,
)

from stories_app import updater
from stories_app.updater import UpdateError, UpdateInfo, UpdatePreferences

if TYPE_CHECKING:
    from stories_app.ui.app import MainWindow

FIRST_CHECK_DELAY_MS = 15_000
RECHECK_INTERVAL_MS = 60 * 60 * 1000


class UpdateBar(QFrame):
    """Faixa discreta exibida apenas quando existe versão nova."""

    install_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CardAlt")
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 8, 14, 8)
        self.label = QLabel()
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)
        self.btn_install = QPushButton("Atualizar agora")
        self.btn_install.setObjectName("PrimaryButton")
        self.btn_later = QPushButton("Depois")
        self.btn_install.clicked.connect(self.install_requested)
        self.btn_later.clicked.connect(self.hide)
        row.addWidget(self.label, 1)
        row.addWidget(self.btn_later)
        row.addWidget(self.btn_install)
        self.hide()

    def show_version(self, version: str) -> None:
        self.label.setText(
            f"A versão {version} está disponível. "
            "O painel fecha, atualiza e abre de novo. Seus dados são mantidos."
        )
        self.show()


class UpdateManager(QObject):
    """Consulta o GitHub em segundo plano e conduz a instalação com confirmação."""

    def __init__(self, win: MainWindow, state_dir: Path, app_dir: Path) -> None:
        super().__init__(win)
        self.win, self.app_dir = win, app_dir
        self.lock_path = state_dir / "process.lock"
        self.prefs = UpdatePreferences(state_dir / updater.STATE_FILE_NAME)
        self.available: UpdateInfo | None = None
        self._checking = False
        self._manual = False
        self._act_check: QAction | None = None
        self.bar = UpdateBar(win)
        self.bar.install_requested.connect(self.install)
        win.ui_controller.busy_changed.connect(self._sync_enabled)
        self._timer = QTimer(self)
        self._timer.setInterval(RECHECK_INTERVAL_MS)
        self._timer.timeout.connect(self.check_if_due)

    def start(self) -> None:
        """Liga a consulta automática (somente no executável empacotado)."""
        if updater.can_self_update():
            QTimer.singleShot(FIRST_CHECK_DELAY_MS, self, self.check_if_due)
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def add_menu_actions(self, menu: QMenu, before: QAction) -> None:
        self._act_check = QAction("Procurar atualizações", menu)
        self._act_check.triggered.connect(self._on_menu_clicked)
        auto = QAction("Procurar atualizações automaticamente", menu)
        auto.setCheckable(True)
        auto.setChecked(self.prefs.auto_check)
        auto.toggled.connect(self._set_auto_check)
        menu.insertAction(before, self._act_check)
        menu.insertAction(before, auto)
        menu.insertSeparator(before)

    def _set_auto_check(self, enabled: bool) -> None:
        self.prefs.auto_check = enabled
        try:
            self.prefs.save()
        except OSError:
            self._feedback("Não foi possível salvar a preferência.", "attention")

    def _feedback(self, message: str, tone: str = "success") -> None:
        self.win.ui_controller.notify_feedback(message, tone=tone)

    def _on_menu_clicked(self) -> None:
        self.win.show_and_focus()
        if self.available is not None:
            self.bar.show_version(self.available.version)
        else:
            self.check(manual=True)

    def check_if_due(self) -> None:
        if self.available is None and self.prefs.is_due():
            self.check()

    def check(self, *, manual: bool = False) -> None:
        if self._checking or self.win._shutting_down:
            return
        if not updater.can_self_update():
            if manual:
                QDesktopServices.openUrl(QUrl(updater.RELEASES_PAGE_URL))
            return
        from stories_app.ui.workers import CallableWorker

        self._checking = True
        self._manual = manual
        if manual:
            self._feedback("Procurando atualizações…")
        worker = CallableWorker(updater.check_for_update)
        worker.completed.connect(self._on_checked)
        worker.failed.connect(self._on_check_failed)
        self.win._worker_pool.start(worker)

    def _on_checked(self, result: object) -> None:
        self._checking = False
        try:
            self.prefs.mark_checked()
        except OSError:
            pass  # Só adianta a próxima consulta; não interessa à pessoa usuária.
        if not isinstance(result, UpdateInfo):
            if self._manual:
                self._feedback(
                    f"Você já tem a versão mais recente ({updater.current_version()})."
                )
            return
        self.available = result
        self.bar.show_version(result.version)
        if self._act_check is not None:
            self._act_check.setText(f"Atualizar para {result.version}…")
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
        if self._manual:
            self._feedback(message, "attention")

    def _sync_enabled(self, busy: bool) -> None:
        self.bar.btn_install.setEnabled(not busy)

    def _ready_to_install(self) -> bool:
        if self.win.config_tab.has_unsaved_changes():
            self.win.show_tab("config")
            self._feedback(
                "Salve ou descarte as alterações da Configuração antes de atualizar.",
                "attention",
            )
            return False
        if not updater.engine_is_idle(self.lock_path):
            self._feedback(
                "Há um envio ou sincronização em andamento. Atualize quando terminar.",
                "attention",
            )
            return False
        return True

    def install(self) -> None:
        info = self.available
        if info is None or not self._ready_to_install():
            return
        self.win._run_action(
            functools.partial(
                updater.download_installer,
                info,
                cancelled=lambda: self.win._shutting_down,
            ),
            self._on_downloaded,
            f"Baixando a versão {info.version}…",
            op_id="update",
            on_retry=self.install,
        )

    def _on_downloaded(self, path: object) -> None:
        self.win._set_busy(False)
        info, app = self.available, QApplication.instance()
        if (
            info is None
            or not isinstance(path, Path)
            or not isinstance(app, QApplication)
            or self.win._shutting_down
            or not self._ready_to_install()
        ):
            return
        try:
            updater.launch_installer(path, info, self.app_dir)
        except UpdateError as exc:
            self._feedback(str(exc), "attention")
            return
        self.win.request_quit(app)
