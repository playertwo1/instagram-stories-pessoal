"""Aba Diagnóstico do painel."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .. import health, tools
from ..sanitizer import sanitize_text
from .controller import UIStateController, confirm_instagram_login
from .shell_widgets import ActionErrorBanner
from .theme import PALETTE
from .widgets import (
    AsyncProgressBar,
    TechnicalDetailsDisclosure,
    make_badge,
)
from .workers import CallableWorker, WorkerPool

_BADGES = {
    health.OK: ("Ok", PALETTE["success"], PALETTE["success_bg"]),
    health.WARN: ("Aviso", PALETTE["attention"], PALETTE["attention_bg"]),
    health.FAIL: ("Refazer", PALETTE["danger"], PALETTE["danger_bg"]),
    health.SKIP: ("Pulado", PALETTE["text_secondary"], PALETTE["surface_alt"]),
}


class DiagnosticsTab(QWidget):
    goto_config = Signal()
    request_sync = Signal()
    task_registered = Signal()
    login_succeeded = Signal()
    finished = Signal(str)  # nível: ok | warn | fail

    def __init__(
        self,
        service: health.HealthService,
        parent: QWidget | None = None,
        *,
        controller: UIStateController | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.controller = (
            controller if controller is not None else UIStateController(self)
        )
        self.results: list[health.CheckResult] = []
        self._worker_pool = WorkerPool(self)
        self._worker: CallableWorker | None = None
        self._cancel_event: threading.Event | None = None
        self._on_done: Callable[[object], None] = lambda _r: None
        self._retry_op: Callable[[], None] | None = None
        self._action_buttons: list[QPushButton] = []
        self._row_widgets: dict[str, QWidget] = {}
        self._running = False
        self._holds_global_lock = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)

        top = QHBoxLayout()
        self.btn_run = QPushButton("Testar tudo")
        self.btn_run.setObjectName("PrimaryButton")
        self.btn_run.setAccessibleName("Testar configuração, ferramentas e Drive")
        self.btn_login = QPushButton("Testar login no Instagram…")
        self.btn_login.setAccessibleName("Testar login no Instagram")
        top.addWidget(self.btn_run)
        top.addWidget(self.btn_login)
        top.addStretch(1)
        outer.addLayout(top)

        self.summary = QLabel("Clique em Testar tudo para conferir se está tudo certo.")
        self.summary.setWordWrap(True)
        self._reset_summary_style()
        outer.addWidget(self.summary)

        self.progress_bar = AsyncProgressBar()
        self.progress = self.progress_bar.progress
        outer.addWidget(self.progress_bar)

        self.error_banner = ActionErrorBanner()
        self.login_error_banner = self.error_banner
        outer.addWidget(self.error_banner)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.body = QWidget()
        self.body_lay = QVBoxLayout(self.body)
        self.body_lay.setContentsMargins(0, 0, 0, 0)
        self.body_lay.setSpacing(8)
        self.body_lay.addStretch(1)
        self.scroll_area.setWidget(self.body)
        outer.addWidget(self.scroll_area, 1)

        hint = QLabel(
            "Testar tudo só lê: confere arquivos, ferramentas e a pasta do Drive. "
            "Não publica, não baixa vídeos e não mexe na conta."
        )
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        outer.addWidget(hint)

        self.btn_run.setMinimumHeight(38)
        self.btn_login.setMinimumHeight(38)
        self.btn_run.clicked.connect(self.run_all)
        self.btn_login.clicked.connect(self._ask_login)
        self.controller.busy_changed.connect(self._on_busy_changed)
        self._sync_buttons_enabled()

    _SUMMARY_BASE_STYLE = "font-size: 12pt; font-weight: 600; padding: 4px 2px;"

    # -- execução -------------------------------------------------------------------------
    def _on_busy_changed(self, _busy: bool) -> None:
        self._sync_buttons_enabled()

    def _sync_buttons_enabled(self) -> None:
        enabled = not (self._running or self.controller.is_busy)
        self.btn_run.setEnabled(enabled)
        self.btn_login.setEnabled(enabled)
        self.error_banner.set_actions_enabled(enabled)
        for btn in self._action_buttons:
            btn.setEnabled(enabled)

    def _reset_summary_style(self) -> None:
        self.summary.setStyleSheet(self._SUMMARY_BASE_STYLE)

    def _set_running(
        self,
        running: bool,
        *,
        status_text: str = "",
        cancellable: bool = False,
    ) -> None:
        self._running = running
        self._sync_buttons_enabled()
        if running:
            self.progress_bar.start(
                status_text or self.summary.text() or "Executando diagnóstico…",
                cancellable=cancellable,
                on_cancel=self._cancel_active if cancellable else None,
            )
        else:
            self.progress_bar.stop()

    def _start(
        self,
        fn: Callable[[], object],
        on_done: Callable[[object], None],
        *,
        status_text: str = "",
        cancellable: bool = False,
        cancel_event: threading.Event | None = None,
        update_subtitle: bool = True,
        acquire_global_lock: bool = True,
        retry_op: Callable[[], None] | None = None,
    ) -> None:
        if cancellable and cancel_event is None:
            raise ValueError("cancel_event é obrigatório quando cancellable=True")
        if self.controller.is_busy or (
            self._worker is not None and self._worker.isRunning()
        ):
            return
        effective_status = (
            status_text or self.summary.text() or "Executando diagnóstico…"
        )
        if acquire_global_lock:
            if not self.controller.begin_operation(
                "diagnostics",
                effective_status,
                update_subtitle=update_subtitle,
            ):
                return
            self._holds_global_lock = True
        else:
            self._holds_global_lock = False
        self._cancel_event = cancel_event if cancellable else None
        self._retry_op = retry_op
        self._reset_summary_style()
        self._set_running(True, status_text=effective_status, cancellable=cancellable)
        w = CallableWorker(fn)
        self._on_done = on_done
        w.completed.connect(self._worker_done)
        w.failed.connect(self._worker_failed)
        self._worker = w
        self._worker_pool.start(w)

    def _cancel_active(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
        self.progress_bar.set_canceling("Cancelando operação…")
        self._reset_summary_style()
        self.summary.setText("Cancelando operação…")

    def _finalize_worker(self) -> bool:
        was_canceled = bool(
            self._cancel_event is not None and self._cancel_event.is_set()
        )
        if self._worker is not None:
            self._worker.wait()  # já saiu do run(); libera para encadear outro teste
            self._worker = None
        self._worker_pool.reap()
        self._cancel_event = None
        self._running = False
        if self._holds_global_lock:
            self._holds_global_lock = False
            self.controller.end_operation("diagnostics")
        self._set_running(False)
        if was_canceled:
            self.summary.setStyleSheet(
                f"{self._SUMMARY_BASE_STYLE} color: {PALETTE['text_secondary']};"
            )
            self.summary.setText("Operação cancelada.")
        return was_canceled

    def _worker_done(self, result: object) -> None:
        if self._finalize_worker():
            return
        self._on_done(result)

    def _worker_failed(self, message: str) -> None:
        if self._finalize_worker():
            return
        self.summary.setStyleSheet(
            f"{self._SUMMARY_BASE_STYLE} color: {PALETTE['attention']};"
        )
        self.summary.setText(f"O teste não pôde terminar: {message}")
        self.error_banner.show_error(
            f"O teste não pôde terminar: {message}",
            action_text="Tentar novamente" if self._retry_op is not None else None,
            on_action=self._retry_op,
            technical_details=sanitize_text(message) or None,
        )

    # -- consertos ------------------------------------------------------------------------
    def install(self, tool: str) -> None:
        if self.controller.is_busy:
            return
        pkg = tools.PACKAGES[tool]
        names = "ffmpeg e ffprobe" if pkg is tools.PACKAGES["ffmpeg"] else tool
        ans = QMessageBox.question(
            self,
            f"Instalar {names}",
            f"Vou baixar e instalar {names} pelo Gerenciador de Pacotes do Windows (winget, pacote {pkg.winget_id}). "
            "Leva de 1 a 5 minutos e o Windows pode pedir permissão.\n\nContinuar?",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        status_msg = f"Baixando e instalando {names}… (pode levar alguns minutos)"
        self.summary.setText(status_msg)
        cancel_event = threading.Event()
        self._start(
            lambda: self.service.install_tool(tool, cancel_event=cancel_event),
            lambda r: self._after_fix(r, tool),
            status_text=status_msg,
            cancellable=True,
            cancel_event=cancel_event,
        )

    def connect_drive(self) -> None:
        if self.controller.is_busy:
            return
        ans = QMessageBox.question(
            self,
            "Conectar Google Drive",
            "O navegador vai abrir para você entrar na sua conta Google e autorizar o acesso "
            "somente leitura aos seus vídeos. Depois volte para cá.\n\nContinuar?",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        status_msg = "Aguardando a autorização no navegador…"
        self.summary.setText(status_msg)
        cancel_event = threading.Event()
        self._start(
            lambda: self.service.connect_drive(cancel_event=cancel_event),
            lambda r: self._after_fix(r, "drive"),
            status_text=status_msg,
            cancellable=True,
            cancel_event=cancel_event,
        )

    def _after_fix(self, result: object, what: str) -> None:
        if not isinstance(result, tuple) or len(result) != 2:
            raise TypeError(f"Resultado inesperado: {result!r}")
        ok = bool(result[0])
        message = str(result[1])
        if ok:
            self.controller.notify_feedback(message)
            self.run_all()
        else:
            self.show_help(what, failure=message)
            self.run_offline()

    def show_help(self, what: str, *, failure: str = "") -> None:
        if what == "drive":
            steps, url, title = (
                tools.DRIVE_STEPS,
                "https://rclone.org/drive/",
                "Como conectar o Google Drive",
            )
        else:
            pkg = tools.PACKAGES[what]
            steps, url, title = (
                pkg.manual_steps,
                pkg.download_url,
                f"Como instalar {what}",
            )
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setIcon(
            QMessageBox.Icon.Warning if failure else QMessageBox.Icon.Information
        )
        box.setText(
            f"Não deu para fazer sozinho: {failure}\n\nFaça assim:"
            if failure
            else "Faça assim:"
        )
        box.setInformativeText(steps)
        btn_open = box.addButton(
            "Abrir página de download" if what != "drive" else "Abrir instruções",
            QMessageBox.ButtonRole.ActionRole,
        )
        box.addButton("Fechar", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is btn_open:
            QDesktopServices.openUrl(QUrl(url))

    def run_all(self) -> None:
        if self.controller.is_busy:
            return
        from ..scheduler_info import invalidate_windows_task_cache

        invalidate_windows_task_cache()
        self.error_banner.hide_banner()
        self.summary.setText("Testando…")
        self._start(
            self.service.run_all,
            self._show_results,
            status_text="Executando diagnóstico…",
            retry_op=self.run_all,
        )

    def run_offline(self, *, include_schedule: bool = False) -> None:
        """Checagem rápida e local em segundo plano (sem rede ou subprocessos).

        Usada ao abrir o app, ao salvar a configuração e após ativar o agendamento;
        o teste completo roda quando o usuário clica em Testar tudo.
        """
        if self.controller.is_busy or (
            self._worker is not None and self._worker.isRunning()
        ):
            return
        status_text = (
            "Verificando agendamento…"
            if include_schedule
            else "Verificando configuração local…"
        )
        self.summary.setText(status_text)
        self._start(
            lambda: self.service.offline(include_schedule=include_schedule),
            self._show_results,
            status_text=status_text,
            update_subtitle=False,
            acquire_global_lock=False,
        )

    def wait(self) -> None:
        self._worker_pool.wait_all()

    def register_task(self) -> None:
        if self.controller.is_busy:
            return
        self.error_banner.hide_banner()
        self.summary.setText("Ativando agendamento diário no Windows…")
        self._start(
            self.service.register_task,
            self._after_register_task,
            status_text="Ativando agendamento diário no Windows…",
            retry_op=self.register_task,
        )

    def _after_register_task(self, result: object) -> None:
        if not isinstance(result, tuple) or len(result) != 2:
            raise TypeError(f"Resultado inesperado: {result!r}")
        ok, message = bool(result[0]), str(result[1])
        if ok:
            self.error_banner.hide_banner()
            self.controller.notify_feedback(
                message or "Agendamento diário ativado no Windows."
            )
        else:
            self.error_banner.show_error(
                f"Não foi possível ativar o agendamento do Windows: {message}",
                action_text="Tentar novamente",
                on_action=self.register_task,
                technical_details=sanitize_text(message) or None,
            )
        self.task_registered.emit()
        self._start(
            lambda: self.service.offline(include_schedule=True),
            self._show_results,
            status_text="Verificando agendamento…",
            update_subtitle=False,
            acquire_global_lock=False,
        )

    def _ask_login(self) -> None:
        if self.controller.is_busy:
            return
        if confirm_instagram_login(self):
            self.run_login()

    def run_login(self) -> None:
        if self.controller.is_busy:
            return
        self.error_banner.hide_banner()
        self.summary.setText("Entrando no Instagram…")
        self._start(
            self.service.login,
            self._merge_login,
            status_text="Entrando no Instagram…",
            retry_op=self.run_login,
        )

    def _merge_login(self, result: object) -> None:
        assert isinstance(result, health.CheckResult)
        self._show_results([r for r in self.results if r.id != "ig_login"] + [result])
        if result.status == health.OK:
            self.error_banner.hide_banner()
            self.controller.notify_feedback(
                result.detail or "Login no Instagram validado e sessão salva."
            )
            self.login_succeeded.emit()
        else:
            parts = [p for p in (result.detail, result.fix) if p]
            msg = " — ".join(parts) or "Não foi possível entrar no Instagram."
            self.error_banner.show_error(
                msg,
                action_text="Entrar",
                on_action=self._ask_login,
                secondary_text="Abrir Configuração" if result.tab == "config" else None,
                on_secondary=self.goto_config.emit if result.tab == "config" else None,
                technical_details=sanitize_text(result.technical_detail) or None,
            )
            self.error_banner.btn_action.setAccessibleName(
                "Tentar entrar no Instagram novamente"
            )
            row = self._row_widgets.get("ig_login")
            if row is not None:
                self.scroll_area.ensureWidgetVisible(row)

    # -- apresentação ---------------------------------------------------------------------
    def _show_results(self, results: object) -> None:
        if not isinstance(results, Iterable):
            raise TypeError(f"Resultados inesperados: {results!r}")
        self.results = [r for r in results if isinstance(r, health.CheckResult)]
        self._action_buttons.clear()
        self._row_widgets.clear()
        while self.body_lay.count() > 1:
            item = self.body_lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        group = QFrame()
        group.setObjectName("Card")
        glay = QVBoxLayout(group)
        glay.setContentsMargins(0, 0, 0, 0)
        glay.setSpacing(0)
        for i, r in enumerate(self.results):
            if i:
                line = QFrame()
                line.setObjectName("Hairline")
                glay.addWidget(line)
            row_widget = self._row(r)
            self._row_widgets[r.id] = row_widget
            glay.addWidget(row_widget)
        self.body_lay.insertWidget(self.body_lay.count() - 1, group)
        level, text = health.summarize(self.results)
        color = {
            health.OK: PALETTE["success"],
            health.WARN: PALETTE["attention"],
            health.FAIL: PALETTE["danger"],
        }[level]
        self.summary.setStyleSheet(f"{self._SUMMARY_BASE_STYLE} color: {color};")
        self.summary.setText(text)
        self.finished.emit(level)

    def _row(self, r: health.CheckResult) -> QWidget:
        row = QWidget()
        row.setObjectName("Row")
        lay = QVBoxLayout(row)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(6)
        word, fg, bg = _BADGES[r.status]

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(10)
        dot = QLabel("●")
        dot.setStyleSheet(f"color: {fg}; font-size: 11pt;")
        dot.setAccessibleName(word)
        header.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)

        title = QLabel(r.label)
        title.setStyleSheet("font-weight: 600;")
        title.setWordWrap(True)
        title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        header.addWidget(title, 1)

        state = make_badge(word, fg, bg)
        header.addWidget(state, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(header)

        extra = (
            r.detail if r.status in (health.OK, health.SKIP) else (r.fix or r.detail)
        )
        if r.status in (health.WARN, health.FAIL) and r.detail and r.fix:
            extra = f"{r.detail} — {r.fix}"
        if extra:
            d = QLabel(extra)
            d.setWordWrap(True)
            d.setObjectName("Muted")
            d.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lay.addWidget(d)
        if r.technical_detail:
            lay.addWidget(
                TechnicalDetailsDisclosure(
                    r.technical_detail,
                    accessible_name=f"Detalhes técnicos de {r.label}",
                )
            )
        if r.status in (health.FAIL, health.WARN):
            buttons = self._fix_buttons(r)
            if buttons:
                btn_row = QHBoxLayout()
                btn_row.setContentsMargins(0, 2, 0, 0)
                btn_row.setSpacing(8)
                for btn in buttons:
                    btn.setEnabled(not (self._running or self.controller.is_busy))
                    self._action_buttons.append(btn)
                    btn_row.addWidget(btn)
                btn_row.addStretch(1)
                lay.addLayout(btn_row)
        return row

    def _fix_buttons(self, r: health.CheckResult) -> list[QPushButton]:
        out: list[QPushButton] = []

        def add(
            text: str, slot: Callable[[], None], acc: str, primary: bool = False
        ) -> None:
            b = QPushButton(text)
            b.setAccessibleName(acc)
            if primary:
                b.setObjectName("PrimaryButton")
            b.clicked.connect(lambda _=False: slot())
            out.append(b)

        if r.action.startswith("install:"):
            tool = r.action.split(":", 1)[1]
            add(
                "Instalar",
                lambda: self.install(tool),
                f"Instalar {tool} ({r.label})",
                True,
            )
            add(
                "Como fazer",
                lambda: self.show_help(tool),
                f"Como instalar {tool} ({r.label})",
            )
        elif r.action == "drive_auth":
            add(
                "Conectar Drive",
                self.connect_drive,
                f"Conectar Drive ({r.label})",
                True,
            )
            add(
                "Como fazer",
                lambda: self.show_help("drive"),
                f"Como conectar o Google Drive ({r.label})",
            )
        elif r.action == "login":
            add("Entrar", self._ask_login, f"Entrar no Instagram ({r.label})", True)
        elif r.action == "sync":
            add("Atualizar fila", self.request_sync.emit, f"Atualizar fila ({r.label})")
        elif r.action == "register_task":
            lbl = (
                "Atualizar agendamento"
                if r.status == health.WARN
                else "Ativar agendamento"
            )
            add(lbl, self.register_task, f"{lbl} ({r.label})", True)
        if r.tab == "config":
            add("Configurar", self.goto_config.emit, f"Configurar {r.label}")
        return out
