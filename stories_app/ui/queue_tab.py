"""Aba Fila: ordem da rodada atual, indisponíveis e próximos vídeos."""
from __future__ import annotations

import copy
from collections.abc import Callable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from stories_app.ui.theme import PALETTE
from stories_app.ui.widgets import EmptyStateCard


class QueueTab(QWidget):
    """Exibe a fila da rodada atual sem reordenação."""

    sync_requested = Signal()
    open_video_folder_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._last_queue_header_sig: object = None
        self._last_queue_list_sig: object = None
        self._queue_sync_buttons: list[QPushButton] = []
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        self.queue_layout = QVBoxLayout(container)
        self.queue_layout.setContentsMargins(14, 14, 14, 14)
        self.queue_layout.setSpacing(10)

        self.lbl_queue_header = QLabel('Ordem da rodada, sem reordenar.')
        self.lbl_queue_header.setObjectName('Muted')
        self.lbl_queue_header.setWordWrap(True)
        self.queue_layout.addWidget(self.lbl_queue_header)

        self.queue_list_container = QVBoxLayout()
        self.queue_layout.addLayout(self.queue_list_container)
        self.queue_layout.addStretch(1)

        scroll.setWidget(container)
        root.addWidget(scroll)

    @staticmethod
    def _clear_layout(lay: QVBoxLayout) -> None:
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()

    def set_busy(self, busy: bool) -> None:
        for btn in self._queue_sync_buttons:
            btn.setEnabled(not busy)

    def update_view(
        self,
        snap: dict,
        *,
        clear_layout: Callable[[QVBoxLayout], None] | None = None,
        busy: bool = False,
    ) -> None:
        q = snap.get('queue') or {}
        cyc = snap.get('cycle')
        sync_info = snap.get('last_sync') or {}
        header_sig = (
            cyc,
            sync_info.get('last_success_local'),
            bool(sync_info.get('stale')),
            q.get('empty_message'),
        )
        if header_sig != self._last_queue_header_sig:
            self._last_queue_header_sig = copy.deepcopy(header_sig)
            sync_txt = f'Última atualização: {sync_info.get("last_success_local") or "não registrada"}'
            if sync_info.get('stale'):
                sync_txt += ' (dados em cache — última tentativa falhou)'
            if cyc:
                self.lbl_queue_header.setText(
                    f'Rodada {cyc["id"]} · {cyc["remaining"]} restante(s) · {cyc["completed"]} publicado(s). {sync_txt}'
                )
            else:
                self.lbl_queue_header.setText(f'{q.get("empty_message") or "Sem rodada ativa"}. {sync_txt}')

        queue_list_sig = (
            q.get('remaining') or [],
            q.get('unavailable') or [],
            q.get('pending_next_cycle') or [],
            q.get('empty_message'),
        )
        if queue_list_sig == self._last_queue_list_sig:
            return
        self._last_queue_list_sig = copy.deepcopy(queue_list_sig)
        (clear_layout or self._clear_layout)(self.queue_list_container)
        self._queue_sync_buttons.clear()

        for idx, item in enumerate(q.get('remaining') or []):
            card = QFrame()
            card.setObjectName('CardAlt')
            lay = QHBoxLayout(card)
            pos_lbl = QLabel(f'{item["position"]:02d}')
            pos_lbl.setStyleSheet(
                f'font-weight: 700; color: {PALETTE["primary"] if idx == 0 else PALETTE["text_secondary"]};'
            )
            name_lbl = QLabel(item['filename'])
            name_lbl.setWordWrap(True)
            name_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            status_lbl = QLabel('Próximo' if idx == 0 else ('No cache' if item['file_exists'] else 'Arquivo ausente'))
            status_lbl.setObjectName('Muted')
            lay.addWidget(pos_lbl)
            lay.addWidget(name_lbl, 1)
            lay.addWidget(status_lbl)
            self.queue_list_container.addWidget(card)

        unavail = q.get('unavailable') or []
        if unavail:
            hdr = QLabel('Indisponíveis nesta rodada:')
            hdr.setObjectName('SectionTitle')
            self.queue_list_container.addWidget(hdr)
            for item in unavail:
                lbl = QLabel(f'  {item["position"]:02d} · {item["filename"]} (indisponível)')
                lbl.setObjectName('Muted')
                lbl.setWordWrap(True)
                lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                self.queue_list_container.addWidget(lbl)

        pending = q.get('pending_next_cycle') or []
        if pending:
            hdr = QLabel('Entram na próxima rodada:')
            hdr.setObjectName('SectionTitle')
            self.queue_list_container.addWidget(hdr)
            for item in pending:
                lbl = QLabel(f'  • {item["filename"]}')
                lbl.setObjectName('Muted')
                lbl.setWordWrap(True)
                lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                self.queue_list_container.addWidget(lbl)

        if not (q.get('remaining') or []) and not unavail and not pending:
            empty_card = EmptyStateCard(
                q.get('empty_message') or 'Fila vazia',
                'Adicione vídeos .mp4 na pasta local ou clique em Atualizar fila para montar a fila.',
                actions=[
                    ('Atualizar fila', self.sync_requested.emit, True),
                    ('Abrir pasta de vídeos', self.open_video_folder_requested.emit, False),
                ],
            )
            self.queue_list_container.addWidget(empty_card)
            if empty_card.buttons:
                empty_card.buttons[0].setEnabled(not busy)
                self._queue_sync_buttons.append(empty_card.buttons[0])
