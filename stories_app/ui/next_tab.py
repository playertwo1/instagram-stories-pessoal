"""Aba Próximo: faixa recolhível de configuração e prévia vertical local com ações de publicação."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from stories_app.framing import FramedCopyResult
from stories_app.ui.onboarding import OnboardingChecklistWidget
from stories_app.ui.shell_widgets import badge_colors_for_tray_state
from stories_app.ui.theme import PALETTE
from stories_app.ui.widgets import (
    AsyncProgressBar,
    EmptyStateCard,
    make_badge,
    update_badge,
)

if TYPE_CHECKING:
    from stories_app.ui.backend import AppBackend

ThumbKey = tuple[str, int, int]


class _CurrentPageStackedWidget(QStackedWidget):
    """QStackedWidget que calcula sizeHint/minimumSizeHint apenas pela página ativa."""

    def sizeHint(self) -> QSize:
        current = self.currentWidget()
        return current.sizeHint() if current is not None else super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        current = self.currentWidget()
        return (
            current.minimumSizeHint()
            if current is not None
            else super().minimumSizeHint()
        )


class _NextEmptyStateCard(EmptyStateCard):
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

        self.lbl_badge = make_badge(
            "FILA", PALETTE["text_secondary"], PALETTE["surface_alt"]
        )
        lay.insertWidget(0, self.lbl_badge, 0, Qt.AlignmentFlag.AlignHCenter)

        self.lbl_title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.lbl_title.setStyleSheet(
            f"font-size: 15pt; font-weight: 700; color: {PALETTE['text']};"
        )

        self.lbl_description.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self.lbl_meta = QLabel("")
        self.lbl_meta.setObjectName("Subtle")
        self.lbl_meta.setWordWrap(True)
        self.lbl_meta.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        # Inserir antes da linha de botões
        lay.insertWidget(3, self.lbl_meta)

        btn_item = lay.itemAt(lay.count() - 1)
        if btn_item is not None and isinstance(btn_item.layout(), QHBoxLayout):
            btn_row = btn_item.layout()
            assert isinstance(btn_row, QHBoxLayout)
            btn_row.insertStretch(0, 1)

    def set_badge(self, text: str, fg: str, bg: str) -> None:
        update_badge(self.lbl_badge, text, fg, bg)

    def set_meta(self, text: str) -> None:
        self.lbl_meta.setText(text)


class NextTab(QWidget):
    """Aba Próximo contendo a faixa recolhível de setup inicial e a prévia do próximo vídeo."""

    configure_account_requested = Signal()
    login_requested = Signal()
    sync_requested = Signal()
    register_task_requested = Signal()
    open_video_folder_requested = Signal()
    watch_video_requested = Signal()
    frame_video_requested = Signal()
    discard_framed_copy_requested = Signal()
    retry_preview_requested = Signal()
    retry_snapshot_requested = Signal()
    open_diagnostics_requested = Signal()
    publish_requested = Signal()
    setup_toggled = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pixmap_cache: dict[ThumbKey, QPixmap] = {}
        self._scaled_thumb_cache: dict[tuple[ThumbKey, int, int], QPixmap] = {}
        self._last_rendered_thumb_key: tuple[str, ThumbKey | None] | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self._next_page = QWidget()
        next_root = QVBoxLayout(self._next_page)
        next_root.setContentsMargins(14, 14, 14, 14)
        next_root.setSpacing(12)

        # Faixa recolhível de configuração inicial acima da prévia
        self.onboarding = OnboardingChecklistWidget()
        self.onboarding.configure_account_requested.connect(
            self.configure_account_requested.emit
        )
        self.onboarding.login_requested.connect(self.login_requested.emit)
        self.onboarding.sync_requested.connect(self.sync_requested.emit)
        self.onboarding.register_task_requested.connect(
            self.register_task_requested.emit
        )
        self.onboarding.toggled.connect(self._on_setup_toggled)
        next_root.addWidget(self.onboarding)

        # Pilha alternando entre a prévia populada e a página dedicada de estado vazio
        self.content_stack: QStackedWidget = _CurrentPageStackedWidget()

        # Página 0: prévia vertical local + ações de publicação
        self.preview_page = QWidget()
        layout = QHBoxLayout(self.preview_page)
        layout.setSpacing(18)
        layout.setContentsMargins(0, 0, 0, 0)

        self.left_card = QFrame()
        self.left_card.setObjectName("CardAlt")
        left_lay = QVBoxLayout(self.left_card)
        left_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_thumb = QLabel("Prévia local")
        self.lbl_thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_thumb.setMinimumSize(216, 384)
        self.lbl_thumb.setStyleSheet(
            f"background-color: {PALETTE['bg']}; border-radius: 10px; border: 1px solid {PALETTE['border']};"
        )
        self.preview_error_box = QFrame()
        self.preview_error_box.setMinimumSize(216, 384)
        self.preview_error_box.setMaximumWidth(236)
        self.preview_error_box.setStyleSheet(
            f"QFrame {{ background-color: {PALETTE['bg']}; border-radius: 10px; "
            f"border: 2px dashed {PALETTE['attention']}; }}"
        )
        err_lay = QVBoxLayout(self.preview_error_box)
        err_lay.setContentsMargins(14, 18, 14, 18)
        err_lay.setSpacing(10)
        err_lay.addStretch(1)
        self.lbl_preview_error_title = QLabel("Prévia local indisponível")
        self.lbl_preview_error_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview_error_title.setWordWrap(True)
        self.lbl_preview_error_title.setStyleSheet(
            f"border: none; color: {PALETTE['attention']}; font-weight: 700;"
        )
        self.lbl_preview_error_detail = QLabel("")
        self.lbl_preview_error_detail.setObjectName("Muted")
        self.lbl_preview_error_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview_error_detail.setWordWrap(True)
        self.lbl_preview_error_detail.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum
        )
        self.lbl_preview_error_detail.setStyleSheet("border: none;")
        self.btn_retry_preview = QPushButton("Tentar novamente")
        self.btn_retry_preview.setObjectName("PrimaryButton")
        self.btn_retry_preview.setAccessibleName(
            "Tentar gerar novamente a prévia local"
        )
        self.btn_preview_diag = QPushButton("Abrir diagnóstico")
        self.btn_preview_diag.setAccessibleName(
            "Abrir aba Diagnóstico para verificar ferramentas"
        )
        err_lay.addWidget(self.lbl_preview_error_title)
        err_lay.addWidget(self.lbl_preview_error_detail)
        err_lay.addWidget(self.btn_retry_preview)
        err_lay.addWidget(self.btn_preview_diag)
        err_lay.addStretch(1)
        self.preview_error_box.setVisible(False)

        self.lbl_duration = QLabel("")
        self.lbl_duration.setObjectName("Muted")
        self.lbl_duration.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_lay.addWidget(self.lbl_thumb)
        left_lay.addWidget(self.preview_error_box)
        left_lay.addWidget(self.lbl_duration)
        layout.addWidget(self.left_card, 0)

        right = QVBoxLayout()
        right.setSpacing(10)
        self.lbl_next_badge = make_badge(
            "PRÓXIMO PREVISTO", PALETTE["scheduled"], PALETTE["scheduled_bg"]
        )
        right.addWidget(self.lbl_next_badge, 0, Qt.AlignmentFlag.AlignLeft)

        self.lbl_next_title = QLabel("Nenhum vídeo selecionado")
        self.lbl_next_title.setObjectName("Title")
        self.lbl_next_title.setWordWrap(True)
        self.lbl_next_title.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        right.addWidget(self.lbl_next_title)

        self.lbl_next_account = QLabel("")
        self.lbl_next_account.setObjectName("Muted")
        self.lbl_next_account.setWordWrap(True)
        right.addWidget(self.lbl_next_account)

        self.lbl_next_pos = QLabel("")
        self.lbl_next_pos.setObjectName("Muted")
        self.lbl_next_pos.setWordWrap(True)
        right.addWidget(self.lbl_next_pos)

        self.lbl_next_sync = QLabel("")
        self.lbl_next_sync.setObjectName("Subtle")
        self.lbl_next_sync.setWordWrap(True)
        right.addWidget(self.lbl_next_sync)

        self.media_box = QFrame()
        self.media_box.setObjectName("CardAlt")
        mbox_lay = QVBoxLayout(self.media_box)
        self.lbl_media_status = QLabel("Verificando mídia local…")
        self.lbl_media_status.setStyleSheet(
            f"font-weight: 700; color: {PALETTE['text_secondary']};"
        )
        self.lbl_media_detail = QLabel("")
        self.lbl_media_detail.setObjectName("Muted")
        self.lbl_media_detail.setWordWrap(True)
        mbox_lay.addWidget(self.lbl_media_status)
        mbox_lay.addWidget(self.lbl_media_detail)
        right.addWidget(self.media_box)

        self.framed_active_row = QWidget()
        framed_row_lay = QHBoxLayout(self.framed_active_row)
        framed_row_lay.setContentsMargins(0, 0, 0, 0)
        framed_row_lay.setSpacing(10)
        self.lbl_framed_active = QLabel("")
        self.lbl_framed_active.setStyleSheet(
            f"color: {PALETTE['primary']}; font-weight: 600;"
        )
        self.lbl_framed_active.setWordWrap(True)
        self.lbl_framed_active.setVisible(False)
        self.btn_discard_framed = QPushButton("Usar original")
        self.btn_discard_framed.setAccessibleName(
            "Descartar cópia 9 por 16 e usar vídeo original"
        )
        self.btn_discard_framed.setVisible(False)
        framed_row_lay.addWidget(self.lbl_framed_active, 1)
        framed_row_lay.addWidget(
            self.btn_discard_framed, 0, Qt.AlignmentFlag.AlignVCenter
        )
        self.framed_active_row.setVisible(False)
        right.addWidget(self.framed_active_row)

        self.framing_progress_bar = AsyncProgressBar()
        self.framing_progress_box = self.framing_progress_bar
        self.lbl_framing_progress = self.framing_progress_bar.lbl_status
        self.framing_progress = self.framing_progress_bar.progress
        right.addWidget(self.framing_progress_bar)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_watch = QPushButton("Ver vídeo")
        self.btn_watch.setAccessibleName("Abrir vídeo local no player padrão")
        self.btn_open_folder = QPushButton("Abrir pasta")
        self.btn_open_folder.setAccessibleName("Abrir pasta local de vídeos")
        self.btn_frame = QPushButton("Enquadrar 9:16")
        self.btn_frame.setAccessibleName("Ajustar enquadramento 9 por 16")
        self.btn_publish = QPushButton("Publicar agora")
        self.btn_publish.setObjectName("PrimaryButton")
        self.btn_publish.setAccessibleName("Publicar agora com confirmação")
        self.btn_watch.setEnabled(False)
        self.btn_frame.setEnabled(False)
        self.btn_publish.setEnabled(False)
        actions.addWidget(self.btn_watch)
        actions.addWidget(self.btn_open_folder)
        actions.addWidget(self.btn_frame)
        actions.addWidget(self.btn_publish)
        actions.addStretch(1)
        right.addLayout(actions)

        self.lbl_confirm_hint = QLabel(
            "Você confirma o vídeo e a conta antes de enviar."
        )
        self.lbl_confirm_hint.setObjectName("Subtle")
        self.lbl_confirm_hint.setWordWrap(True)
        right.addWidget(self.lbl_confirm_hint)
        right.addStretch(1)

        layout.addLayout(right, 1)
        self.content_stack.addWidget(self.preview_page)

        # Página 1: estado vazio dedicado com cartão centralizado e ações deduplicadas
        self.empty_page = QWidget()
        empty_lay = QVBoxLayout(self.empty_page)
        empty_lay.setContentsMargins(0, 0, 0, 0)
        empty_lay.setSpacing(0)
        self.next_empty_card = _NextEmptyStateCard(
            "Nenhum vídeo elegível na fila",
            "Adicione arquivos .mp4 na pasta de vídeos ou clique em Atualizar fila para carregar a rodada.",
            actions=[
                ("Atualizar fila", self.sync_requested.emit, True),
                ("Abrir pasta de vídeos", self.open_video_folder_requested.emit, False),
            ],
        )
        self.next_empty_card.setMinimumHeight(200)
        empty_lay.addWidget(self.next_empty_card, 1)
        self.content_stack.addWidget(self.empty_page)

        # Página 2: estado inicial de carregamento
        self.loading_page = QWidget()
        loading_lay = QVBoxLayout(self.loading_page)
        loading_lay.setContentsMargins(0, 0, 0, 0)
        loading_lay.setSpacing(0)
        self.next_loading_card = QFrame()
        self.next_loading_card.setObjectName("Card")
        self.next_loading_card.setMinimumHeight(200)
        lcard_lay = QVBoxLayout(self.next_loading_card)
        lcard_lay.setContentsMargins(24, 24, 24, 24)
        lcard_lay.setSpacing(10)
        lcard_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_loading_badge = make_badge(
            "CARREGANDO", PALETTE["text_secondary"], PALETTE["surface_alt"]
        )
        lcard_lay.addWidget(self.lbl_loading_badge, 0, Qt.AlignmentFlag.AlignHCenter)
        self.lbl_loading_title = QLabel("Carregando painel…")
        self.lbl_loading_title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.lbl_loading_title.setStyleSheet(
            f"font-size: 15pt; font-weight: 700; color: {PALETTE['text']};"
        )
        lcard_lay.addWidget(self.lbl_loading_title)
        self.lbl_loading_desc = QLabel("Lendo fila, prévia local e status da conta.")
        self.lbl_loading_desc.setObjectName("Muted")
        self.lbl_loading_desc.setWordWrap(True)
        self.lbl_loading_desc.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lcard_lay.addWidget(self.lbl_loading_desc)
        self.loading_progress_bar = AsyncProgressBar()
        lcard_lay.addWidget(self.loading_progress_bar)
        loading_lay.addWidget(self.next_loading_card, 1)
        self.content_stack.addWidget(self.loading_page)

        # Página 3: estado de erro inicial do painel
        self.error_page = QWidget()
        error_lay = QVBoxLayout(self.error_page)
        error_lay.setContentsMargins(0, 0, 0, 0)
        error_lay.setSpacing(0)
        self.next_error_card = _NextEmptyStateCard(
            "Não foi possível carregar o painel",
            "Ocorreu um erro ao ler o painel. Tente novamente ou abra o diagnóstico.",
            actions=[
                ("Tentar novamente", self.retry_snapshot_requested.emit, True),
                ("Abrir diagnóstico", self.open_diagnostics_requested.emit, False),
            ],
        )
        self.next_error_card.set_badge(
            "ATENÇÃO", PALETTE["attention"], PALETTE["attention_bg"]
        )
        self.next_error_card.setMinimumHeight(200)
        error_lay.addWidget(self.next_error_card, 1)
        self.content_stack.addWidget(self.error_page)

        self.set_loading_state()

        next_root.addWidget(self.content_stack, 1)

        scroll.setWidget(self._next_page)
        root.addWidget(scroll)

        self.btn_watch.clicked.connect(self.watch_video_requested.emit)
        self.btn_open_folder.clicked.connect(self.open_video_folder_requested.emit)
        self.btn_frame.clicked.connect(self.frame_video_requested.emit)
        self.btn_discard_framed.clicked.connect(self.discard_framed_copy_requested.emit)
        self.btn_retry_preview.clicked.connect(self.retry_preview_requested.emit)
        self.btn_preview_diag.clicked.connect(self.open_diagnostics_requested.emit)
        self.btn_publish.clicked.connect(self.publish_requested.emit)

    def _set_stack_page(self, page: QWidget) -> None:
        if page is self.preview_page:
            self.lbl_thumb.setMinimumSize(216, 384)
            self.preview_error_box.setMinimumSize(216, 384)
            self.content_stack.setMinimumHeight(0)
        else:
            self.lbl_thumb.setMinimumSize(0, 0)
            self.preview_error_box.setMinimumSize(0, 0)
            self.content_stack.setMinimumHeight(0)
        for i in range(self.content_stack.count()):
            w = self.content_stack.widget(i)
            if w is None:
                continue
            if w is page:
                w.setSizePolicy(
                    QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred
                )
                w.setMaximumHeight(16777215)
            else:
                w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
                w.setMaximumHeight(0)
        self.content_stack.setCurrentWidget(page)
        self.content_stack.updateGeometry()
        self._next_page.adjustSize()

    def _on_setup_toggled(self) -> None:
        self.sync_primary_buttons()
        self.setup_toggled.emit()

    def _empty_description_text(self, videos_in_strip: bool) -> str:
        if videos_in_strip:
            return "Adicione arquivos .mp4 na pasta de vídeos para começar a montar a rodada."
        return "Adicione arquivos .mp4 na pasta de vídeos ou clique em Atualizar fila para carregar a rodada."

    def sync_primary_buttons(self) -> None:
        strip_owns_primary = self.onboarding.owns_primary()
        videos_in_strip = self.onboarding.step_visible("videos")
        OnboardingChecklistWidget.set_button_primary(
            self.btn_publish, not strip_owns_primary
        )
        if self.next_empty_card.buttons:
            btn_sync = self.next_empty_card.buttons[0]
            btn_sync.setVisible(not videos_in_strip)
            OnboardingChecklistWidget.set_button_primary(
                btn_sync,
                (not videos_in_strip) and (not strip_owns_primary),
            )
            if len(self.next_empty_card.buttons) > 1:
                btn_folder = self.next_empty_card.buttons[1]
                btn_folder.setVisible(True)
                OnboardingChecklistWidget.set_button_primary(btn_folder, False)
        self.next_empty_card.lbl_description.setText(
            self._empty_description_text(videos_in_strip)
        )

    def load_cached_pixmap_with_error(
        self,
        thumb_file: object,
    ) -> tuple[QPixmap | None, ThumbKey | None, str | None]:
        if not thumb_file:
            return None, None, None
        path = Path(str(thumb_file))
        try:
            st = path.stat()
            resolved = str(path.resolve())
        except OSError:
            return None, None, "Não foi possível ler o arquivo de prévia local."
        key: ThumbKey = (resolved, st.st_mtime_ns, st.st_size)
        cached = self._pixmap_cache.get(key)
        if cached is not None:
            return cached, key, None
        pm = QPixmap(str(path))
        if pm.isNull():
            return None, None, "A imagem da prévia local está corrompida ou ilegível."
        if len(self._pixmap_cache) >= 32:
            self._pixmap_cache.pop(next(iter(self._pixmap_cache)))
        self._pixmap_cache[key] = pm
        return pm, key, None

    def _get_scaled_pixmap(
        self,
        pixmap: QPixmap,
        key: ThumbKey | None,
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

    def set_loading_state(self) -> None:
        self.onboarding.setVisible(False)
        self.loading_progress_bar.start("Carregando painel…", cancellable=False)
        self._set_stack_page(self.loading_page)

    def set_error_state(self, message: str) -> None:
        self.onboarding.setVisible(False)
        self.loading_progress_bar.stop()
        detail = message.strip() or "Erro desconhecido ao ler os dados do painel."
        self.next_error_card.set_content(
            "Não foi possível carregar o painel",
            f"Erro ao ler painel: {detail}",
        )
        self.next_error_card.set_meta(
            "Verifique o diagnóstico ou tente atualizar o painel novamente."
        )
        self.next_error_card.set_badge(
            "ATENÇÃO", PALETTE["attention"], PALETTE["attention_bg"]
        )
        self._set_stack_page(self.error_page)

    def set_busy(self, busy: bool) -> None:
        self.onboarding.set_busy(busy)
        if self.next_empty_card.buttons:
            self.next_empty_card.buttons[0].setEnabled(not busy)
        if self.next_error_card.buttons:
            self.next_error_card.buttons[0].setEnabled(not busy)
        if busy:
            self.btn_watch.setEnabled(False)
            self.btn_publish.setEnabled(False)
            self.btn_frame.setEnabled(False)
            self.btn_discard_framed.setEnabled(False)
            self.btn_retry_preview.setEnabled(False)

    def set_framing_busy(self, busy: bool) -> None:
        if busy:
            self.framing_progress_bar.start(
                "Atualizando prévia do vídeo enquadrado…", cancellable=False
            )
        else:
            self.framing_progress_bar.stop()

    def update_view(
        self,
        snap: dict,
        *,
        backend: AppBackend,
        current_thumb: QPixmap | None,
        framed_thumb: QPixmap | None,
        active_framed_copy: FramedCopyResult | None,
        busy: bool,
        framing_busy: bool,
        current_thumb_key: ThumbKey | None = None,
        framed_thumb_key: ThumbKey | None = None,
        current_thumb_error: str | None = None,
        framed_thumb_error: str | None = None,
    ) -> str | None:
        self.loading_progress_bar.stop()
        self.onboarding.setVisible(True)
        cand = snap.get("next_candidate")
        block = snap.get("blocking_reason")
        today_posted = snap.get("today_status") == "posted"
        sync_info = snap.get("last_sync") or {}
        sync_txt = f"Última atualização: {sync_info.get('last_success_local') or 'não registrada'}"
        if sync_info.get("stale"):
            sync_txt += " (em cache — última tentativa falhou)"
        self.lbl_next_sync.setText(sync_txt)

        subtitle = self.onboarding.update_from_snapshot(
            snap, is_demo=backend.is_demo, busy=busy
        )
        self.sync_primary_buttons()

        if cand is None:
            self._last_rendered_thumb_key = None
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText("Sem vídeo")
            self.lbl_duration.setText("")
            empty_state = snap.get("tray_state") or "no_videos"
            if empty_state == "ready":
                empty_state = "no_videos"
            fg, bg = badge_colors_for_tray_state(empty_state)
            update_badge(self.lbl_next_badge, "FILA", fg, bg)
            self.next_empty_card.set_badge("FILA", fg, bg)
            empty_msg = (snap.get("queue") or {}).get(
                "empty_message"
            ) or "Nenhum vídeo elegível"
            account = str(snap.get("account") or "").strip()
            account_txt = (
                f"Conta de destino: @{account}"
                if account
                else "Conta de destino: não configurada"
            )
            self.lbl_next_title.setText("")
            self.lbl_next_account.setText(account_txt)
            self.lbl_next_pos.setText("")
            self.lbl_media_status.setText("Sem arquivo para validar")
            self.lbl_media_status.setStyleSheet(
                f"font-weight: 700; color: {PALETTE['text_secondary']};"
            )
            self.lbl_media_detail.setText("")
            self.next_empty_card.set_content(
                empty_msg,
                self._empty_description_text(self.onboarding.step_visible("videos")),
            )
            self.next_empty_card.set_meta(f"{account_txt} · {sync_txt}")
            self.btn_watch.setEnabled(False)
            self.btn_frame.setEnabled(False)
            self.btn_publish.setEnabled(False)
            self.btn_discard_framed.setVisible(False)
            self.framed_active_row.setVisible(False)
            self.preview_error_box.setVisible(False)
            self.lbl_thumb.setVisible(True)
            self.lbl_confirm_hint.setText(
                "Publicação indisponível: não há vídeo elegível na fila."
            )
            self.lbl_framed_active.setVisible(False)
            self._set_stack_page(self.empty_page)
            return subtitle

        self._set_stack_page(self.preview_page)

        framed_ready = (
            active_framed_copy is not None
            and framed_thumb is not None
            and not framed_thumb.isNull()
        )
        framed_preview_missing = (
            active_framed_copy is not None and not framed_ready and not framing_busy
        )
        if active_framed_copy is not None:
            active_thumb = framed_thumb if framed_ready else None
            active_thumb_key = framed_thumb_key if framed_ready else None
            thumb_kind = "framed"
        else:
            active_thumb = current_thumb
            active_thumb_key = current_thumb_key
            thumb_kind = "orig"

        render_key = (
            (thumb_kind, active_thumb_key)
            if active_thumb and not active_thumb.isNull()
            else None
        )
        if active_thumb and not active_thumb.isNull():
            self.preview_error_box.setVisible(False)
            self.lbl_thumb.setVisible(True)
            if (
                render_key is None
                or render_key != self._last_rendered_thumb_key
                or self.lbl_thumb.pixmap().isNull()
            ):
                self.lbl_thumb.setPixmap(
                    self._get_scaled_pixmap(active_thumb, active_thumb_key, 216, 384)
                )
                self._last_rendered_thumb_key = render_key
        elif active_framed_copy is not None and framing_busy:
            self._last_rendered_thumb_key = None
            self.preview_error_box.setVisible(False)
            self.lbl_thumb.setVisible(True)
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText("Gerando prévia\n9:16…")
        else:
            self._last_rendered_thumb_key = None
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setVisible(False)
            self.preview_error_box.setVisible(True)
            if active_framed_copy is not None:
                self.lbl_preview_error_title.setText("Prévia 9:16 indisponível")
                self.lbl_preview_error_detail.setText(
                    framed_thumb_error
                    or "Não foi possível carregar a prévia da cópia local 9:16."
                )
                self.btn_retry_preview.setText("Regerar prévia 9:16")
            else:
                self.lbl_preview_error_title.setText("Prévia local indisponível")
                self.lbl_preview_error_detail.setText(
                    current_thumb_error
                    or snap.get("thumb_error")
                    or "Não foi possível gerar a prévia local do vídeo."
                )
                self.btn_retry_preview.setText("Tentar novamente")
            self.btn_retry_preview.setEnabled(not busy and not framing_busy)
            self.btn_preview_diag.setEnabled(not busy)

        mc = cand["media_check"]
        dur = mc.get("duration") or 0.0
        self.lbl_duration.setText(f"00:{int(dur):02d}" if dur < 60 else f"{int(dur)}s")
        fg, bg = badge_colors_for_tray_state(snap.get("tray_state", "ready"))
        update_badge(
            self.lbl_next_badge, snap.get("tray_label", "PRÓXIMO").upper(), fg, bg
        )
        self.lbl_next_title.setText(cand["filename"])
        self.lbl_next_account.setText(f"Conta de destino  @{cand['account']}")
        self.lbl_next_pos.setText(
            f"Vídeo {cand['position']} de {cand['total_in_cycle']}  ·  Rodada {cand['cycle_id']}"
        )

        if active_framed_copy is not None:
            mode_pt = "Encaixar" if active_framed_copy.mode == "fit" else "Preencher"
            if framed_preview_missing:
                self.lbl_media_status.setText(
                    "Cópia local 9:16 pronta (prévia não verificada)"
                )
                self.lbl_media_status.setStyleSheet(
                    f"font-weight: 700; color: {PALETTE['attention']};"
                )
                self.lbl_media_detail.setText(
                    f"{mode_pt} · {active_framed_copy.width} × {active_framed_copy.height} · regere a prévia para conferir"
                )
            else:
                self.lbl_media_status.setText("Cópia local 9:16 pronta")
                self.lbl_media_status.setStyleSheet(
                    f"font-weight: 700; color: {PALETTE['success']};"
                )
                self.lbl_media_detail.setText(
                    f"{mode_pt} · {active_framed_copy.width} × {active_framed_copy.height} · pronto para envio"
                )
            self.lbl_framed_active.setText(
                "Cópia local pronta para envio confirmado (original intacto)."
            )
            self.lbl_framed_active.setVisible(True)
            self.btn_discard_framed.setVisible(True)
            self.btn_discard_framed.setEnabled(not busy and not framing_busy)
            self.framed_active_row.setVisible(True)
            media_ready = True
        else:
            self.lbl_framed_active.setVisible(False)
            self.btn_discard_framed.setVisible(False)
            self.framed_active_row.setVisible(False)
            if mc["ok"]:
                self.lbl_media_status.setText("Vídeo verificado")
                self.lbl_media_status.setStyleSheet(
                    f"font-weight: 700; color: {PALETTE['success']};"
                )
                media_ready = True
            elif mc["status"] == "warning":
                self.lbl_media_status.setText("Precisa de enquadramento 9:16")
                self.lbl_media_status.setStyleSheet(
                    f"font-weight: 700; color: {PALETTE['attention']};"
                )
                media_ready = False
            else:
                self.lbl_media_status.setText("Bloqueado na validação local")
                self.lbl_media_status.setStyleSheet(
                    f"font-weight: 700; color: {PALETTE['danger']};"
                )
                media_ready = False
            self.lbl_media_detail.setText(mc.get("summary") or "")

        file_exists = cand.get("file_exists")
        file_ok = (
            bool(file_exists)
            if file_exists is not None
            else Path(cand["path"]).is_file()
        )
        session_ok = backend.is_demo or bool(snap.get("session_ready"))
        self.btn_watch.setEnabled(not busy and not framing_busy and file_ok)
        self.btn_frame.setEnabled(
            not busy
            and not framing_busy
            and file_ok
            and mc.get("duration", 0) >= 1
            and mc.get("duration", 0) <= 60
        )
        can_publish = (
            not busy
            and not framing_busy
            and file_ok
            and media_ready
            and session_ok
            and not today_posted
            and (block is None or block.get("code") != "uncertain_attempt")
        )
        self.btn_publish.setEnabled(can_publish)
        if can_publish:
            self.lbl_confirm_hint.setText(
                "Você confirma o vídeo e a conta antes de enviar."
            )
        elif busy:
            self.lbl_confirm_hint.setText(
                "Aguarde a operação atual terminar para publicar."
            )
        elif framing_busy:
            self.lbl_confirm_hint.setText(
                "Aguarde o enquadramento terminar para publicar."
            )
        elif block is not None and block.get("code") == "uncertain_attempt":
            self.lbl_confirm_hint.setText(
                "Publicação bloqueada: confirme primeiro a tentativa incerta no aviso acima."
            )
        elif today_posted:
            self.lbl_confirm_hint.setText(
                "Já existe um Story publicado hoje; o próximo envio será liberado amanhã."
            )
        elif not file_ok:
            self.lbl_confirm_hint.setText(
                "Publicação indisponível: o arquivo de vídeo não foi encontrado no cache."
            )
        elif not media_ready and mc.get("status") == "warning":
            self.lbl_confirm_hint.setText(
                'Publicação bloqueada: use "Enquadrar 9:16" para ajustar o vídeo antes de enviar.'
            )
        elif not media_ready:
            detail = mc.get("summary") or "verifique o arquivo de mídia."
            self.lbl_confirm_hint.setText(
                f"Publicação bloqueada na validação local: {detail}"
            )
        elif not session_ok:
            self.lbl_confirm_hint.setText(
                "Publicação bloqueada: entre no Instagram para validar a sessão antes de enviar."
            )
        else:
            self.lbl_confirm_hint.setText("Publicação indisponível no momento.")
        return subtitle
