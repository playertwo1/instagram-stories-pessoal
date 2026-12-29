"""Funções puras de apresentação, regras de elegibilidade e construtores da aba Próximo."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from stories_app.ui.theme import PALETTE
from stories_app.ui.widgets import (
    AsyncProgressBar,
    EmptyStateCard,
    make_badge,
    update_badge,
)

if TYPE_CHECKING:
    from stories_app.framing import FramedCopyResult
    from stories_app.ui.next_tab import NextTab


class NextEmptyStateCard(EmptyStateCard):
    """Cartão centralizado de estado vazio para a página dedicada da aba Próximo."""

    def __init__(
        self,
        title: str,
        description: str,
        actions: list[tuple[str, Callable[[], None], bool]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(title, description, actions=actions, parent=parent)
        self.setObjectName("Card")
        lay = self.layout()
        assert isinstance(lay, QVBoxLayout)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.setSpacing(10)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        center = Qt.AlignmentFlag.AlignHCenter
        self.lbl_badge = make_badge(
            "FILA", PALETTE["text_secondary"], PALETTE["surface_alt"]
        )
        lay.insertWidget(0, self.lbl_badge, 0, center)
        self.lbl_title.setAlignment(center)
        self.lbl_title.setStyleSheet(
            f"font-size: 15pt; font-weight: 700; color: {PALETTE['text']};"
        )
        self.lbl_description.setAlignment(center)
        self.lbl_meta = _label("", obj="Subtle", align=center)
        lay.insertWidget(3, self.lbl_meta)
        btn_item = lay.itemAt(lay.count() - 1)
        if btn_item is not None and isinstance(
            btn_row := btn_item.layout(), QHBoxLayout
        ):
            btn_row.insertStretch(0, 1)

    def set_badge(self, text: str, fg: str, bg: str) -> None:
        update_badge(self.lbl_badge, text, fg, bg)

    def set_meta(self, text: str) -> None:
        self.lbl_meta.setText(text)


def _label(
    text: str,
    *,
    obj: str = "",
    style: str = "",
    wrap: bool = True,
    align: Qt.AlignmentFlag | None = None,
) -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(wrap)
    if obj:
        lbl.setObjectName(obj)
    if style:
        lbl.setStyleSheet(style)
    if align is not None:
        lbl.setAlignment(align)
    return lbl


def _button(text: str, accessible: str, *, primary: bool = False) -> QPushButton:
    btn = QPushButton(text)
    btn.setAccessibleName(accessible)
    if primary:
        btn.setObjectName("PrimaryButton")
    return btn


def build_preview_error_box(tab: NextTab) -> QFrame:
    box = QFrame()
    box.setMinimumSize(216, 384)
    box.setMaximumWidth(236)
    box.setStyleSheet(
        f"QFrame {{ background-color: {PALETTE['bg']}; border-radius: 10px; "
        f"border: 2px dashed {PALETTE['attention']}; }}"
    )
    err_lay = QVBoxLayout(box)
    err_lay.setContentsMargins(14, 18, 14, 18)
    err_lay.setSpacing(10)
    err_lay.addStretch(1)
    center = Qt.AlignmentFlag.AlignCenter
    tab.lbl_preview_error_title = _label(
        "Prévia local indisponível",
        style=f"border: none; color: {PALETTE['attention']}; font-weight: 700;",
        align=center,
    )
    tab.lbl_preview_error_detail = _label(
        "", obj="Muted", style="border: none;", align=center
    )
    tab.lbl_preview_error_detail.setSizePolicy(
        QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum
    )
    tab.btn_retry_preview = _button(
        "Tentar novamente", "Tentar gerar novamente a prévia local", primary=True
    )
    tab.btn_preview_diag = _button(
        "Abrir diagnóstico", "Abrir aba Diagnóstico para verificar ferramentas"
    )
    err_lay.addWidget(tab.lbl_preview_error_title)
    err_lay.addWidget(tab.lbl_preview_error_detail)
    err_lay.addWidget(tab.btn_retry_preview)
    err_lay.addWidget(tab.btn_preview_diag)
    err_lay.addStretch(1)
    box.setVisible(False)
    return box


def build_preview_details(tab: NextTab) -> QVBoxLayout:
    right = QVBoxLayout()
    right.setSpacing(10)
    tab.lbl_next_badge = make_badge(
        "PRÓXIMO PREVISTO", PALETTE["scheduled"], PALETTE["scheduled_bg"]
    )
    right.addWidget(tab.lbl_next_badge, 0, Qt.AlignmentFlag.AlignLeft)

    tab.lbl_next_title = _label("Nenhum vídeo selecionado", obj="Title")
    tab.lbl_next_title.setSizePolicy(
        QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
    )
    tab.lbl_next_account = _label("", obj="Muted")
    tab.lbl_next_pos = _label("", obj="Muted")
    tab.lbl_next_sync = _label("", obj="Subtle")
    right.addWidget(tab.lbl_next_title)
    right.addWidget(tab.lbl_next_account)
    right.addWidget(tab.lbl_next_pos)
    right.addWidget(tab.lbl_next_sync)

    tab.media_box = QFrame()
    tab.media_box.setObjectName("CardAlt")
    mbox_lay = QVBoxLayout(tab.media_box)
    tab.lbl_media_status = _label(
        "Verificando mídia local…",
        style=f"font-weight: 700; color: {PALETTE['text_secondary']};",
        wrap=False,
    )
    tab.lbl_media_detail = _label("", obj="Muted")
    mbox_lay.addWidget(tab.lbl_media_status)
    mbox_lay.addWidget(tab.lbl_media_detail)
    right.addWidget(tab.media_box)

    tab.framed_active_row = QWidget()
    framed_lay = QHBoxLayout(tab.framed_active_row)
    framed_lay.setContentsMargins(0, 0, 0, 0)
    framed_lay.setSpacing(10)
    tab.lbl_framed_active = _label(
        "", style=f"color: {PALETTE['primary']}; font-weight: 600;"
    )
    tab.btn_discard_framed = _button(
        "Usar original", "Descartar cópia 9 por 16 e usar vídeo original"
    )
    for item in (tab.lbl_framed_active, tab.btn_discard_framed, tab.framed_active_row):
        item.setVisible(False)
    framed_lay.addWidget(tab.lbl_framed_active, 1)
    framed_lay.addWidget(tab.btn_discard_framed, 0, Qt.AlignmentFlag.AlignVCenter)
    right.addWidget(tab.framed_active_row)

    tab.framing_progress_bar = AsyncProgressBar()
    tab.framing_progress_box = tab.framing_progress_bar
    right.addWidget(tab.framing_progress_bar)

    actions = QHBoxLayout()
    actions.setSpacing(8)
    tab.btn_watch = _button("Ver vídeo", "Abrir vídeo local no player padrão")
    tab.btn_open_folder = _button("Abrir pasta", "Abrir pasta local de vídeos")
    tab.btn_frame = _button("Enquadrar 9:16", "Ajustar enquadramento 9 por 16")
    tab.btn_publish = _button(
        "Publicar agora", "Publicar agora com confirmação", primary=True
    )
    for btn in (tab.btn_watch, tab.btn_frame, tab.btn_publish):
        btn.setEnabled(False)
    for btn in (tab.btn_watch, tab.btn_open_folder, tab.btn_frame, tab.btn_publish):
        actions.addWidget(btn)
    actions.addStretch(1)
    right.addLayout(actions)

    tab.lbl_confirm_hint = _label(
        "Você confirma o vídeo e a conta antes de enviar.", obj="Subtle"
    )
    right.addWidget(tab.lbl_confirm_hint)
    right.addStretch(1)
    return right


def format_sync_status(sync_info: dict | None) -> str:
    """Formata o texto da última atualização/sincronização da fila."""
    info = sync_info or {}
    text = f"Última atualização: {info.get('last_success_local') or 'não registrada'}"
    return f"{text} (em cache — última tentativa falhou)" if info.get("stale") else text


def format_duration_label(duration: float | None) -> str:
    """Formata a duração exibida abaixo da prévia vertical."""
    dur = float(duration or 0.0)
    return f"00:{int(dur):02d}" if dur < 60 else f"{int(dur)}s"


def empty_description_text(videos_in_strip: bool) -> str:
    """Retorna a descrição do cartão de estado vazio evitando ação duplicada."""
    return (
        "Adicione arquivos .mp4 na pasta de vídeos para começar a montar a rodada."
        if videos_in_strip
        else "Adicione arquivos .mp4 na pasta de vídeos ou clique em Atualizar fila para carregar a rodada."
    )


def resolve_empty_state_meta(
    snap: dict, *, videos_in_strip: bool, sync_txt: str
) -> dict[str, str]:
    """Resolve textos e estado visual da página vazia da aba Próximo."""
    state = str(snap.get("tray_state") or "no_videos")
    empty_msg = (snap.get("queue") or {}).get(
        "empty_message"
    ) or "Nenhum vídeo elegível"
    account = str(snap.get("account") or "").strip()
    account_txt = (
        f"Conta de destino: @{account}"
        if account
        else "Conta de destino: não configurada"
    )
    return {
        "empty_state": "no_videos" if state == "ready" else state,
        "empty_msg": str(empty_msg),
        "account_txt": account_txt,
        "description": empty_description_text(videos_in_strip),
        "meta": f"{account_txt} · {sync_txt}",
    }


def resolve_media_status(
    mc: dict,
    *,
    active_framed_copy: FramedCopyResult | None,
    framed_preview_missing: bool,
) -> tuple[str, str, str, bool]:
    """Resolve (título, token de cor, detalhe, media_ready) para o cartão de mídia."""
    if active_framed_copy is not None:
        mode_pt = "Encaixar" if active_framed_copy.mode == "fit" else "Preencher"
        dims = f"{active_framed_copy.width} × {active_framed_copy.height}"
        title = (
            "Cópia local 9:16 pronta (prévia não verificada)"
            if framed_preview_missing
            else "Cópia local 9:16 pronta"
        )
        color = "attention" if framed_preview_missing else "success"
        suffix = (
            "regere a prévia para conferir"
            if framed_preview_missing
            else "pronto para envio"
        )
        return (title, color, f"{mode_pt} · {dims} · {suffix}", True)
    detail = str(mc.get("summary") or "")
    if mc["ok"]:
        return ("Vídeo verificado", "success", detail, True)
    if mc["status"] == "warning":
        return ("Precisa de enquadramento 9:16", "attention", detail, False)
    return ("Bloqueado na validação local", "danger", detail, False)


def resolve_publish_state(
    snap: dict,
    cand: dict,
    *,
    is_demo: bool,
    media_ready: bool,
    busy: bool,
    framing_busy: bool,
) -> tuple[bool, bool, bool, str]:
    """Resolve (can_watch, can_frame, can_publish, confirm_hint) para o próximo candidato."""
    mc = cand["media_check"]
    block = snap.get("blocking_reason")
    uncertain = block is not None and block.get("code") == "uncertain_attempt"
    today_posted = snap.get("today_status") == "posted"
    file_exists = cand.get("file_exists")
    file_ok = (
        bool(file_exists) if file_exists is not None else Path(cand["path"]).is_file()
    )
    session_ok = is_demo or bool(snap.get("session_ready"))
    can_watch = not busy and not framing_busy and file_ok
    can_frame = can_watch and 1 <= mc.get("duration", 0) <= 60
    can_publish = (
        can_watch and media_ready and session_ok and not today_posted and not uncertain
    )
    detail = mc.get("summary") or "verifique o arquivo de mídia."
    if can_publish:
        hint = "Você confirma o vídeo e a conta antes de enviar."
    elif busy:
        hint = "Aguarde a operação atual terminar para publicar."
    elif framing_busy:
        hint = "Aguarde o enquadramento terminar para publicar."
    elif uncertain:
        hint = "Publicação bloqueada: confirme primeiro a tentativa incerta no aviso acima."
    elif today_posted:
        hint = (
            "Já existe um Story publicado hoje; o próximo envio será liberado amanhã."
        )
    elif not file_ok:
        hint = (
            "Publicação indisponível: o arquivo de vídeo não foi encontrado no cache."
        )
    elif not media_ready and mc.get("status") == "warning":
        hint = 'Publicação bloqueada: use "Enquadrar 9:16" para ajustar o vídeo antes de enviar.'
    elif not media_ready:
        hint = f"Publicação bloqueada na validação local: {detail}"
    elif not session_ok:
        hint = "Publicação bloqueada: entre no Instagram para validar a sessão antes de enviar."
    else:
        hint = "Publicação indisponível no momento."
    return can_watch, can_frame, can_publish, hint
