"""Diálogos operacionais de confirmação, pausa, resolução e verificação 2FA."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import date, datetime, timedelta

from PySide6.QtCore import QDate, QLocale, QObject, Qt, QThread, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDateEdit,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from stories_app import settings_store
from stories_app.engine import compute_next_scheduled_run
from stories_app.framing import FramedCopyResult
from stories_app.ui.theme import PALETTE
from stories_app.ui.widgets import (
    TechnicalDetailsDisclosure,
    configure_dialog_buttons,
    make_badge,
)


class ConfirmPublishDialog(QDialog):
    """Confirmação explícita vinculada ao vídeo, conta, rodada e eventual cópia V2."""

    def __init__(
        self,
        candidate: dict,
        thumb_pixmap: QPixmap | None,
        *,
        framed_copy: FramedCopyResult | None = None,
        pause_state: dict | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Confirmar publicação de Story")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        title = QLabel("Confirmar envio manual")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        card = QFrame()
        card.setObjectName("CardAlt")
        card_lay = QHBoxLayout(card)
        if thumb_pixmap and not thumb_pixmap.isNull():
            img = QLabel()
            img.setPixmap(
                thumb_pixmap.scaled(
                    90,
                    160,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            card_lay.addWidget(img)
        info = QVBoxLayout()
        meta_texts = [
            f"Vídeo: {candidate['filename']}",
            f"Conta de destino: @{candidate['account']}",
            f"Posição: {candidate['position']} de {candidate.get('total_in_cycle', '?')} · Rodada {candidate['cycle_id']}",
        ]
        tech_lines = [
            f"SHA-256 original: {candidate['sha256'][:12]}…",
        ]
        if framed_copy is not None:
            mode_pt = "Encaixar" if framed_copy.mode == "fit" else "Preencher"
            meta_texts.append(f"Enquadramento 9:16: {mode_pt}")
            tech_lines.append(
                f"Cópia local 9:16 ({mode_pt}): {framed_copy.copy_sha256[:12]}…"
            )
        for text in meta_texts:
            lbl = QLabel(text)
            lbl.setWordWrap(True)
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            info.addWidget(lbl)
        card_lay.addLayout(info, 1)
        layout.addWidget(card)

        self.tech_details = TechnicalDetailsDisclosure(
            tech_lines,
            accessible_name="Detalhes técnicos da verificação do vídeo",
        )
        layout.addWidget(self.tech_details)

        self.pause_checkbox: QCheckBox | None = None
        if pause_state and pause_state.get("active"):
            warn = QLabel(
                f"O agendamento está pausado até {pause_state.get('pause_until_display')}. "
                "Publicar agora envia somente este vídeo e mantém a pausa ativa."
            )
            warn.setWordWrap(True)
            warn.setStyleSheet(f"color: {PALETTE['attention']};")
            layout.addWidget(warn)
            self.pause_checkbox = QCheckBox(
                "Confirmo que o agendamento continuará pausado após este envio."
            )
            layout.addWidget(self.pause_checkbox)

        hint = QLabel("Cancelar não registra tentativa e não consome o vídeo.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_confirm = QPushButton("Confirmar e publicar")
        self.btn_confirm.setObjectName("PrimaryButton")
        if self.pause_checkbox is not None:
            self.btn_confirm.setEnabled(False)
            self.pause_checkbox.toggled.connect(self.btn_confirm.setEnabled)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_confirm)
        layout.addLayout(btns)

        self.btn_cancel.clicked.connect(self.reject)
        self.btn_confirm.clicked.connect(self.accept)
        configure_dialog_buttons(
            self, default_button=self.btn_confirm, initial_focus=self.pause_checkbox
        )


class PauseDialog(QDialog):
    """Diálogo V2 para pausar o agendamento até uma data de retorno."""

    def __init__(
        self,
        now_local: datetime,
        post_time: str,
        parent: QWidget | None = None,
        timezone_name: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Pausar agendamento")
        self.setMinimumWidth(400)
        self._now_local = now_local
        self._post_time = post_time
        self._timezone_name = (timezone_name or "").strip() or settings_store.DEFAULTS[
            "TIMEZONE"
        ]
        self._timezone_label = settings_store.timezone_label(self._timezone_name)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        title = QLabel("Pausar publicações agendadas")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        self.prompt_lbl = QLabel(
            f"Voltar a publicar a partir de (início do dia em {self._timezone_label}):"
        )
        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("dd/MM/yyyy")
        self.date_edit.setLocale(
            QLocale(QLocale.Language.Portuguese, QLocale.Country.Brazil)
        )
        self.date_edit.setAccessibleName(
            "Voltar a publicar a partir da data, formato dd/MM/aaaa"
        )
        self.prompt_lbl.setBuddy(self.date_edit)
        tomorrow = now_local.date() + timedelta(days=1)
        q_tomorrow = QDate(tomorrow.year, tomorrow.month, tomorrow.day)
        self.date_edit.setMinimumDate(q_tomorrow)
        self.date_edit.setDate(q_tomorrow)

        self.preview_lbl = QLabel("")
        self.preview_lbl.setObjectName("Muted")
        keep_lbl = QLabel(
            "A fila mantém a mesma ordem; dias pulados não serão repostos em lote."
        )
        keep_lbl.setStyleSheet(f"color: {PALETTE['success']};")
        for lbl in (self.prompt_lbl, self.preview_lbl, keep_lbl):
            lbl.setWordWrap(True)
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        for widget in (self.prompt_lbl, self.date_edit, self.preview_lbl, keep_lbl):
            layout.addWidget(widget)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_ok = QPushButton("Confirmar pausa")
        self.btn_ok.setObjectName("PrimaryButton")
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_ok)
        layout.addLayout(btns)

        self.date_edit.dateChanged.connect(self._update_preview)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok.clicked.connect(self.accept)
        configure_dialog_buttons(
            self, default_button=self.btn_ok, initial_focus=self.date_edit
        )
        self._update_preview()

    def selected_iso_day(self) -> str:
        qd = self.date_edit.date()
        return date(qd.year(), qd.month(), qd.day()).isoformat()

    def _update_preview(self) -> None:
        next_dt = compute_next_scheduled_run(
            self._now_local,
            self._post_time,
            pause_until_day=self.selected_iso_day(),
            timezone_name=self._timezone_name,
        )
        self.preview_lbl.setText(
            f"Próximo disparo previsto: {next_dt.strftime('%d/%m/%Y às %H:%M')} ({self._timezone_label})"
        )


class ResolveAttemptDialog(QDialog):
    """Diálogo dedicado de recuperação após resultado incerto (nunca resolve ao fechar)."""

    def __init__(self, attempt: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Conferir tentativa incerta")
        self.setMinimumWidth(460)
        self.chosen_resolution: str | None = None

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        badge = make_badge(
            "NÃO FOI POSSÍVEL CONFIRMAR", PALETTE["attention"], PALETTE["attention_bg"]
        )
        layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignLeft)

        self.info_lbl = QLabel(
            f"{attempt['filename']}\n"
            f"Data: {attempt.get('local_day', '')} {attempt.get('started_hhmm') or ''} · Origem: {attempt.get('origin_label', 'Legado')}"
        )
        self.info_lbl.setWordWrap(True)
        self.info_lbl.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        layout.addWidget(self.info_lbl)

        guide = QLabel(
            "Confira na conta correta no aplicativo oficial do Instagram se este Story apareceu.\n"
            "Não tente publicar novamente enquanto houver dúvida. Fechar esta janela mantém o bloqueio."
        )
        guide.setObjectName("Muted")
        guide.setWordWrap(True)
        guide.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(guide)

        btns = QVBoxLayout()
        btns.setSpacing(8)
        self.btn_yes = QPushButton("Confirmar que apareceu")
        self.btn_yes.setObjectName("PrimaryButton")
        self.btn_no = QPushButton("Confirmar que NÃO apareceu")
        divider = QFrame()
        divider.setObjectName("Hairline")
        self.btn_close = QPushButton("Fechar sem resolver")
        for b in (self.btn_yes, self.btn_no, divider, self.btn_close):
            btns.addWidget(b)
        layout.addLayout(btns)

        self.btn_yes.clicked.connect(lambda: self._finish("posted"))
        self.btn_no.clicked.connect(lambda: self._finish("not-posted"))
        self.btn_close.clicked.connect(self.reject)
        configure_dialog_buttons(
            self, default_button=self.btn_close, initial_focus=self.btn_close
        )

    def _finish(self, res: str) -> None:
        self.chosen_resolution = res
        self.accept()


class TwoFactorDialog(QDialog):
    """Diálogo no aplicativo para informar o código de verificação em duas etapas (2FA)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Verificação em duas etapas (2FA)")
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        title = QLabel("Código de verificação do Instagram")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        desc = QLabel(
            "Digite o código de 6 dígitos gerado pelo seu aplicativo autenticador "
            "ou enviado por SMS para concluir o login."
        )
        desc.setObjectName("Muted")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        self.ed_code = QLineEdit()
        self.ed_code.setPlaceholderText("000000")
        self.ed_code.setAccessibleName("Código 2FA do Instagram")
        self.ed_code.setMinimumHeight(38)
        layout.addWidget(self.ed_code)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_confirm = QPushButton("Confirmar código")
        self.btn_confirm.setObjectName("PrimaryButton")
        self.btn_confirm.setEnabled(False)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_confirm)
        layout.addLayout(btns)

        self.ed_code.textChanged.connect(
            lambda txt: self.btn_confirm.setEnabled(bool(txt.strip()))
        )
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_confirm.clicked.connect(self._try_accept)
        configure_dialog_buttons(
            self, default_button=self.btn_confirm, initial_focus=self.ed_code
        )

    def _try_accept(self) -> None:
        if self.ed_code.text().strip():
            self.accept()

    def code(self) -> str:
        return self.ed_code.text().strip()


class TwoFactorBridge(QObject):
    """Ponte segura entre threads de trabalho (QThread) e a thread principal do Qt para pedir código 2FA."""

    _prompt_requested = Signal(object, object)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        dialog_factory: Callable[[QWidget | None], TwoFactorDialog] | None = None,
    ) -> None:
        super().__init__(parent)
        self._parent_widget = parent
        self._dialog_factory = dialog_factory or (lambda p: TwoFactorDialog(parent=p))
        self._pending_events: list[threading.Event] = []
        self._lock = threading.Lock()
        self._prompt_requested.connect(
            self._open_on_main_thread, Qt.ConnectionType.QueuedConnection
        )

    def request_code(self) -> str | None:
        app = QApplication.instance()
        if app is not None and QThread.currentThread() == app.thread():
            return self._exec_dialog()
        event = threading.Event()
        result_box: list[str | None] = [None]
        with self._lock:
            self._pending_events.append(event)
        try:
            self._prompt_requested.emit(event, result_box)
            event.wait()
            return result_box[0]
        finally:
            with self._lock:
                if event in self._pending_events:
                    self._pending_events.remove(event)

    def _open_on_main_thread(
        self, event: threading.Event, result_box: list[str | None]
    ) -> None:
        try:
            result_box[0] = self._exec_dialog()
        finally:
            event.set()

    def _exec_dialog(self) -> str | None:
        dlg = self._dialog_factory(self._parent_widget)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            return dlg.code()
        return None

    def cancel_pending(self) -> None:
        with self._lock:
            for ev in list(self._pending_events):
                ev.set()
