"""Aba Histórico: filtros por situação/data, paginação e resolução de tentativas."""
from __future__ import annotations

import copy
from datetime import date

from PySide6.QtCore import QDate, QLocale, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from stories_app import pipeline
from stories_app.ui.theme import PALETTE
from stories_app.ui.widgets import (
    EmptyStateCard,
    TechnicalDetailsDisclosure,
    make_badge,
)


class HistoryTab(QWidget):
    """Exibe o histórico paginado e filtrável de tentativas de publicação."""

    filters_changed = Signal()
    resolve_requested = Signal(dict)
    goto_next_requested = Signal()

    def __init__(self, parent: QWidget | None = None, *, initial_date: date | None = None) -> None:
        super().__init__(parent)
        self.page = 1
        self._last_history_sig: object = None
        self._history_resolve_buttons: list[QPushButton] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        filters = QHBoxLayout()
        self.lbl_status_filter = QLabel('Situação:')
        self.cmb_status = QComboBox()
        self.cmb_status.setAccessibleName('Filtrar histórico por situação')
        self.lbl_status_filter.setBuddy(self.cmb_status)
        self.cmb_status.addItem('Todas as situações', 'all')
        self.cmb_status.addItem('Publicado', 'posted')
        self.cmb_status.addItem('Falhou antes do envio', 'failed')
        self.cmb_status.addItem('Resultado incerto', 'unknown')
        self.cmb_status.addItem('Em andamento', 'claimed')
        self.chk_date_filter = QCheckBox('Filtrar por data')
        self.chk_date_filter.setAccessibleName('Ativar filtro por data no histórico')
        self.lbl_date_filter = QLabel('Data:')
        self.date_filter_edit = QDateEdit()
        self.date_filter_edit.setCalendarPopup(True)
        self.date_filter_edit.setDisplayFormat('dd/MM/yyyy')
        self.date_filter_edit.setLocale(QLocale(QLocale.Language.Portuguese, QLocale.Country.Brazil))
        today = initial_date or date.today()
        self.date_filter_edit.setDate(QDate(today.year, today.month, today.day))
        self.date_filter_edit.setEnabled(False)
        self.date_filter_edit.setAccessibleName('Filtrar histórico por data, formato dd/MM/aaaa')
        self.lbl_date_filter.setBuddy(self.date_filter_edit)
        self.date_filter_edit.setMaximumWidth(150)
        self.btn_filter = QPushButton('Filtrar')
        self.btn_filter.setAccessibleName('Aplicar filtros do histórico')
        self.btn_clear_filters = QPushButton('Limpar filtros')
        self.btn_clear_filters.setAccessibleName('Limpar filtros do histórico')
        filters.addWidget(self.lbl_status_filter)
        filters.addWidget(self.cmb_status)
        filters.addWidget(self.chk_date_filter)
        filters.addWidget(self.lbl_date_filter)
        filters.addWidget(self.date_filter_edit)
        filters.addWidget(self.btn_filter)
        filters.addWidget(self.btn_clear_filters)
        filters.addStretch(1)
        layout.addLayout(filters)

        self.lbl_history_filter_error = QLabel('')
        self.lbl_history_filter_error.setWordWrap(True)
        self.lbl_history_filter_error.setStyleSheet(f'color: {PALETTE["attention"]}; font-weight: 600;')
        self.lbl_history_filter_error.setVisible(False)
        layout.addWidget(self.lbl_history_filter_error)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        list_widget = QWidget()
        self.history_list_layout = QVBoxLayout(list_widget)
        self.history_list_layout.setSpacing(8)
        self.history_list_layout.addStretch(1)
        scroll.setWidget(list_widget)
        layout.addWidget(scroll, 1)

        pager = QHBoxLayout()
        self.btn_prev_page = QPushButton('← Anterior')
        self.btn_prev_page.setAccessibleName('Página anterior do histórico')
        self.lbl_page = QLabel('Página 1')
        self.lbl_page.setObjectName('Muted')
        self.lbl_page.setAccessibleName('Indicador de página do histórico')
        self.btn_next_page = QPushButton('Próxima →')
        self.btn_next_page.setAccessibleName('Próxima página do histórico')
        pager.addStretch(1)
        pager.addWidget(self.btn_prev_page)
        pager.addWidget(self.lbl_page)
        pager.addWidget(self.btn_next_page)
        layout.addLayout(pager)

        self.btn_filter.clicked.connect(self._reset_page_and_emit)
        self.btn_clear_filters.clicked.connect(self.clear_filters)
        self.chk_date_filter.toggled.connect(self._on_date_filter_toggled)
        self.cmb_status.currentIndexChanged.connect(self._reset_page_and_emit)
        self.btn_prev_page.clicked.connect(self._prev_page)
        self.btn_next_page.clicked.connect(self._next_page)

    def status_filter(self) -> str:
        return str(self.cmb_status.currentData() or 'all')

    def date_filter(self) -> str:
        if not self.chk_date_filter.isChecked():
            return ''
        qd = self.date_filter_edit.date()
        return date(qd.year(), qd.month(), qd.day()).isoformat()

    def _on_date_filter_toggled(self, checked: bool) -> None:
        self.date_filter_edit.setEnabled(checked)

    def clear_filters(self) -> None:
        self.cmb_status.blockSignals(True)
        self.cmb_status.setCurrentIndex(0)
        self.cmb_status.blockSignals(False)
        self.chk_date_filter.blockSignals(True)
        self.chk_date_filter.setChecked(False)
        self.chk_date_filter.blockSignals(False)
        self.date_filter_edit.setEnabled(False)
        self.lbl_history_filter_error.setText('')
        self.lbl_history_filter_error.setVisible(False)
        self.page = 1
        self.filters_changed.emit()

    def _reset_page_and_emit(self) -> None:
        self.lbl_history_filter_error.setText('')
        self.lbl_history_filter_error.setVisible(False)
        self.page = 1
        self.filters_changed.emit()

    def set_busy(self, busy: bool) -> None:
        for btn in self._history_resolve_buttons:
            btn.setEnabled(not busy)

    def _prev_page(self) -> None:
        if self.page > 1:
            self.page -= 1
            self.filters_changed.emit()

    def _next_page(self) -> None:
        self.page += 1
        self.filters_changed.emit()

    def update_view(self, snap: dict, *, busy: bool = False) -> None:
        hist = snap.get('history') or {}
        items = hist.get('items') or []
        has_filter = self.status_filter() != 'all' or bool(self.date_filter())
        total = int(hist.get('total') or 0)
        psize = max(1, int(hist.get('page_size') or 10))
        history_sig = (items, total, psize, self.page, has_filter)
        if history_sig == self._last_history_sig:
            return
        self._last_history_sig = copy.deepcopy(history_sig)
        self._history_resolve_buttons.clear()

        # Remove todos widgets exceto o stretch final
        while self.history_list_layout.count() > 1:
            item = self.history_list_layout.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()

        if not items:
            if has_filter:
                empty_card = EmptyStateCard(
                    'Nenhuma tentativa encontrada para este filtro.',
                    'Ajuste a situação ou a data selecionada, ou limpe os filtros para ver todo o histórico.',
                    actions=[('Limpar filtros', self.clear_filters, False)],
                )
            else:
                empty_card = EmptyStateCard(
                    'Nenhuma tentativa registrada ainda.',
                    'Quando um Story for publicado ou tentado, o histórico aparecerá aqui.',
                )
            self.history_list_layout.insertWidget(0, empty_card)
        for row_idx, item in enumerate(items):
            card = QFrame()
            card.setObjectName('CardAlt')
            lay = QVBoxLayout(card)
            top = QHBoxLayout()
            st = item['status']
            if st == 'posted':
                fg, bg = PALETTE['success'], PALETTE['success_bg']
            elif st in ('unknown', 'claimed'):
                fg, bg = PALETTE['attention'], PALETTE['attention_bg']
            elif st == 'failed':
                fg, bg = PALETTE['danger'], PALETTE['danger_bg']
            else:
                fg, bg = PALETTE['text_secondary'], PALETTE['surface']
            top.addWidget(make_badge(item['status_label'], fg, bg))
            top.addStretch(1)
            ts_lbl = QLabel(
                f'{item["origin_label"]} · {item.get("observed_at_local") or item.get("started_at_local") or item["local_day"]}'
            )
            ts_lbl.setObjectName('Muted')
            ts_lbl.setWordWrap(True)
            top.addWidget(ts_lbl)
            lay.addLayout(top)

            fname_lbl = QLabel(item['filename'])
            fname_lbl.setStyleSheet('font-weight: 600;')
            fname_lbl.setWordWrap(True)
            fname_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lay.addWidget(fname_lbl)

            if item.get('error_message'):
                err_lbl = QLabel(item['error_message'])
                err_lbl.setObjectName('Muted')
                err_lbl.setWordWrap(True)
                lay.addWidget(err_lbl)
            elif st == 'posted':
                is_manual_confirmed = item.get('story_pk') == pipeline.MANUAL_POSTED_STORY_PK
                posted_lbl = QLabel('Confirmado manualmente' if is_manual_confirmed else 'Publicado no Instagram')
                posted_lbl.setObjectName('Muted')
                posted_lbl.setWordWrap(True)
                lay.addWidget(posted_lbl)

            if st in ('unknown', 'claimed'):
                btn_res = QPushButton('Registrar verificação →')
                btn_res.setObjectName('PrimaryButton')
                btn_res.setEnabled(not busy)
                btn_res.clicked.connect(lambda _=False, att=item: self.resolve_requested.emit(att))
                self._history_resolve_buttons.append(btn_res)
                lay.addWidget(btn_res, 0, Qt.AlignmentFlag.AlignLeft)
            elif item.get('can_retry_manual'):
                btn_retry = QPushButton('Ir para Próximo (nova confirmação)')
                btn_retry.clicked.connect(self.goto_next_requested.emit)
                lay.addWidget(btn_retry, 0, Qt.AlignmentFlag.AlignLeft)

            tech_parts = [f'Registro {item["id"]}']
            if item.get('framing_mode'):
                fmode = 'Encaixar' if item['framing_mode'] == 'fit' else 'Preencher'
                tech_parts.append(f'Cópia local 9:16 aplicada ({fmode})')
            if item.get('story_pk'):
                if item['story_pk'] == pipeline.MANUAL_POSTED_STORY_PK:
                    tech_parts.append('Confirmação manual registrada')
                else:
                    tech_parts.append(f'Story ID: {item["story_pk"]}')
            lay.addWidget(
                TechnicalDetailsDisclosure(
                    ' · '.join(tech_parts),
                    align_right=True,
                    accessible_name=f'Detalhes técnicos de {item["filename"]}',
                )
            )

            self.history_list_layout.insertWidget(row_idx, card)

        total = int(hist.get('total') or 0)
        psize = max(1, int(hist.get('page_size') or 10))
        total_pages = max(1, (total + psize - 1) // psize)
        self.lbl_page.setText(f'Página {self.page} de {total_pages} ({total} itens)')
        self.btn_prev_page.setEnabled(self.page > 1)
        self.btn_next_page.setEnabled(self.page < total_pages)
