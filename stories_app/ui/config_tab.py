"""Aba Configuração do painel."""

from __future__ import annotations

import functools
from collections.abc import Callable

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import health, settings_store
from ..sanitizer import sanitize_text
from .config_helpers import (
    apply_update_controls,
    build_account_card,
    build_schedule_card,
    build_status_and_action_bars,
    build_updates_card,
    confirm_revert_config,
    format_schedule_error_message,
    run_config_save,
    set_field_invalid,
)
from .controller import UIStateController
from .shell_widgets import ActionErrorBanner
from .widgets import AsyncProgressBar
from .workers import CallableWorker, WorkerPool


class ConfigTab(QWidget):
    saved = Signal()
    dirty_changed = Signal(bool)
    open_video_folder_requested = Signal()
    check_updates_requested = Signal()
    release_notes_requested = Signal()
    auto_updates_toggled = Signal(bool)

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
        self.controller = (
            controller if controller is not None else UIStateController(self)
        )
        self._initial_values: dict[str, str] = {}
        self._worker_pool = WorkerPool(self)
        self._worker: CallableWorker | None = None
        self._cached_settings: dict[str, str] = dict(settings_store.DEFAULTS)
        self._cached_has_password: bool = False
        self._session_saved_password_users: set[str] = set()
        self._request_seq: int = 0
        self._saving: bool = False
        self._loading: bool = False
        self._initial_load_done: bool = False
        self._last_dirty: bool = False
        self._pending_schedule_retry_time: str | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        body = QWidget()
        outer = QVBoxLayout(body)
        outer.setContentsMargins(4, 8, 4, 8)
        outer.setSpacing(8)
        self.scroll_area.setWidget(body)
        root.addWidget(self.scroll_area, 1)

        self.ed_user: QLineEdit
        self.lbl_user_error: QLabel
        self.lbl_pwd: QLabel
        self.ed_pwd: QLineEdit
        self.btn_toggle_pwd: QPushButton
        self.lbl_pwd_error: QLabel
        self.chk_drive: QCheckBox
        self.ed_remote: QLineEdit
        self.lbl_remote_error: QLabel
        self.ed_time: QLineEdit
        self.lbl_time_hint: QLabel
        self.lbl_time_error: QLabel
        self.cmb_tz: QComboBox
        self.lbl_tz_error: QLabel
        self.btn_open_folder: QPushButton
        self.lbl_video_dir: QLabel
        self.progress_bar: AsyncProgressBar
        self.save_progress_box: AsyncProgressBar
        self.lbl_save_status: QLabel
        self.save_progress: object
        self.lbl_feedback: QLabel
        self.error_banner: ActionErrorBanner
        self.lbl_error: QLabel
        self.btn_retry_load: QPushButton
        self.lbl_dirty_status: QLabel
        self.btn_revert: QPushButton
        self.btn_save: QPushButton
        self.lbl_app_version: QLabel
        self.lbl_update_status: QLabel
        self.btn_check_updates: QPushButton
        self.btn_release_notes: QPushButton
        self.chk_auto_updates: QCheckBox

        account_card = build_account_card(self)
        schedule_card = build_schedule_card(self)
        self.updates_card = build_updates_card(self)
        self._field_widgets: dict[str, QWidget] = {
            "IG_USERNAME": self.ed_user,
            "DRIVE_REMOTE": self.ed_remote,
            "POST_TIME": self.ed_time,
            "TIMEZONE": self.cmb_tz,
        }
        self._field_errors: dict[str, QLabel] = {
            "IG_USERNAME": self.lbl_user_error,
            "DRIVE_REMOTE": self.lbl_remote_error,
            "POST_TIME": self.lbl_time_error,
            "TIMEZONE": self.lbl_tz_error,
        }

        outer.addWidget(self._group_title("Conta do Instagram"))
        outer.addWidget(account_card)
        outer.addWidget(self._group_title("Envio e agendamento"))
        outer.addWidget(schedule_card)
        outer.addWidget(self._group_title("Atualizações do aplicativo"))
        outer.addWidget(self.updates_card)
        outer.addStretch(1)

        status_box, action_bar = build_status_and_action_bars(self)
        root.addWidget(status_box)
        root.addWidget(action_bar)

        for w in (self.ed_user, self.ed_remote, self.ed_time, self.cmb_tz, self.ed_pwd):
            w.setMinimumHeight(36)
        for b in (self.btn_save, self.btn_revert, self.btn_toggle_pwd):
            b.setMinimumHeight(36)

        self._apply_loaded_settings(self._cached_settings)
        self.btn_save.clicked.connect(self.save)
        self.btn_revert.clicked.connect(self._revert)
        self.ed_user.textChanged.connect(self._on_user_text_changed)
        self.chk_drive.toggled.connect(self._on_drive_toggled)
        self.ed_remote.textChanged.connect(
            functools.partial(self._on_field_changed, "DRIVE_REMOTE")
        )
        self.ed_time.textChanged.connect(
            functools.partial(self._on_field_changed, "POST_TIME")
        )
        self.cmb_tz.currentIndexChanged.connect(
            functools.partial(self._on_field_changed, "TIMEZONE")
        )
        self.ed_pwd.textChanged.connect(self._on_pwd_text_changed)
        self.controller.busy_changed.connect(self._on_busy_changed)
        self.load()

    @staticmethod
    def _group_title(text: str) -> QLabel:
        lbl = QLabel(text.upper())
        lbl.setObjectName("GroupTitle")
        return lbl

    def _populate_timezones(self, current_tz: str | None = None) -> None:
        self.cmb_tz.clear()
        for label, iana in settings_store.BRAZIL_TIMEZONES:
            self.cmb_tz.addItem(label, iana)
        if current_tz and self.cmb_tz.findData(current_tz) < 0:
            self.cmb_tz.addItem(f"Personalizado ({current_tz})", current_tz)

    def _next_request_id(self) -> int:
        self._request_seq += 1
        return self._request_seq

    def _mark_user_edited(self, *_args: object) -> None:
        self._request_seq += 1

    def _toggle_password_visibility(self) -> None:
        showing = self.ed_pwd.echoMode() == QLineEdit.EchoMode.Normal
        self.ed_pwd.setEchoMode(
            QLineEdit.EchoMode.Password if showing else QLineEdit.EchoMode.Normal
        )
        self.btn_toggle_pwd.setText("Mostrar" if showing else "Ocultar")

    def _clear_password_input(self) -> None:
        with QSignalBlocker(self.ed_pwd):
            self.ed_pwd.clear()
        self.ed_pwd.setEchoMode(QLineEdit.EchoMode.Password)
        self.btn_toggle_pwd.setText("Mostrar")

    def _clear_field_error(self, key: str) -> None:
        lbl = self._field_errors.get(key)
        if lbl is not None:
            lbl.setText("")
            lbl.setVisible(False)
        widget = self._field_widgets.get(key)
        if widget is not None:
            set_field_invalid(widget, False)

    def _clear_all_field_errors(self) -> None:
        for key in self._field_errors:
            self._clear_field_error(key)

    def _show_field_errors(self, errors: dict[str, str]) -> None:
        self._clear_all_field_errors()
        first_widget: QWidget | None = None
        fallback_msgs: list[str] = []
        for key, msg in errors.items():
            lbl = self._field_errors.get(key)
            widget = self._field_widgets.get(key)
            if lbl is not None and widget is not None:
                lbl.setText(msg)
                lbl.setVisible(True)
                set_field_invalid(widget, True)
                if first_widget is None:
                    first_widget = widget
            else:
                fallback_msgs.append(msg)
        if fallback_msgs:
            self._show_error("\n".join(fallback_msgs))
        if first_widget is not None:
            first_widget.setFocus()
            self.scroll_area.ensureWidgetVisible(first_widget)

    def _on_user_text_changed(self, _text: str) -> None:
        self._clear_field_error("IG_USERNAME")
        self._mark_user_edited()
        self._update_controls_state()

    def _on_drive_toggled(self, _checked: bool) -> None:
        self._clear_field_error("DRIVE_REMOTE")
        self._mark_user_edited()
        self._update_controls_state()

    def _on_field_changed(self, key: str, *_args: object) -> None:
        self._clear_field_error(key)
        self._mark_user_edited()
        self._update_controls_state()

    def _on_pwd_text_changed(self, _text: str) -> None:
        self._mark_user_edited()
        self._show_pwd_error("")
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
            self.ed_user.setText(s["IG_USERNAME"])
            self.chk_drive.setChecked(s["DRIVE_ENABLED"] == "true")
            self.ed_remote.setText(s["DRIVE_REMOTE"])
            self.ed_remote.setEnabled(self.chk_drive.isChecked())
            self.ed_time.setText(s["POST_TIME"])
            tz = s["TIMEZONE"]
            self._populate_timezones(tz)
            idx = self.cmb_tz.findData(tz)
            self.cmb_tz.setCurrentIndex(idx if idx >= 0 else 0)
        self._clear_all_field_errors()
        self.error_banner.hide_banner()
        self.lbl_feedback.setText("")
        self.lbl_feedback.setVisible(False)
        self.lbl_pwd_error.setText("")
        self.lbl_pwd_error.setVisible(False)
        self._initial_values = self._values()
        self._update_controls_state()

    def load(self) -> None:
        if self._saving or self._loading or self.controller.is_busy:
            return
        req_id = self._next_request_id()
        self._show_error("")
        if not self._initial_load_done:
            self._loading = True
            self.progress_bar.start("Carregando configuração…", cancellable=False)
            self._update_controls_state()

        def _do_load() -> tuple[dict[str, str], bool]:
            s = self.service.settings()
            has_pwd = self.service.has_password(username=s["IG_USERNAME"])
            return s, has_pwd

        self._start_worker(
            _do_load,
            functools.partial(self._on_load_done, req_id),
            functools.partial(self._on_load_failed, req_id),
        )

    def _revert(self) -> None:
        if self._saving or self._loading:
            return
        if self.has_unsaved_changes() and not confirm_revert_config(
            self, has_password_input=bool(self.ed_pwd.text())
        ):
            return
        self._clear_password_input()
        self._clear_all_field_errors()
        self._show_error("")
        self._show_pwd_error("")
        self._show_feedback("")
        self._apply_loaded_settings(self._cached_settings)
        self.load()

    def _on_load_done(self, req_id: int, result: object) -> None:
        was_initial = not self._initial_load_done
        if was_initial:
            self._initial_load_done = True
            self._loading = False
            self.progress_bar.stop()
        if req_id != self._request_seq and not was_initial:
            return
        if not isinstance(result, tuple) or len(result) != 2:
            if was_initial:
                self._update_controls_state()
            return
        self.error_banner.hide_banner()
        s, has_pwd = result
        self._cached_settings = dict(s)
        self._cached_has_password = bool(has_pwd)
        loaded_user = self._cached_settings.get("IG_USERNAME", "")
        if loaded_user:
            if self._cached_has_password:
                self._session_saved_password_users.add(loaded_user)
            else:
                self._session_saved_password_users.discard(loaded_user)
        self._clear_password_input()
        self._apply_loaded_settings(self._cached_settings)

    def _on_load_failed(self, req_id: int, detail: str) -> None:
        was_initial = not self._initial_load_done
        if was_initial:
            self._loading = False
            self.progress_bar.stop()
        if req_id != self._request_seq and not was_initial:
            return
        self.error_banner.show_error(
            f"Não foi possível carregar configuração: {detail}",
            action_text="Tentar novamente",
            on_action=self.load,
            technical_details=sanitize_text(detail) or None,
        )
        self.btn_retry_load.setAccessibleName("Tentar carregar configuração novamente")
        self._update_controls_state()

    def _values(self) -> dict[str, str]:
        return {
            "IG_USERNAME": self.ed_user.text(),
            "DRIVE_ENABLED": "true" if self.chk_drive.isChecked() else "false",
            "DRIVE_REMOTE": self.ed_remote.text(),
            "POST_TIME": self.ed_time.text(),
            "TIMEZONE": str(self.cmb_tz.currentData() or "America/Sao_Paulo"),
        }

    def _is_dirty(self) -> bool:
        return self._values() != self._initial_values or bool(self.ed_pwd.text())

    def has_unsaved_changes(self) -> bool:
        return self._is_dirty()

    def _on_busy_changed(self, _busy: bool) -> None:
        self._update_controls_state()

    def _update_controls_state(self) -> None:
        locked = (
            self.controller.is_busy or self._loading or (not self._initial_load_done)
        )
        dirty = self._is_dirty()
        self.ed_user.setEnabled(not locked)
        self.chk_drive.setEnabled(not locked)
        self.ed_remote.setEnabled((not locked) and self.chk_drive.isChecked())
        self.ed_time.setEnabled(not locked)
        self.cmb_tz.setEnabled(not locked)
        self.ed_pwd.setEnabled(not locked)
        self.btn_toggle_pwd.setEnabled(not locked)
        self.btn_save.setEnabled((not locked) and dirty)
        self.btn_revert.setEnabled((not locked) and dirty)
        self.error_banner.set_actions_enabled(
            not (self.controller.is_busy or self._loading or self._saving)
        )
        self.lbl_dirty_status.setText("Você tem alterações não salvas" if dirty else "")
        self._refresh_password_label()
        if dirty != self._last_dirty:
            self._last_dirty = dirty
            self.dirty_changed.emit(dirty)

    def _show_error(self, message: str) -> None:
        if message:
            self.error_banner.show_error(message)
        else:
            self.error_banner.hide_banner()

    def _show_pwd_error(self, message: str) -> None:
        self.lbl_pwd_error.setText(message)
        self.lbl_pwd_error.setVisible(bool(message))
        if message:
            self.scroll_area.ensureWidgetVisible(self.lbl_pwd_error)

    def _show_feedback(self, message: str) -> None:
        self.lbl_feedback.setText(message)
        self.lbl_feedback.setVisible(bool(message))

    def _refresh_password_label(self) -> None:
        locked = (
            self.controller.is_busy or self._loading or (not self._initial_load_done)
        )
        saved_user = self._cached_settings.get("IG_USERNAME", "")
        typed_user = self.ed_user.text().strip().lstrip("@")
        effective_user = typed_user or saved_user
        self.ed_pwd.setEnabled(not locked)
        if not effective_user:
            self.lbl_pwd.setText("Informe o usuário e a senha para salvar tudo junto.")
            return
        if saved_user and effective_user == saved_user and self._cached_has_password:
            self.lbl_pwd.setText("Guardada no cofre do Windows.")
        elif effective_user in self._session_saved_password_users:
            self.lbl_pwd.setText(
                f"Guardada no cofre do Windows para @{effective_user}. "
                "Clique em Salvar configuração para usar este usuário."
            )
        else:
            self.lbl_pwd.setText("Ainda não guardada no cofre do Windows.")

    def _set_saving(self, busy: bool, message: str = "") -> None:
        self._saving = busy
        if busy:
            self.controller.begin_operation(
                "config_save", message or "Salvando configuração…"
            )
            self.progress_bar.start(
                message or "Salvando configuração…", cancellable=False
            )
        else:
            self.controller.end_operation("config_save")
            self.progress_bar.stop()
        self._update_controls_state()

    def save(self) -> None:
        """Valida e salva as configurações atuais (e senha, se informada)."""
        self._save()

    def _save(self) -> None:
        if (
            self._saving
            or self._loading
            or (not self._initial_load_done)
            or self.controller.is_busy
        ):
            return
        from ..settings_store import normalize, validate

        self._clear_all_field_errors()
        self._pending_schedule_retry_time = None
        self._show_feedback("")
        self._show_error("")
        self._show_pwd_error("")
        values = self._values()
        errors = validate(values)
        if errors:
            self._show_field_errors(errors)
            return
        norm = normalize(values)
        pwd_to_store = self.ed_pwd.text()
        req_id = self._next_request_id()
        task_fn = self.task_time_fn
        expected_new_time = norm["POST_TIME"]
        expected_old_time = self._cached_settings.get("POST_TIME", "")
        if (
            task_fn is not None
            and expected_old_time
            and expected_new_time != expected_old_time
        ):
            status_msg = (
                f"Atualizando horário da tarefa agendada para {expected_new_time}…"
            )
        else:
            status_msg = "Salvando configuração…"
        self._set_saving(True, status_msg)

        self._start_worker(
            functools.partial(
                run_config_save, self.service, values, pwd_to_store, task_fn
            ),
            functools.partial(self._on_save_done, req_id),
            functools.partial(self._on_save_failed, req_id),
        )

    def _on_save_done(self, req_id: int, result: object) -> None:
        if not isinstance(result, dict):
            self._set_saving(False)
            return
        saved = dict(result["saved"])  # type: ignore[arg-type]
        old_time = str(result.get("old_time") or "")
        pwd_saved = bool(result.get("pwd_saved"))
        pwd_error = str(result.get("pwd_error") or "")
        has_pwd = bool(result.get("has_password"))
        task_time_ran = bool(result.get("task_time_ran"))
        task_time_result = result.get("task_time_result")
        task_time_error = str(result.get("task_time_error") or "")

        self._cached_settings = saved
        self._cached_has_password = has_pwd
        saved_user = saved.get("IG_USERNAME", "")
        if saved_user:
            if has_pwd:
                self._session_saved_password_users.add(saved_user)
            else:
                self._session_saved_password_users.discard(saved_user)
        if pwd_saved:
            self._clear_password_input()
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
            "Configuração e senha salvas. O painel e a próxima publicação automática já usam os novos valores."
            if pwd_saved
            else "Configuração salva. O painel e a próxima publicação automática já usam os novos valores."
        )
        new_time = saved.get("POST_TIME", old_time)
        if task_time_ran:
            if task_time_error:
                self._on_task_time_failed(
                    task_time_error, new_time, msg, pwd_error=pwd_error
                )
            else:
                self._on_task_time_done(
                    task_time_result, new_time, msg, pwd_error=pwd_error
                )
            return
        if new_time != old_time and self.task_time_fn is None:
            msg += f" Lembre de ajustar o horário da tarefa agendada para {new_time}."
        self._set_saving(False)
        self.controller.notify_feedback(msg)
        if not self._has_shared_controller:
            self._show_feedback(msg)
        self.saved.emit()

    def _on_save_failed(self, _req_id: int, detail: str) -> None:
        self._set_saving(False)
        self._show_error(f"Não foi possível salvar: {detail}")

    def _set_saving_schedule(self, busy: bool, message: str = "") -> None:
        self._set_saving(busy, message or "Atualizando agendamento…")

    def _on_task_time_done(
        self, result: object, new_time: str, base_msg: str, *, pwd_error: str = ""
    ) -> None:
        self._set_saving_schedule(False)
        ok, detail = (
            (bool(result[0]), str(result[1]))
            if isinstance(result, tuple) and len(result) == 2
            else (False, str(result))
        )
        if ok and pwd_error:
            self._pending_schedule_retry_time = None
            self._show_error("")
            self._show_feedback("")
            self.controller.notify_feedback(
                f"Configuração salva e agendamento atualizado ({detail}), mas a senha não foi guardada.",
                tone="attention",
            )
            self.saved.emit()
            return
        if ok:
            self._pending_schedule_retry_time = None
            self._show_error("")
            msg = f"{base_msg} {detail}"
            self.controller.notify_feedback(msg)
            if not self._has_shared_controller:
                self._show_feedback(msg)
            self.saved.emit()
            return
        self._on_task_time_failed(detail, new_time, base_msg, pwd_error=pwd_error)

    def _on_task_time_failed(
        self, detail: str, new_time: str, base_msg: str, *, pwd_error: str = ""
    ) -> None:
        self._set_saving_schedule(False)
        self._show_feedback("")
        self._pending_schedule_retry_time = new_time
        has_retry = self.task_time_fn is not None
        self.error_banner.show_error(
            format_schedule_error_message(
                base_msg, detail, new_time, pwd_error=pwd_error
            ),
            action_text="Tentar atualizar horário" if has_retry else None,
            on_action=self._retry_task_time if has_retry else None,
            technical_details=sanitize_text(detail) or None,
        )
        self.saved.emit()

    def _retry_task_time(self) -> None:
        if (
            self._saving
            or self._loading
            or self.controller.is_busy
            or self.task_time_fn is None
        ):
            return
        target = self._pending_schedule_retry_time or self._cached_settings.get(
            "POST_TIME", ""
        )
        if not target:
            return
        self._show_feedback("")
        self._show_error("")
        self._set_saving_schedule(
            True, f"Atualizando horário da tarefa agendada para {target}…"
        )
        base_msg = "Configuração salva. O painel e a próxima publicação automática já usam os novos valores."
        self._start_worker(
            functools.partial(self.task_time_fn, target),
            functools.partial(
                self._on_task_time_done, new_time=target, base_msg=base_msg
            ),
            functools.partial(
                self._on_task_time_failed, new_time=target, base_msg=base_msg
            ),
        )

    def set_update_controls(self, **kwargs: object) -> None:
        apply_update_controls(self, **kwargs)  # type: ignore[arg-type]

    def wait(self) -> None:
        self._worker_pool.wait_all()
