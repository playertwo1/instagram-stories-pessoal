"""Abas Configuração e Diagnóstico do painel."""
from __future__ import annotations

from collections.abc import Callable, Iterable

from PySide6.QtCore import QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import health, tools
from .theme import PALETTE

_BADGES = {
    health.OK: ('Ok', PALETTE['success'], PALETTE['success_bg']),
    health.WARN: ('Aviso', PALETTE['attention'], PALETTE['attention_bg']),
    health.FAIL: ('Refazer', PALETTE['attention'], PALETTE['paused_bg']),
    health.SKIP: ('Pulado', PALETTE['text_secondary'], PALETTE['surface_alt']),
}


_RUNNING: set = set()


class _Worker(QThread):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable[[], object]) -> None:
        super().__init__()
        self._fn = fn

    def run(self) -> None:
        try:
            self.done.emit(self._fn())
        except Exception as exc:  # noqa: BLE001  # UI boundary: a UI só mostra mensagem curta
            self.failed.emit(str(exc))


class ConfigTab(QWidget):
    saved = Signal()

    def __init__(self, service: health.HealthService, parent: QWidget | None = None, *,
                 task_time_fn: Callable[[str], tuple[bool, str]] | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self.task_time_fn = task_time_fn
        self._task_worker: _Worker | None = None
        self._pending_task_time: str = ''
        self._pending_save_msg: str = ''
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        outer = QVBoxLayout(body)
        outer.setContentsMargins(4, 8, 4, 8)
        outer.setSpacing(8)
        scroll.setWidget(body)
        root.addWidget(scroll)

        card = QFrame()
        card.setObjectName('Card')
        form = QFormLayout(card)
        form.setContentsMargins(18, 16, 18, 16)
        form.setSpacing(12)
        form.setVerticalSpacing(14)

        self.ed_user = QLineEdit()
        self.ed_user.setAccessibleName('Usuário do Instagram, sem arroba')
        self.ed_user.setPlaceholderText('seu_usuario (sem @)')
        self.chk_drive = QCheckBox('Sincronizar vídeos do Google Drive (somente leitura)')
        self.ed_remote = QLineEdit()
        self.ed_remote.setAccessibleName('Pasta do Drive no rclone')
        self.ed_remote.setPlaceholderText('gdrive:InstagramStories/Entrada')
        self.ed_time = QLineEdit()
        self.ed_time.setAccessibleName('Horário de publicação, HH:MM')
        self.ed_time.setMaximumWidth(110)
        self.ed_tz = QLineEdit()
        self.ed_tz.setAccessibleName('Fuso horário')

        form.addRow('Usuário do Instagram', self.ed_user)
        form.addRow('', self.chk_drive)
        form.addRow('Pasta no Drive', self.ed_remote)
        form.addRow('Horário diário', self.ed_time)
        form.addRow('Fuso horário', self.ed_tz)

        self.lbl_error = QLabel('')
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setStyleSheet(f'color: {PALETTE["attention"]}; font-weight: 600;')
        self.lbl_error.setVisible(False)
        form.addRow('', self.lbl_error)

        self.lbl_feedback = QLabel('')
        self.lbl_feedback.setWordWrap(True)
        self.lbl_feedback.setStyleSheet(f'color: {PALETTE["success"]}; font-weight: 600;')
        self.lbl_feedback.setVisible(False)
        form.addRow('', self.lbl_feedback)

        row = QHBoxLayout()
        self.btn_save = QPushButton('Salvar configuração')
        self.btn_save.setObjectName('PrimaryButton')
        self.btn_revert = QPushButton('Descartar alterações')
        row.addWidget(self.btn_save)
        row.addWidget(self.btn_revert)
        row.addStretch(1)
        form.addRow('', row)

        self.save_progress_box = QWidget()
        self.save_progress_box.setStyleSheet('background: transparent;')
        save_prog_lay = QVBoxLayout(self.save_progress_box)
        save_prog_lay.setContentsMargins(0, 4, 0, 0)
        save_prog_lay.setSpacing(6)
        self.lbl_save_status = QLabel('')
        self.lbl_save_status.setObjectName('Muted')
        self.lbl_save_status.setWordWrap(True)
        self.save_progress = QProgressBar()
        self.save_progress.setRange(0, 0)
        self.save_progress.setTextVisible(False)
        save_prog_lay.addWidget(self.lbl_save_status)
        save_prog_lay.addWidget(self.save_progress)
        self.save_progress_box.setVisible(False)
        form.addRow('', self.save_progress_box)

        pwd_card = QFrame()
        pwd_card.setObjectName('Card')
        pwd = QFormLayout(pwd_card)
        pwd.setContentsMargins(18, 16, 18, 16)
        pwd.setVerticalSpacing(12)
        self.lbl_pwd = QLabel('')
        self.lbl_pwd.setWordWrap(True)
        self.ed_pwd = QLineEdit()
        self.ed_pwd.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_pwd.setAccessibleName('Senha do Instagram')
        self.ed_pwd.setPlaceholderText('Digite para guardar ou trocar (pode salvar junto acima)')
        self.btn_pwd = QPushButton('Guardar senha no Windows')
        pwd.addRow('Senha', self.lbl_pwd)
        pwd.addRow('', self.ed_pwd)
        pwd.addRow('', self.btn_pwd)
        note = QLabel('A senha vai direto para o Gerenciador de Credenciais do Windows. '
                      'Ela não é salva no arquivo .env nem aparece depois.')
        note.setObjectName('Muted')
        note.setWordWrap(True)
        pwd.addRow('', note)

        outer.addWidget(self._group_title('Instagram e envio'))
        outer.addWidget(card)
        outer.addWidget(self._group_title('Senha'))
        outer.addWidget(pwd_card)
        outer.addStretch(1)

        for w in (self.ed_user, self.ed_remote, self.ed_time, self.ed_tz, self.ed_pwd):
            w.setMinimumHeight(36)
        for b in (self.btn_save, self.btn_revert, self.btn_pwd):
            b.setMinimumHeight(38)

        self.btn_save.clicked.connect(self._save)
        self.btn_revert.clicked.connect(self.load)
        self.btn_pwd.clicked.connect(self._save_password)
        self.ed_user.textChanged.connect(lambda _t: self._refresh_password_label())
        self.chk_drive.toggled.connect(self.ed_remote.setEnabled)
        self.load()

    @staticmethod
    def _group_title(text: str) -> QLabel:
        lbl = QLabel(text.upper())
        lbl.setObjectName('GroupTitle')
        return lbl

    def load(self) -> None:
        s = self.service.settings()
        self.ed_user.setText(s['IG_USERNAME'])
        self.chk_drive.setChecked(s['DRIVE_ENABLED'] == 'true')
        self.ed_remote.setText(s['DRIVE_REMOTE'])
        self.ed_remote.setEnabled(self.chk_drive.isChecked())
        self.ed_time.setText(s['POST_TIME'])
        self.ed_tz.setText(s['TIMEZONE'])
        self.lbl_error.setText('')
        self.lbl_error.setVisible(False)
        self.lbl_feedback.setText('')
        self.lbl_feedback.setVisible(False)
        self._refresh_password_label()

    def _values(self) -> dict[str, str]:
        return {
            'IG_USERNAME': self.ed_user.text(),
            'DRIVE_ENABLED': 'true' if self.chk_drive.isChecked() else 'false',
            'DRIVE_REMOTE': self.ed_remote.text(),
            'POST_TIME': self.ed_time.text(),
            'TIMEZONE': self.ed_tz.text(),
        }

    def _show_error(self, message: str) -> None:
        self.lbl_error.setText(message)
        self.lbl_error.setVisible(bool(message))

    def _show_feedback(self, message: str) -> None:
        self.lbl_feedback.setText(message)
        self.lbl_feedback.setVisible(bool(message))

    def _refresh_password_label(self) -> None:
        saved_user = self.service.settings()['IG_USERNAME']
        typed_user = self.ed_user.text().strip().lstrip('@')
        effective_user = typed_user or saved_user
        self.ed_pwd.setEnabled(True)
        self.btn_pwd.setEnabled(bool(effective_user))
        if not effective_user:
            self.lbl_pwd.setText('Informe o usuário e a senha para salvar tudo junto.')
            return
        if saved_user and effective_user == saved_user and self.service.has_password():
            self.lbl_pwd.setText('Guardada no cofre do Windows.')
        else:
            self.lbl_pwd.setText('Ainda não guardada no cofre do Windows.')

    def _set_task_time_busy(self, busy: bool, status_text: str = '') -> None:
        self.btn_save.setEnabled(not busy)
        self.btn_revert.setEnabled(not busy)
        self.lbl_save_status.setText(status_text if busy else '')
        self.save_progress.setRange(0, 0)
        self.save_progress_box.setVisible(busy)

    def wait(self) -> None:
        if self._task_worker is not None:
            self._task_worker.wait()

    def _save(self) -> None:
        from ..settings_store import validate

        if self._task_worker is not None and self._task_worker.isRunning():
            return
        self._show_feedback('')
        self._show_error('')
        errors = validate(self._values())
        if errors:
            self._show_error('\n'.join(errors.values()))
            return
        old_time = self.service.settings()['POST_TIME']
        pwd_to_store = self.ed_pwd.text()
        try:
            saved = self.service.save(self._values())
        except (ValueError, OSError) as exc:
            self._show_error(f'Não foi possível salvar: {exc}')
            return

        pwd_saved = False
        pwd_error = ''
        if pwd_to_store:
            try:
                self.service.save_password(pwd_to_store, username=saved['IG_USERNAME'])
                self.ed_pwd.clear()
                pwd_saved = True
            except Exception as exc:  # noqa: BLE001  # UI boundary: show inline error on keyring save failure
                pwd_error = f'Configuração salva, mas não foi possível guardar a senha: {exc}'

        self.load()
        self.saved.emit()
        if pwd_error:
            self._show_error(pwd_error)
            return

        msg = (
            'Configuração e senha salvas. O painel e a próxima publicação automática já usam os novos valores.'
            if pwd_saved
            else 'Configuração salva. O painel e a próxima publicação automática já usam os novos valores.'
        )
        new_time = saved.get('POST_TIME', old_time)
        if new_time != old_time:
            if self.task_time_fn is None:
                msg += f' Lembre de ajustar o horário da tarefa agendada para {new_time}.'
            else:
                self._pending_task_time = new_time
                self._pending_save_msg = msg
                self._set_task_time_busy(True, f'Atualizando horário da tarefa agendada para {new_time}…')
                fn = self.task_time_fn
                w = _Worker(lambda: fn(new_time))
                w.done.connect(self._on_task_time_done)
                w.failed.connect(self._on_task_time_failed)
                _RUNNING.difference_update({t for t in _RUNNING if not t.isRunning()})
                _RUNNING.add(w)
                self._task_worker = w
                w.start()
                return
        self._show_feedback(msg)

    def _on_task_time_done(self, result: object) -> None:
        if self._task_worker is not None:
            self._task_worker.wait()
            self._task_worker = None
        _RUNNING.difference_update({t for t in _RUNNING if not t.isRunning()})
        self._set_task_time_busy(False)
        if not isinstance(result, tuple) or len(result) != 2:
            raise TypeError(f'Resultado inesperado da tarefa agendada: {result!r}')
        ok = bool(result[0])
        detail = str(result[1])
        new_time = self._pending_task_time
        msg = self._pending_save_msg or (
            'Configuração salva. O painel e a próxima publicação automática já usam os novos valores.'
        )
        msg += (
            f' {detail}'
            if ok
            else f' Não consegui mudar o horário da tarefa agendada ({detail}). '
            f'Use Ativar agendamento para atualizar InstagramStoriesPessoal para {new_time}.'
        )
        self._show_feedback(msg)
        QMessageBox.information(self, 'Configuração salva', msg)

    def _on_task_time_failed(self, detail: str) -> None:
        if self._task_worker is not None:
            self._task_worker.wait()
            self._task_worker = None
        _RUNNING.difference_update({t for t in _RUNNING if not t.isRunning()})
        self._set_task_time_busy(False)
        new_time = self._pending_task_time
        msg = self._pending_save_msg or (
            'Configuração salva. O painel e a próxima publicação automática já usam os novos valores.'
        )
        msg += (
            f' Não consegui mudar o horário da tarefa agendada ({detail}). '
            f'Use Ativar agendamento para atualizar InstagramStoriesPessoal para {new_time}.'
        )
        self._show_feedback(msg)
        QMessageBox.information(self, 'Configuração salva', msg)

    def _save_password(self) -> None:
        self._show_feedback('')
        self._show_error('')
        target_user = self.ed_user.text().strip().lstrip('@') or self.service.settings()['IG_USERNAME']
        try:
            self.service.save_password(self.ed_pwd.text(), username=target_user)
        except Exception as exc:  # noqa: BLE001  # UI boundary: show inline error on keyring save failure
            self._show_error(f'Não foi possível guardar a senha: {exc}')
            return
        self.ed_pwd.clear()
        self._refresh_password_label()
        self._show_feedback('Senha guardada no Gerenciador de Credenciais do Windows.')
        self.saved.emit()


class DiagnosticsTab(QWidget):
    goto_config = Signal()
    request_sync = Signal()
    task_registered = Signal()
    login_succeeded = Signal()
    finished = Signal(str)  # nível: ok | warn | fail

    def __init__(self, service: health.HealthService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self.results: list[health.CheckResult] = []
        self._worker: _Worker | None = None
        self._on_done: Callable[[object], None] = lambda _r: None
        self._action_buttons: list[QPushButton] = []
        self._running = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)

        top = QHBoxLayout()
        self.btn_run = QPushButton('Testar tudo')
        self.btn_run.setObjectName('PrimaryButton')
        self.btn_run.setAccessibleName('Testar configuração, ferramentas e Drive')
        self.btn_login = QPushButton('Testar login no Instagram…')
        self.btn_login.setAccessibleName('Testar login no Instagram')
        top.addWidget(self.btn_run)
        top.addWidget(self.btn_login)
        top.addStretch(1)
        outer.addLayout(top)

        self.summary = QLabel('Clique em Testar tudo para conferir se está tudo certo.')
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet('font-size: 12pt; font-weight: 600; padding: 4px 2px;')
        outer.addWidget(self.summary)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setVisible(False)
        outer.addWidget(self.progress)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.body = QWidget()
        self.body_lay = QVBoxLayout(self.body)
        self.body_lay.setContentsMargins(0, 0, 0, 0)
        self.body_lay.setSpacing(8)
        self.body_lay.addStretch(1)
        self.scroll_area.setWidget(self.body)
        outer.addWidget(self.scroll_area, 1)

        hint = QLabel('Testar tudo só lê: confere arquivos, ferramentas e a pasta do Drive. '
                      'Não publica, não baixa vídeos e não mexe na conta.')
        hint.setObjectName('Muted')
        hint.setWordWrap(True)
        outer.addWidget(hint)

        self.btn_run.setMinimumHeight(38)
        self.btn_login.setMinimumHeight(38)
        self.btn_run.clicked.connect(self.run_all)
        self.btn_login.clicked.connect(self._ask_login)

    # -- execução -------------------------------------------------------------------------
    def _set_running(self, running: bool) -> None:
        self._running = running
        self.btn_run.setEnabled(not running)
        self.btn_login.setEnabled(not running)
        for btn in self._action_buttons:
            btn.setEnabled(not running)
        self.progress.setRange(0, 0)
        self.progress.setVisible(running)

    def _start(self, fn: Callable[[], object], on_done: Callable[[object], None]) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self._set_running(True)
        w = _Worker(fn)
        self._on_done = on_done
        w.done.connect(self._worker_done)
        w.failed.connect(self._worker_failed)
        # Mantém a thread referenciada até terminar, mesmo que a aba seja destruída antes.
        # Só é solto aqui, na thread principal e já parada; soltar de dentro da própria thread aborta o Qt.
        _RUNNING.difference_update({t for t in _RUNNING if not t.isRunning()})
        _RUNNING.add(w)
        self._worker = w
        w.start()

    def _worker_done(self, result: object) -> None:
        self._set_running(False)
        if self._worker is not None:
            self._worker.wait()  # já saiu do run(); libera para encadear outro teste
        self._on_done(result)

    def _worker_failed(self, message: str) -> None:
        self._set_running(False)
        if self._worker is not None:
            self._worker.wait()
        self.summary.setText(f'O teste não pôde terminar: {message}')

    # -- consertos ------------------------------------------------------------------------
    def install(self, tool: str) -> None:
        pkg = tools.PACKAGES[tool]
        names = 'ffmpeg e ffprobe' if pkg is tools.PACKAGES['ffmpeg'] else tool
        ans = QMessageBox.question(
            self, f'Instalar {names}',
            f'Vou baixar e instalar {names} pelo Gerenciador de Pacotes do Windows (winget, pacote {pkg.winget_id}). '
            'Leva de 1 a 5 minutos e o Windows pode pedir permissão.\n\nContinuar?',
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.summary.setText(f'Baixando e instalando {names}… (pode levar alguns minutos)')
        self._start(lambda: self.service.install_tool(tool), lambda r: self._after_fix(r, tool))

    def connect_drive(self) -> None:
        ans = QMessageBox.question(
            self, 'Conectar Google Drive',
            'O navegador vai abrir para você entrar na sua conta Google e autorizar o rclone '
            'com acesso somente leitura. Depois volte para cá.\n\nContinuar?',
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.summary.setText('Aguardando a autorização no navegador…')
        self._start(self.service.connect_drive, lambda r: self._after_fix(r, 'drive'))

    def _after_fix(self, result: object, what: str) -> None:
        if not isinstance(result, tuple) or len(result) != 2:
            raise TypeError(f'Resultado inesperado: {result!r}')
        ok = bool(result[0])
        message = str(result[1])
        if ok:
            QMessageBox.information(self, 'Pronto', message)
            self.run_all()
        else:
            self.show_help(what, failure=message)
            self.run_offline()

    def show_help(self, what: str, *, failure: str = '') -> None:
        if what == 'drive':
            steps, url, title = tools.DRIVE_STEPS, 'https://rclone.org/drive/', 'Como conectar o Google Drive'
        else:
            pkg = tools.PACKAGES[what]
            steps, url, title = pkg.manual_steps, pkg.download_url, f'Como instalar {what}'
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setIcon(QMessageBox.Icon.Warning if failure else QMessageBox.Icon.Information)
        box.setText(f'Não deu para fazer sozinho: {failure}\n\nFaça assim:' if failure else 'Faça assim:')
        box.setInformativeText(steps)
        btn_open = box.addButton('Abrir página de download' if what != 'drive' else 'Abrir instruções',
                                 QMessageBox.ButtonRole.ActionRole)
        box.addButton('Fechar', QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is btn_open:
            QDesktopServices.openUrl(QUrl(url))

    def run_all(self) -> None:
        self.summary.setText('Testando…')
        self._start(lambda: self.service.offline() + self.service.active(), self._show_results)

    def run_offline(self) -> None:
        """Checagem rápida e local em segundo plano (sem Agendador, rede ou subprocessos).

        Usada ao abrir o app e ao salvar a configuração; o teste completo roda
        quando o usuário clica em Testar tudo.
        """
        if self._worker is not None and self._worker.isRunning():
            return
        self.summary.setText('Verificando configuração local…')
        self._start(lambda: self.service.offline(include_schedule=False), self._show_results)

    def wait(self) -> None:
        if self._worker is not None:
            self._worker.wait()

    def register_task(self) -> None:
        self.summary.setText('Ativando agendamento diário no Windows…')
        self._start(self.service.register_task, self._after_register_task)

    def _after_register_task(self, result: object) -> None:
        if not isinstance(result, tuple) or len(result) != 2:
            raise TypeError(f'Resultado inesperado: {result!r}')
        ok = bool(result[0])
        message = str(result[1])
        if not ok:
            QMessageBox.warning(self, 'Agendamento do Windows', message)
        self.task_registered.emit()
        self._start(lambda: self.service.offline(include_schedule=True), self._show_results)

    def _ask_login(self) -> None:
        ans = QMessageBox.question(
            self, 'Testar login no Instagram',
            'Isso faz um login real no Instagram com o usuário e a senha guardados e salva a sessão. '
            'Não publica nada. Logins repetidos podem gerar verificação de segurança; faça só quando precisar.\n\nContinuar?',
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.run_login()

    def run_login(self) -> None:
        self.summary.setText('Entrando no Instagram…')
        self._start(self.service.login, self._merge_login)

    def _merge_login(self, result: object) -> None:
        assert isinstance(result, health.CheckResult)
        self._show_results([r for r in self.results if r.id != 'ig_login'] + [result])
        if result.status == health.OK:
            self.login_succeeded.emit()

    # -- apresentação ---------------------------------------------------------------------
    def _show_results(self, results: object) -> None:
        if not isinstance(results, Iterable):
            raise TypeError(f'Resultados inesperados: {results!r}')
        self.results = [r for r in results if isinstance(r, health.CheckResult)]
        self._action_buttons.clear()
        while self.body_lay.count() > 1:
            item = self.body_lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        group = QFrame()
        group.setObjectName('Card')
        glay = QVBoxLayout(group)
        glay.setContentsMargins(0, 0, 0, 0)
        glay.setSpacing(0)
        for i, r in enumerate(self.results):
            if i:
                line = QFrame()
                line.setObjectName('Hairline')
                glay.addWidget(line)
            glay.addWidget(self._row(r))
        self.body_lay.insertWidget(self.body_lay.count() - 1, group)
        level, text = health.summarize(self.results)
        color = {health.OK: PALETTE['success'], health.WARN: PALETTE['attention'], health.FAIL: PALETTE['attention']}[level]
        self.summary.setStyleSheet(f'font-size: 12pt; font-weight: 600; padding: 4px 2px; color: {color};')
        self.summary.setText(text)
        self.finished.emit(level)

    def _row(self, r: health.CheckResult) -> QWidget:
        row = QWidget()
        row.setObjectName('Row')
        lay = QHBoxLayout(row)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(12)
        word, fg, _bg = _BADGES[r.status]
        dot = QLabel('●')
        dot.setStyleSheet(f'color: {fg}; font-size: 11pt;')
        dot.setAccessibleName(word)
        lay.addWidget(dot)
        col = QVBoxLayout()
        col.setSpacing(2)
        title = QLabel(r.label)
        title.setStyleSheet('font-weight: 600;')
        title.setWordWrap(True)
        col.addWidget(title)
        extra = r.detail if r.status in (health.OK, health.SKIP) else (r.fix or r.detail)
        if r.status in (health.WARN, health.FAIL) and r.detail and r.fix:
            extra = f'{r.detail} — {r.fix}'
        if extra:
            d = QLabel(extra)
            d.setWordWrap(True)
            d.setObjectName('Muted')
            col.addWidget(d)
        lay.addLayout(col, 1)
        if r.status in (health.FAIL, health.WARN):
            for btn in self._fix_buttons(r):
                btn.setEnabled(not self._running)
                self._action_buttons.append(btn)
                lay.addWidget(btn)
        state = QLabel(word)
        state.setStyleSheet(f'color: {fg}; font-weight: 600;')
        lay.addWidget(state)
        return row

    def _fix_buttons(self, r: health.CheckResult) -> list[QPushButton]:
        out: list[QPushButton] = []

        def add(text: str, slot: Callable[[], None], *, accessible_name: str, primary: bool = False) -> None:
            b = QPushButton(text)
            b.setAccessibleName(accessible_name)
            if primary:
                b.setObjectName('PrimaryButton')
            b.clicked.connect(lambda _=False: slot())
            out.append(b)

        if r.action.startswith('install:'):
            tool = r.action.split(':', 1)[1]
            add('Instalar', lambda: self.install(tool), accessible_name=f'Instalar {tool} ({r.label})', primary=True)
            add('Como fazer', lambda: self.show_help(tool), accessible_name=f'Como instalar {tool} ({r.label})')
        elif r.action == 'drive_auth':
            add('Conectar Drive', self.connect_drive, accessible_name=f'Conectar Drive ({r.label})', primary=True)
            add('Como fazer', lambda: self.show_help('drive'), accessible_name=f'Como conectar o Google Drive ({r.label})')
        elif r.action == 'login':
            add('Entrar', self._ask_login, accessible_name=f'Entrar no Instagram ({r.label})', primary=True)
        elif r.action == 'sync':
            add('Atualizar fila', self.request_sync.emit, accessible_name=f'Atualizar fila ({r.label})')
        elif r.action == 'register_task':
            add('Ativar agendamento', self.register_task, accessible_name=f'Ativar agendamento ({r.label})', primary=True)
        if r.tab == 'config':
            add('Configurar', self.goto_config.emit, accessible_name=f'Configurar {r.label}')
        return out
