"""Checklist inline de configuração inicial (4 etapas)."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from stories_app import settings_store
from stories_app.ui.theme import PALETTE
from stories_app.ui.widgets import make_badge

if TYPE_CHECKING:
    from stories_app.ui.backend import AppBackend


class OnboardingChecklistWidget(QWidget):
    """Checklist de 4 passos exibida na aba Próximo enquanto a configuração inicial está pendente."""

    configure_account_requested = Signal()
    login_requested = Signal()
    sync_requested = Signal()
    register_task_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        setup_outer = QVBoxLayout(self)
        setup_outer.setContentsMargins(14, 14, 14, 14)
        setup_outer.setSpacing(12)

        self.setup_card = QFrame()
        self.setup_card.setObjectName('Card')
        card_lay = QVBoxLayout(self.setup_card)
        card_lay.setContentsMargins(0, 0, 0, 0)
        card_lay.setSpacing(0)

        hdr = QWidget()
        hdr.setObjectName('Row')
        hdr_lay = QVBoxLayout(hdr)
        hdr_lay.setContentsMargins(20, 18, 20, 16)
        hdr_lay.setSpacing(4)
        self.lbl_setup_title = QLabel('Prepare o envio diário')
        self.lbl_setup_title.setObjectName('SectionTitle')
        self.lbl_setup_subtitle = QLabel('Conclua os passos abaixo para ativar a publicação automática no Windows.')
        self.lbl_setup_subtitle.setObjectName('Muted')
        self.lbl_setup_subtitle.setWordWrap(True)
        hdr_lay.addWidget(self.lbl_setup_title)
        hdr_lay.addWidget(self.lbl_setup_subtitle)
        card_lay.addWidget(hdr)

        self.rows: dict[str, dict] = {}
        step_specs = (
            ('account', '1', 'Conta e senha do Instagram', 'Configurar conta', self.configure_account_requested.emit),
            ('session', '2', 'Sessão do Instagram', 'Entrar no Instagram', self.login_requested.emit),
            ('videos', '3', 'Vídeos no cache', 'Atualizar fila', self.sync_requested.emit),
            ('schedule', '4', 'Agendamento diário no Windows', 'Ativar agendamento', self.register_task_requested.emit),
        )
        for step_id, num, title_txt, btn_txt, handler in step_specs:
            line = QFrame()
            line.setObjectName('Hairline')
            card_lay.addWidget(line)

            row_w = QWidget()
            row_w.setObjectName('Row')
            rlay = QHBoxLayout(row_w)
            rlay.setContentsMargins(20, 14, 20, 14)
            rlay.setSpacing(14)

            indicator = QLabel(num)
            indicator.setAlignment(Qt.AlignmentFlag.AlignCenter)
            indicator.setFixedSize(32, 32)
            rlay.addWidget(indicator)

            text_col = QVBoxLayout()
            text_col.setSpacing(2)
            lbl_t = QLabel(title_txt)
            lbl_t.setStyleSheet('font-weight: 600;')
            lbl_d = QLabel('')
            lbl_d.setObjectName('Muted')
            lbl_d.setWordWrap(True)
            text_col.addWidget(lbl_t)
            text_col.addWidget(lbl_d)
            rlay.addLayout(text_col, 1)

            badge_done = make_badge('Concluído', PALETTE['success'], PALETTE['success_bg'])
            badge_done.setVisible(False)
            rlay.addWidget(badge_done)

            btn_action = QPushButton(btn_txt)
            btn_action.setMinimumHeight(36)
            btn_action.clicked.connect(lambda _=False, fn=handler: fn())
            rlay.addWidget(btn_action)

            card_lay.addWidget(row_w)
            self.rows[step_id] = {
                'row': row_w,
                'num': num,
                'indicator': indicator,
                'title': lbl_t,
                'detail': lbl_d,
                'badge': badge_done,
                'button': btn_action,
            }

        setup_outer.addWidget(self.setup_card)
        setup_outer.addStretch(1)

    @staticmethod
    def compute_steps(backend: AppBackend, snap: dict) -> list[dict]:
        service = backend.health_service
        cfg = service.settings()
        errors = settings_store.validate(cfg)
        username = cfg.get('IG_USERNAME', '').strip()
        user_valid = bool(username) and 'IG_USERNAME' not in errors
        pwd_ok = user_valid and service.has_password()
        account_done = user_valid and pwd_ok
        if account_done:
            account_detail = f'@{username} · Senha guardada no cofre do Windows'
        elif user_valid:
            account_detail = f'@{username} · Guarde a senha no cofre do Windows.'
        else:
            account_detail = 'Informe seu usuário e senha do Instagram para conectar a conta.'

        session_done = bool(snap.get('session_ready'))
        session_detail = (
            'Sessão validada neste computador.'
            if session_done
            else 'Valide o login com suporte a código 2FA direto no aplicativo.'
        )

        cand = snap.get('next_candidate')
        try:
            mp4_count = (
                sum(1 for p in backend.video_dir.iterdir() if p.suffix.lower() == '.mp4')
                if backend.video_dir.is_dir()
                else 0
            )
        except OSError:
            mp4_count = 0
        videos_done = cand is not None or mp4_count > 0
        if videos_done:
            videos_detail = f'{max(1, mp4_count)} vídeo(s) MP4 no cache local.'
        else:
            videos_detail = 'Nenhum vídeo MP4 no cache local ainda.'

        sched = snap.get('schedule') or {}
        post_time = cfg.get('POST_TIME') or '09:00'
        task_name = sched.get('task_name') or 'InstagramStoriesPessoal'
        if not sched.get('supported', True):
            sched_done = True
            sched_detail = 'Agendamento automático disponível apenas no Windows.'
        elif sched.get('exists') and sched.get('enabled'):
            sched_done = True
            sched_detail = f'Tarefa {task_name} ativa ({post_time}).'
        elif sched.get('exists'):
            sched_done = False
            sched_detail = f'Tarefa {task_name} está desativada ({post_time}).'
        else:
            sched_done = False
            sched_detail = f'Tarefa {task_name} ainda não registrada ({post_time}).'

        return [
            {'id': 'account', 'done': account_done, 'detail': account_detail},
            {'id': 'session', 'done': session_done, 'detail': session_detail},
            {'id': 'videos', 'done': videos_done, 'detail': videos_detail},
            {'id': 'schedule', 'done': sched_done, 'detail': sched_detail},
        ]

    def set_busy(self, busy: bool) -> None:
        for row_info in self.rows.values():
            row_info['button'].setEnabled(not busy)

    def apply_steps(self, steps: list[dict], *, busy: bool = False) -> str:
        done_count = sum(1 for s in steps if s['done'])
        subtitle = f'Configuração inicial pendente · {done_count} de {len(steps)} etapas concluídas'

        first_pending_seen = False
        for step in steps:
            row_info = self.rows[step['id']]
            done = bool(step['done'])
            is_next = (not done) and (not first_pending_seen)
            if not done:
                first_pending_seen = True

            row_info['detail'].setText(step['detail'])
            row_info['badge'].setVisible(done)
            btn: QPushButton = row_info['button']
            btn.setVisible(not done)
            btn.setEnabled(not busy)
            btn.setObjectName('PrimaryButton' if is_next else '')
            btn.style().unpolish(btn)
            btn.style().polish(btn)

            ind: QLabel = row_info['indicator']
            if done:
                ind.setText('✓')
                ind.setStyleSheet(
                    f'background-color: {PALETTE["success_bg"]}; color: {PALETTE["success"]}; '
                    f'border: 1px solid {PALETTE["success"]}; border-radius: 16px; font-weight: 700;'
                )
                row_info['row'].setStyleSheet('QWidget#Row { background-color: transparent; }')
            elif is_next:
                ind.setText(row_info['num'])
                ind.setStyleSheet(
                    f'background-color: {PALETTE["tint"]}; color: {PALETTE["primary"]}; '
                    f'border: 1px solid {PALETTE["primary"]}; border-radius: 16px; font-weight: 700;'
                )
                row_info['row'].setStyleSheet(f'QWidget#Row {{ background-color: {PALETTE["surface_alt"]}; }}')
            else:
                ind.setText(row_info['num'])
                ind.setStyleSheet(
                    f'background-color: {PALETTE["surface_alt"]}; color: {PALETTE["text_secondary"]}; '
                    f'border: 1px solid {PALETTE["border"]}; border-radius: 16px; font-weight: 600;'
                )
                row_info['row'].setStyleSheet('QWidget#Row { background-color: transparent; }')

        return subtitle
