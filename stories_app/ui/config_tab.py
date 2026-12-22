"""Aba Configuração do painel."""
from __future__ import annotations

import functools
from collections.abc import Callable

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import health, settings_store
from .controller import UIStateController
from .theme import PALETTE
from .widgets import AsyncProgressBar
from .workers import CallableWorker, WorkerPool


class ConfigTab(QWidget):
    saved = Signal()

    def __init__(
        self,
        service: health.HealthService,
        parent: QWidget | None = None,
        *,
        task_time_fn: Callable[[str], tuple[bool, str]] | None = None,
        controller: UIStateController | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.task_time_fn = task_time_fn
        self._has_shared_controller = controller is not None
        self.controller = controller if controller is not None else UIStateController(self)
        self._initial_values: dict[str, str] = {}
        self._worker_pool = WorkerPool(self)
        self._worker: CallableWorker | None = None
        self._cached_settings: dict[str, str] = dict(settings_store.DEFAULTS)
        self._cached_has_password: bool = False
        self._session_saved_password_users: set[str] = set()
        self._request_seq: int = 0
        self._saving: bool = False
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
        self.ed_remote.setAccessibleName('Pasta sincronizada no Google Drive')
        self.ed_remote.setPlaceholderText('Ex.: MeuDrive:InstagramStories/Entrada')
        self.ed_time = QLineEdit()
        self.ed_time.setAccessibleName('Horário de publicação, HH:MM')
        self.ed_time.setMaximumWidth(110)
        self.cmb_tz = QComboBox()
        self.cmb_tz.setAccessibleName('Fuso horário')
        self._populate_timezones()

        form.addRow('Usuário do Instagram', self.ed_user)
        form.addRow('', self.chk_drive)
        form.addRow('Pasta no Drive', self.ed_remote)
        form.addRow('Horário diário', self.ed_time)
        form.addRow('Fuso horário', self.cmb_tz)

        self.lbl_error = QLabel('')
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setStyleSheet(f'color: {PALETTE["danger"]}; font-weight: 600;')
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

        self.progress_bar = AsyncProgressBar()
        self.save_progress_box = self.progress_bar
        self.lbl_save_status = self.progress_bar.lbl_status
        self.save_progress = self.progress_bar.progress
        form.addRow('', self.progress_bar)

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
        self.lbl_pwd_error = QLabel('')
        self.lbl_pwd_error.setWordWrap(True)
        self.lbl_pwd_error.setStyleSheet(f'color: {PALETTE["danger"]}; font-weight: 600;')
        self.lbl_pwd_error.setVisible(False)
        self.lbl_pwd_feedback = QLabel('')
        self.lbl_pwd_feedback.setWordWrap(True)
        self.lbl_pwd_feedback.setStyleSheet(f'color: {PALETTE["success"]}; font-weight: 600;')
        self.lbl_pwd_feedback.setVisible(False)
        pwd.addRow('Senha', self.lbl_pwd)
        pwd.addRow('', self.ed_pwd)
        pwd.addRow('', self.btn_pwd)
        pwd.addRow('', self.lbl_pwd_error)
        pwd.addRow('', self.lbl_pwd_feedback)
        note = QLabel('A senha vai direto para o Gerenciador de Credenciais do Windows. '
                      'Ela não é salva nos arquivos de configuração nem aparece depois.')
        note.setObjectName('Muted')
        note.setWordWrap(True)
        pwd.addRow('', note)

        outer.addWidget(self._group_title('Instagram e envio'))
        outer.addWidget(card)
        outer.addWidget(self._group_title('Senha'))
        outer.addWidget(pwd_card)
        outer.addStretch(1)

        for w in (self.ed_user, self.ed_remote, self.ed_time, self.cmb_tz, self.ed_pwd):
            w.setMinimumHeight(36)
        for b in (self.btn_save, self.btn_revert, self.btn_pwd):
            b.setMinimumHeight(38)

        self._apply_loaded_settings(self._cached_settings)
        self.btn_save.clicked.connect(self.save)
        self.btn_revert.clicked.connect(self._revert)
        self.btn_pwd.clicked.connect(self._save_password)
        self.ed_user.textChanged.connect(self._on_user_text_changed)
        self.chk_drive.toggled.connect(self._on_drive_toggled)
        self.ed_remote.textChanged.connect(self._on_form_changed)
        self.ed_time.textChanged.connect(self._on_form_changed)
        self.cmb_tz.currentIndexChanged.connect(self._on_form_changed)
        self.ed_pwd.textChanged.connect(self._on_pwd_text_changed)
        self.controller.busy_changed.connect(self._on_busy_changed)
        self.load()

    @staticmethod
    def _group_title(text: str) -> QLabel:
        lbl = QLabel(text.upper())
        lbl.setObjectName('GroupTitle')
        return lbl

    def _populate_timezones(self, current_tz: str | None = None) -> None:
        self.cmb_tz.clear()
        for label, iana in settings_store.BRAZIL_TIMEZONES:
            self.cmb_tz.addItem(label, iana)
        if current_tz and self.cmb_tz.findData(current_tz) < 0:
            self.cmb_tz.addItem(f'Personalizado ({current_tz})', current_tz)

    def _next_request_id(self) -> int:
        self._request_seq += 1
        return self._request_seq

    def _mark_user_edited(self, *_args: object) -> None:
        self._request_seq += 1

    def _on_user_text_changed(self, _text: str) -> None:
        self._mark_user_edited()
        self._update_controls_state()

    def _on_drive_toggled(self, _checked: bool) -> None:
        self._mark_user_edited()
        self._update_controls_state()

    def _on_pwd_text_changed(self, _text: str) -> None:
        self._show_pwd_error('')
        self._update_controls_state()

    def _start_worker(
        self,
        fn: Callable[[], object],
        on_done: Callable[[object], None],
        on_failed: Callable[[str], None],
    ) -> CallableWorker:
        w = CallableWorker(fn)
        w.completed.connect(on_done)
        w.failed.connect(on_failed)
        w.finished.connect(functools.partial(self._clear_worker, w))
        self._worker = w
        self._worker_pool.start(w)
        return w

    def _clear_worker(self, w: CallableWorker) -> None:
        if self._worker is w:
            self._worker = None

    def _apply_loaded_settings(self, s: dict[str, str]) -> None:
        with (
            QSignalBlocker(self.ed_user),
            QSignalBlocker(self.chk_drive),
            QSignalBlocker(self.ed_remote),
            QSignalBlocker(self.ed_time),
            QSignalBlocker(self.cmb_tz),
        ):
            self.ed_user.setText(s['IG_USERNAME'])
            self.chk_drive.setChecked(s['DRIVE_ENABLED'] == 'true')
            self.ed_remote.setText(s['DRIVE_REMOTE'])
            self.ed_remote.setEnabled(self.chk_drive.isChecked())
            self.ed_time.setText(s['POST_TIME'])
            tz = s['TIMEZONE']
            self._populate_timezones(tz)
            idx = self.cmb_tz.findData(tz)
            self.cmb_tz.setCurrentIndex(idx if idx >= 0 else 0)
        self.lbl_error.setText('')
        self.lbl_error.setVisible(False)
        self.lbl_feedback.setText('')
        self.lbl_feedback.setVisible(False)
        self.lbl_pwd_error.setText('')
        self.lbl_pwd_error.setVisible(False)
        self.lbl_pwd_feedback.setText('')
        self.lbl_pwd_feedback.setVisible(False)
        self._initial_values = self._values()
        self._update_controls_state()

    def load(self) -> None:
        if self._saving:
            return
        req_id = self._next_request_id()

        def _do_load() -> tuple[dict[str, str], bool]:
            s = self.service.settings()
            has_pwd = self.service.has_password(username=s['IG_USERNAME'])
            return s, has_pwd

        self._start_worker(
            _do_load,
            functools.partial(self._on_load_done, req_id),
            functools.partial(self._on_load_failed, req_id),
        )

    def _revert(self) -> None:
        if self._saving:
            return
        self.ed_pwd.clear()
        self._show_error('')
        self._show_pwd_error('')
        self._show_feedback('')
        self._apply_loaded_settings(self._cached_settings)
        self.load()

    def _on_load_done(self, req_id: int, result: object) -> None:
        if req_id != self._request_seq:
            return
        if not isinstance(result, tuple) or len(result) != 2:
            return
        s, has_pwd = result
        self._cached_settings = dict(s)
        self._cached_has_password = bool(has_pwd)
        loaded_user = self._cached_settings.get('IG_USERNAME', '')
        if loaded_user:
            if self._cached_has_password:
                self._session_saved_password_users.add(loaded_user)
            else:
                self._session_saved_password_users.discard(loaded_user)
        self.ed_pwd.clear()
        self._apply_loaded_settings(self._cached_settings)

    def _on_load_failed(self, req_id: int, detail: str) -> None:
        if req_id != self._request_seq:
            return
        self._show_error(f'Não foi possível carregar configuração: {detail}')

    def _values(self) -> dict[str, str]:
        return {
            'IG_USERNAME': self.ed_user.text(),
            'DRIVE_ENABLED': 'true' if self.chk_drive.isChecked() else 'false',
            'DRIVE_REMOTE': self.ed_remote.text(),
            'POST_TIME': self.ed_time.text(),
            'TIMEZONE': str(self.cmb_tz.currentData() or 'America/Sao_Paulo'),
        }

    def _is_dirty(self) -> bool:
        return self._values() != self._initial_values or bool(self.ed_pwd.text())

    def _on_form_changed(self, *_args: object) -> None:
        self._mark_user_edited()
        self._update_controls_state()

    def _on_busy_changed(self, _busy: bool) -> None:
        self._update_controls_state()

    def _update_controls_state(self) -> None:
        busy = self.controller.is_busy
        dirty = self._is_dirty()
        self.ed_user.setEnabled(not busy)
        self.chk_drive.setEnabled(not busy)
        self.ed_remote.setEnabled((not busy) and self.chk_drive.isChecked())
        self.ed_time.setEnabled(not busy)
        self.cmb_tz.setEnabled(not busy)
        self.ed_pwd.setEnabled(not busy)
        self.btn_save.setEnabled((not busy) and dirty)
        self.btn_revert.setEnabled((not busy) and dirty)
        self._refresh_password_label()

    def _show_error(self, message: str) -> None:
        self.lbl_error.setText(message)
        self.lbl_error.setVisible(bool(message))

    def _show_pwd_error(self, message: str) -> None:
        self.lbl_pwd_error.setText(message)
        self.lbl_pwd_error.setVisible(bool(message))

    def _show_feedback(self, message: str) -> None:
        self.lbl_feedback.setText(message)
        self.lbl_feedback.setVisible(bool(message))

    def _refresh_password_label(self) -> None:
        busy = self.controller.is_busy
        saved_user = self._cached_settings.get('IG_USERNAME', '')
        typed_user = self.ed_user.text().strip().lstrip('@')
        effective_user = typed_user or saved_user
        self.ed_pwd.setEnabled(not busy)
        self.btn_pwd.setEnabled(
            (not busy) and bool(effective_user) and (not self._saving) and bool(self.ed_pwd.text())
        )
        if not effective_user:
            self.lbl_pwd.setText('Informe o usuário e a senha para salvar tudo junto.')
            return
        if saved_user and effective_user == saved_user and self._cached_has_password:
            self.lbl_pwd.setText('Guardada no cofre do Windows.')
        elif effective_user in self._session_saved_password_users:
            self.lbl_pwd.setText(
                f'Guardada no cofre do Windows para @{effective_user}. '
                'Salve a configuração acima para usar este usuário.'
            )
        else:
            self.lbl_pwd.setText('Ainda não guardada no cofre do Windows.')

    def _set_saving(self, busy: bool, message: str = '') -> None:
        self._saving = busy
        if busy:
            self.controller.begin_operation('config_save', message or 'Salvando configuração…')
            self.progress_bar.start(message or 'Salvando configuração…', cancellable=False)
        else:
            self.controller.end_operation('config_save')
            self.progress_bar.stop()
        self._update_controls_state()

    def save(self) -> None:
        """Valida e salva as configurações atuais (e senha, se informada)."""
        self._save()

    def _save(self) -> None:
        if self._saving or self.controller.is_busy:
            return
        from ..settings_store import normalize, validate

        self._show_feedback('')
        self._show_error('')
        self._show_pwd_error('')
        values = self._values()
        errors = validate(values)
        if errors:
            self._show_error('\n'.join(errors.values()))
            return
        norm = normalize(values)
        pwd_to_store = self.ed_pwd.text()
        req_id = self._next_request_id()
        task_fn = self.task_time_fn
        expected_new_time = norm['POST_TIME']
        expected_old_time = self._cached_settings.get('POST_TIME', '')
        if task_fn is not None and expected_old_time and expected_new_time != expected_old_time:
            status_msg = f'Atualizando horário da tarefa agendada para {expected_new_time}…'
        else:
            status_msg = 'Salvando configuração…'
        self._set_saving(True, status_msg)

        def _do_save() -> dict[str, object]:
            old_time = self.service.settings()['POST_TIME']
            saved = self.service.save(values)
            pwd_saved = False
            pwd_error = ''
            if pwd_to_store:
                try:
                    self.service.save_password(pwd_to_store, username=saved['IG_USERNAME'])
                    pwd_saved = True
                except Exception as exc:  # noqa: BLE001  # UI boundary: show inline error on keyring save failure
                    pwd_error = f'Configuração salva, mas não foi possível guardar a senha: {exc}'
            has_pwd = True if pwd_saved else self.service.has_password(username=saved['IG_USERNAME'])
            new_time = saved.get('POST_TIME', old_time)
            task_time_ran = False
            task_time_result: object = None
            task_time_error = ''
            if new_time != old_time and task_fn is not None:
                task_time_ran = True
                try:
                    task_time_result = task_fn(new_time)
                except Exception as exc:  # noqa: BLE001  # UI boundary: report schedule update error
                    task_time_error = str(exc)
            return {
                'old_time': old_time,
                'saved': saved,
                'pwd_saved': pwd_saved,
                'pwd_error': pwd_error,
                'has_password': has_pwd,
                'task_time_ran': task_time_ran,
                'task_time_result': task_time_result,
                'task_time_error': task_time_error,
            }

        self._start_worker(
            _do_save,
            functools.partial(self._on_save_done, req_id),
            functools.partial(self._on_save_failed, req_id),
        )

    def _on_save_done(self, req_id: int, result: object) -> None:
        if not isinstance(result, dict):
            self._set_saving(False)
            return
        saved = dict(result['saved'])  # type: ignore[arg-type]
        old_time = str(result.get('old_time') or '')
        pwd_saved = bool(result.get('pwd_saved'))
        pwd_error = str(result.get('pwd_error') or '')
        has_pwd = bool(result.get('has_password'))
        task_time_ran = bool(result.get('task_time_ran'))
        task_time_result = result.get('task_time_result')
        task_time_error = str(result.get('task_time_error') or '')

        self._cached_settings = saved
        self._cached_has_password = has_pwd
        saved_user = saved.get('IG_USERNAME', '')
        if saved_user:
            if has_pwd:
                self._session_saved_password_users.add(saved_user)
            else:
                self._session_saved_password_users.discard(saved_user)
        if pwd_saved:
            self.ed_pwd.clear()
        if req_id == self._request_seq:
            self._apply_loaded_settings(self._cached_settings)
        else:
            self._refresh_password_label()

        if pwd_error:
            self._show_pwd_error(pwd_error)
            if not task_time_ran:
                self._set_saving(False)
                self.saved.emit()
                return

        msg = (
            'Configuração e senha salvas. O painel e a próxima publicação automática já usam os novos valores.'
            if pwd_saved
            else 'Configuração salva. O painel e a próxima publicação automática já usam os novos valores.'
        )
        new_time = saved.get('POST_TIME', old_time)
        if task_time_ran:
            if task_time_error:
                self._on_task_time_failed(task_time_error, new_time, msg)
            else:
                self._on_task_time_done(task_time_result, new_time, msg)
            return
        if new_time != old_time and self.task_time_fn is None:
            msg += f' Lembre de ajustar o horário da tarefa agendada para {new_time}.'
        self._set_saving(False)
        self.controller.notify_feedback(msg)
        if not self._has_shared_controller:
            self._show_feedback(msg)
        self.saved.emit()

    def _on_save_failed(self, _req_id: int, detail: str) -> None:
        self._set_saving(False)
        self._show_error(f'Não foi possível salvar: {detail}')

    def _set_saving_schedule(self, busy: bool, message: str = '') -> None:
        self._set_saving(busy, message or 'Atualizando agendamento…')

    def _on_task_time_done(self, result: object, new_time: str, base_msg: str) -> None:
        self._set_saving_schedule(False)
        ok, detail = (
            (bool(result[0]), str(result[1]))
            if isinstance(result, tuple) and len(result) == 2
            else (False, str(result))
        )
        msg = base_msg + (
            f' {detail}'
            if ok
            else f' Não consegui mudar o horário da tarefa agendada ({detail}). '
            f'Use Ativar agendamento para atualizar o agendamento diário para {new_time}.'
        )
        if ok:
            self._show_error('')
            self.controller.notify_feedback(msg)
            if not self._has_shared_controller:
                self._show_feedback(msg)
            self.saved.emit()
        else:
            self._show_feedback('')
            self._show_error(msg)
            self.saved.emit()
            QMessageBox.warning(self, 'Configuração salva', msg)

    def _on_task_time_failed(self, detail: str, new_time: str, base_msg: str) -> None:
        self._set_saving_schedule(False)
        msg = (
            f'{base_msg} Não consegui mudar o horário da tarefa agendada ({detail}). '
            f'Use Ativar agendamento para atualizar o agendamento diário para {new_time}.'
        )
        self._show_feedback('')
        self._show_error(msg)
        self.saved.emit()
        QMessageBox.warning(self, 'Configuração salva', msg)

    def wait(self) -> None:
        self._worker_pool.wait_all()

    def _save_password(self) -> None:
        if self._saving or self.controller.is_busy:
            return
        password = self.ed_pwd.text()
        if not password:
            return
        self._show_feedback('')
        self._show_error('')
        self._show_pwd_error('')
        self.lbl_pwd_feedback.setText('')
        self.lbl_pwd_feedback.setVisible(False)
        typed_user = self.ed_user.text().strip().lstrip('@')
        cached_user = self._cached_settings.get('IG_USERNAME', '')
        req_id = self._next_request_id()
        self._set_saving(True, 'Guardando senha no cofre do Windows…')

        def _do_save_password() -> dict[str, object]:
            saved_user = cached_user or self.service.settings()['IG_USERNAME']
            target_user = typed_user or saved_user
            had_password = self.service.has_password(username=target_user)
            self.service.save_password(password, username=target_user)
            return {
                'saved_user': saved_user,
                'target_user': target_user,
                'had_password': had_password,
            }

        self._start_worker(
            _do_save_password,
            functools.partial(self._on_save_password_done, req_id),
            functools.partial(self._on_save_password_failed, req_id),
        )

    def _on_save_password_done(self, _req_id: int, result: object) -> None:
        if not isinstance(result, dict):
            self._set_saving(False)
            return
        saved_user = str(result.get('saved_user') or '')
        target_user = str(result.get('target_user') or '')
        had_password = bool(result.get('had_password'))
        if saved_user and not self._cached_settings.get('IG_USERNAME'):
            self._cached_settings['IG_USERNAME'] = saved_user
        if target_user:
            self._session_saved_password_users.add(target_user)
        if saved_user and target_user == saved_user:
            self._cached_has_password = True
        self.ed_pwd.clear()
        self._set_saving(False)
        pwd_msg = 'Senha atualizada no cofre do Windows.' if had_password else 'Senha guardada no cofre do Windows.'
        self.controller.notify_feedback(pwd_msg)
        if not self._has_shared_controller:
            self.lbl_pwd_feedback.setText(pwd_msg)
            self.lbl_pwd_feedback.setVisible(True)
        self.saved.emit()

    def _on_save_password_failed(self, _req_id: int, detail: str) -> None:
        self._set_saving(False)
        self.lbl_pwd_feedback.setVisible(False)
        self._show_pwd_error(f'Não foi possível guardar a senha: {detail}')
