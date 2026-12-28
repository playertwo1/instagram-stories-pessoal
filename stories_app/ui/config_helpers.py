"""Helpers de layout, validação visual, persistência e confirmação da aba Configuração."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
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
    QVBoxLayout,
    QWidget,
)

from .. import health, updater
from .shell_widgets import ActionErrorBanner
from .theme import PALETTE
from .widgets import AsyncProgressBar

if TYPE_CHECKING:
    from .config_tab import ConfigTab


def make_field_error_label() -> QLabel:
    lbl = QLabel("")
    lbl.setWordWrap(True)
    lbl.setStyleSheet(f"color: {PALETTE['danger']}; font-weight: 600; font-size: 12px;")
    lbl.setVisible(False)
    return lbl


def set_field_invalid(widget: QWidget, invalid: bool) -> None:
    widget.setProperty("invalid", "true" if invalid else "false")
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def _transparent_box() -> QWidget:
    box = QWidget()
    box.setObjectName("TransparentBox")
    box.setStyleSheet("QWidget#TransparentBox { background: transparent; }")
    return box


def wrap_field_with_error(field: QWidget, err_label: QLabel) -> QWidget:
    box = _transparent_box()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    lay.addWidget(field)
    lay.addWidget(err_label)
    return box


def build_password_row(ed_pwd: QLineEdit, btn_toggle: QPushButton) -> QWidget:
    box = _transparent_box()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(8)
    lay.addWidget(ed_pwd, 1)
    lay.addWidget(btn_toggle)
    return box


def build_time_row(ed_time: QLineEdit) -> tuple[QWidget, QLabel]:
    box = _transparent_box()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(10)
    hint = QLabel("Formato 24h (HH:MM)")
    hint.setObjectName("Muted")
    lay.addWidget(ed_time)
    lay.addWidget(hint)
    lay.addStretch(1)
    return box, hint


def build_video_folder_row(
    video_dir: str, btn_open: QPushButton
) -> tuple[QWidget, QLabel]:
    box = _transparent_box()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(10)
    lbl = QLabel(video_dir)
    lbl.setObjectName("Muted")
    lbl.setWordWrap(True)
    lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    lay.addWidget(lbl, 1)
    lay.addWidget(btn_open)
    return box, lbl


def build_account_card(tab: ConfigTab) -> QFrame:
    card = QFrame()
    card.setObjectName("Card")
    form = QFormLayout(card)
    form.setContentsMargins(18, 16, 18, 16)
    form.setSpacing(12)
    form.setVerticalSpacing(12)

    tab.ed_user = QLineEdit()
    tab.ed_user.setAccessibleName("Usuário do Instagram, sem arroba")
    tab.ed_user.setPlaceholderText("seu_usuario (sem @)")
    tab.lbl_user_error = make_field_error_label()
    tab.lbl_pwd = QLabel("")
    tab.lbl_pwd.setWordWrap(True)
    tab.ed_pwd = QLineEdit()
    tab.ed_pwd.setEchoMode(QLineEdit.EchoMode.Password)
    tab.ed_pwd.setAccessibleName("Senha do Instagram")
    tab.ed_pwd.setPlaceholderText(
        "Digite para guardar ou trocar junto com a configuração"
    )
    tab.btn_toggle_pwd = QPushButton("Mostrar")
    tab.btn_toggle_pwd.setAccessibleName("Mostrar ou ocultar senha do Instagram")
    tab.btn_toggle_pwd.clicked.connect(tab._toggle_password_visibility)
    tab.lbl_pwd_error = make_field_error_label()
    note = QLabel(
        "A senha vai direto para o Gerenciador de Credenciais do Windows. "
        "Ela não é salva nos arquivos de configuração nem aparece depois."
    )
    note.setObjectName("Muted")
    note.setWordWrap(True)

    form.addRow(
        "Usuário do Instagram",
        wrap_field_with_error(tab.ed_user, tab.lbl_user_error),
    )
    form.addRow("Senha", build_password_row(tab.ed_pwd, tab.btn_toggle_pwd))
    form.addRow("", tab.lbl_pwd)
    form.addRow("", tab.lbl_pwd_error)
    form.addRow("", note)
    return card


def build_schedule_card(tab: ConfigTab) -> QFrame:
    card = QFrame()
    card.setObjectName("Card")
    form = QFormLayout(card)
    form.setContentsMargins(18, 16, 18, 16)
    form.setSpacing(12)
    form.setVerticalSpacing(14)

    tab.chk_drive = QCheckBox("Sincronizar vídeos do Google Drive (somente leitura)")
    tab.ed_remote = QLineEdit()
    tab.ed_remote.setAccessibleName("Pasta sincronizada no Google Drive")
    tab.ed_remote.setPlaceholderText("Ex.: MeuDrive:InstagramStories/Entrada")
    tab.lbl_remote_error = make_field_error_label()
    tab.ed_time = QLineEdit()
    tab.ed_time.setAccessibleName("Horário de publicação, HH:MM")
    tab.ed_time.setPlaceholderText("09:00")
    tab.ed_time.setMaximumWidth(110)
    time_row, tab.lbl_time_hint = build_time_row(tab.ed_time)
    tab.lbl_time_error = make_field_error_label()
    tab.cmb_tz = QComboBox()
    tab.cmb_tz.setAccessibleName("Fuso horário")
    tab.lbl_tz_error = make_field_error_label()
    tab._populate_timezones()
    tab.btn_open_folder = QPushButton("Abrir pasta")
    tab.btn_open_folder.setAccessibleName("Abrir pasta local de vídeos")
    tab.btn_open_folder.clicked.connect(tab.open_video_folder_requested.emit)
    folder_row, tab.lbl_video_dir = build_video_folder_row(
        str(tab.service.video_dir), tab.btn_open_folder
    )

    form.addRow("", tab.chk_drive)
    form.addRow(
        "Pasta no Drive",
        wrap_field_with_error(tab.ed_remote, tab.lbl_remote_error),
    )
    form.addRow(
        "Horário diário",
        wrap_field_with_error(time_row, tab.lbl_time_error),
    )
    form.addRow(
        "Fuso horário",
        wrap_field_with_error(tab.cmb_tz, tab.lbl_tz_error),
    )
    form.addRow("Pasta local de vídeos", folder_row)
    return card


def build_updates_card(tab: ConfigTab) -> QFrame:
    card = QFrame()
    card.setObjectName("Card")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(18, 16, 18, 16)
    lay.setSpacing(10)

    top = QHBoxLayout()
    top.setContentsMargins(0, 0, 0, 0)
    top.setSpacing(10)
    tab.lbl_app_version = QLabel(f"Versão instalada: {updater.current_version()}")
    tab.lbl_app_version.setStyleSheet("font-weight: 600;")
    tab.btn_release_notes = QPushButton("Ver novidades")
    tab.btn_release_notes.setAccessibleName("Abrir notas da versão no navegador")
    tab.btn_check_updates = QPushButton("Procurar atualizações")
    tab.btn_check_updates.setAccessibleName("Procurar atualizações do aplicativo")
    top.addWidget(tab.lbl_app_version, 1)
    top.addWidget(tab.btn_release_notes)
    top.addWidget(tab.btn_check_updates)
    lay.addLayout(top)

    tab.lbl_update_status = QLabel("")
    tab.lbl_update_status.setObjectName("Muted")
    tab.lbl_update_status.setWordWrap(True)
    tab.lbl_update_status.setVisible(False)
    lay.addWidget(tab.lbl_update_status)

    tab.chk_auto_updates = QCheckBox("Procurar atualizações automaticamente")
    tab.chk_auto_updates.setAccessibleName("Procurar atualizações automaticamente")
    tab.chk_auto_updates.setChecked(True)
    lay.addWidget(tab.chk_auto_updates)

    tab.btn_check_updates.clicked.connect(tab.check_updates_requested.emit)
    tab.btn_release_notes.clicked.connect(tab.release_notes_requested.emit)
    tab.chk_auto_updates.toggled.connect(tab.auto_updates_toggled.emit)
    return card


def apply_update_controls(
    tab: ConfigTab,
    *,
    version: str | None = None,
    auto_check: bool | None = None,
    checking: bool | None = None,
    available_version: str | None = None,
    status_text: str | None = None,
    show_actions: bool | None = None,
) -> None:
    """Atualiza o cartão de atualizações na aba Configuração sem marcar o formulário como sujo."""
    if version is not None:
        tab.lbl_app_version.setText(f"Versão instalada: {version}")
    if auto_check is not None:
        tab.chk_auto_updates.blockSignals(True)
        tab.chk_auto_updates.setChecked(auto_check)
        tab.chk_auto_updates.blockSignals(False)
    if checking is not None:
        tab.btn_check_updates.setEnabled(not checking)
        tab.btn_check_updates.setText(
            "Procurando…"
            if checking
            else (
                f"Atualizar para {available_version}…"
                if available_version
                else "Procurar atualizações"
            )
        )
    elif available_version is not None:
        tab.btn_check_updates.setText(
            f"Atualizar para {available_version}…"
            if available_version
            else "Procurar atualizações"
        )
    if status_text is not None:
        tab.lbl_update_status.setText(status_text)
        tab.lbl_update_status.setVisible(bool(status_text))
    if show_actions is not None:
        for widget in (
            tab.btn_check_updates,
            tab.btn_release_notes,
            tab.chk_auto_updates,
        ):
            widget.setVisible(show_actions)


def build_status_and_action_bars(tab: ConfigTab) -> tuple[QWidget, QFrame]:
    status_box = QWidget()
    status_lay = QVBoxLayout(status_box)
    status_lay.setContentsMargins(0, 0, 0, 0)
    status_lay.setSpacing(6)

    tab.progress_bar = AsyncProgressBar()
    tab.save_progress_box = tab.progress_bar
    tab.lbl_save_status = tab.progress_bar.lbl_status
    tab.save_progress = tab.progress_bar.progress
    status_lay.addWidget(tab.progress_bar)

    tab.lbl_feedback = QLabel("")
    tab.lbl_feedback.setWordWrap(True)
    tab.lbl_feedback.setStyleSheet(f"color: {PALETTE['success']}; font-weight: 600;")
    tab.lbl_feedback.setVisible(False)
    status_lay.addWidget(tab.lbl_feedback)

    tab.error_banner = ActionErrorBanner()
    tab.lbl_error = tab.error_banner.lbl_message
    tab.btn_retry_load = tab.error_banner.btn_action
    status_lay.addWidget(tab.error_banner)

    action_bar = QFrame()
    action_bar.setObjectName("Card")
    bar_lay = QHBoxLayout(action_bar)
    bar_lay.setContentsMargins(16, 10, 16, 10)
    bar_lay.setSpacing(10)
    tab.lbl_dirty_status = QLabel("")
    tab.lbl_dirty_status.setObjectName("Muted")
    tab.lbl_dirty_status.setWordWrap(True)
    tab.btn_revert = QPushButton("Descartar alterações")
    tab.btn_save = QPushButton("Salvar configuração")
    tab.btn_save.setObjectName("PrimaryButton")
    bar_lay.addWidget(tab.btn_revert)
    bar_lay.addWidget(tab.lbl_dirty_status, 1)
    bar_lay.addWidget(tab.btn_save)
    return status_box, action_bar


def run_config_save(
    service: health.HealthService,
    values: dict[str, str],
    pwd_to_store: str,
    task_fn: Callable[[str], tuple[bool, str]] | None,
) -> dict[str, object]:
    """Executa salvamento de configuração, senha e atualização opcional do agendamento."""
    old_time = service.settings()["POST_TIME"]
    saved = service.save(values)
    pwd_saved = False
    pwd_error = ""
    if pwd_to_store:
        try:
            service.save_password(pwd_to_store, username=saved["IG_USERNAME"])
            pwd_saved = True
        except Exception as exc:  # noqa: BLE001  # UI boundary: show inline error on keyring save failure
            pwd_error = (
                f"Configuração salva, mas não foi possível guardar a senha: {exc}"
            )
    has_pwd = True if pwd_saved else service.has_password(username=saved["IG_USERNAME"])
    new_time = saved.get("POST_TIME", old_time)
    task_time_ran = False
    task_time_result: object = None
    task_time_error = ""
    if new_time != old_time and task_fn is not None:
        task_time_ran = True
        try:
            task_time_result = task_fn(new_time)
        except Exception as exc:  # noqa: BLE001  # UI boundary: report schedule update error
            task_time_error = str(exc)
    return {
        "old_time": old_time,
        "saved": saved,
        "pwd_saved": pwd_saved,
        "pwd_error": pwd_error,
        "has_password": has_pwd,
        "task_time_ran": task_time_ran,
        "task_time_result": task_time_result,
        "task_time_error": task_time_error,
    }


def confirm_revert_config(
    parent: QWidget | None, *, has_password_input: bool = False
) -> bool:
    """Confirma antes de descartar alterações não salvas na aba Configuração."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("Descartar alterações")
    box.setText("Descartar as alterações não salvas na configuração?")
    if has_password_input:
        box.setInformativeText(
            "Os campos voltarão para os valores salvos e a senha digitada será limpa."
        )
    else:
        box.setInformativeText("Os campos voltarão para os valores salvos atualmente.")
    keep_btn = box.addButton("Continuar editando", QMessageBox.ButtonRole.RejectRole)
    discard_btn = box.addButton(
        "Descartar alterações", QMessageBox.ButtonRole.DestructiveRole
    )
    box.setDefaultButton(keep_btn)
    box.setEscapeButton(keep_btn)
    box.exec()
    return box.clickedButton() is discard_btn


def format_schedule_error_message(
    base_msg: str, detail: str, new_time: str, *, pwd_error: str = ""
) -> str:
    prefix = (
        "Configuração salva, mas a senha não foi guardada." if pwd_error else base_msg
    )
    return (
        f"{prefix} Não consegui mudar o horário da tarefa agendada ({detail}). "
        f"Use Tentar atualizar horário ou Ativar agendamento para atualizar para {new_time}."
    )
