"""Faixa recolhível de configuração inicial (4 etapas) exibida acima da prévia."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from stories_app.ui.theme import PALETTE
from stories_app.ui.widgets import make_badge


class OnboardingChecklistWidget(QWidget):
    """Faixa recolhível de 4 passos exibida acima da prévia na aba Próximo."""

    configure_account_requested = Signal()
    login_requested = Signal()
    sync_requested = Signal()
    register_task_requested = Signal()
    toggled = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.steps: list[dict] = []
        self.strip_visible = False
        self.strip_collapsed = False
        self.account_done = False
        self.collapsible = False

        setup_outer = QVBoxLayout(self)
        setup_outer.setContentsMargins(0, 0, 0, 0)
        setup_outer.setSpacing(0)

        self.setup_card = QFrame()
        self.setup_card.setObjectName("Card")
        card_lay = QVBoxLayout(self.setup_card)
        card_lay.setContentsMargins(0, 0, 0, 0)
        card_lay.setSpacing(0)

        hdr = QWidget()
        hdr.setObjectName("Row")
        hdr_outer = QHBoxLayout(hdr)
        hdr_outer.setContentsMargins(20, 14, 20, 14)
        hdr_outer.setSpacing(12)

        hdr_lay = QVBoxLayout()
        hdr_lay.setSpacing(4)
        self.lbl_setup_title = QLabel("Prepare o envio diário")
        self.lbl_setup_title.setObjectName("SectionTitle")
        self.lbl_setup_subtitle = QLabel(
            "Conclua os passos abaixo para ativar a publicação automática no Windows."
        )
        self.lbl_setup_subtitle.setObjectName("Muted")
        self.lbl_setup_subtitle.setWordWrap(True)
        hdr_lay.addWidget(self.lbl_setup_title)
        hdr_lay.addWidget(self.lbl_setup_subtitle)
        hdr_outer.addLayout(hdr_lay, 1)

        self.btn_setup_toggle = QPushButton("Recolher")
        self.btn_setup_toggle.setAccessibleName(
            "Recolher ou expandir lista de configuração inicial"
        )
        self.btn_setup_toggle.setVisible(False)
        self.btn_setup_toggle.clicked.connect(self.toggle)
        hdr_outer.addWidget(self.btn_setup_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        card_lay.addWidget(hdr)

        self.setup_body = QWidget()
        self.setup_body.setObjectName("Row")
        body_lay = QVBoxLayout(self.setup_body)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(0)

        self.rows: dict[str, dict] = {}
        step_specs = (
            (
                "account",
                "1",
                "Conta e senha do Instagram",
                "Configurar conta",
                self.configure_account_requested.emit,
            ),
            (
                "session",
                "2",
                "Sessão do Instagram",
                "Entrar no Instagram",
                self.login_requested.emit,
            ),
            (
                "videos",
                "3",
                "Vídeos no cache",
                "Atualizar fila",
                self.sync_requested.emit,
            ),
            (
                "schedule",
                "4",
                "Agendamento diário no Windows",
                "Ativar agendamento",
                self.register_task_requested.emit,
            ),
        )
        for step_id, num, title_txt, btn_txt, handler in step_specs:
            line = QFrame()
            line.setObjectName("Hairline")
            body_lay.addWidget(line)

            row_w = QWidget()
            row_w.setObjectName("Row")
            rlay = QHBoxLayout(row_w)
            rlay.setContentsMargins(20, 12, 20, 12)
            rlay.setSpacing(14)

            indicator = QLabel(num)
            indicator.setAlignment(Qt.AlignmentFlag.AlignCenter)
            indicator.setFixedSize(32, 32)
            rlay.addWidget(indicator)

            text_col = QVBoxLayout()
            text_col.setSpacing(2)
            lbl_t = QLabel(title_txt)
            lbl_t.setStyleSheet("font-weight: 600;")
            lbl_d = QLabel("")
            lbl_d.setObjectName("Muted")
            lbl_d.setWordWrap(True)
            text_col.addWidget(lbl_t)
            text_col.addWidget(lbl_d)
            rlay.addLayout(text_col, 1)

            badge_done = make_badge(
                "Concluído", PALETTE["success"], PALETTE["success_bg"]
            )
            badge_done.setVisible(False)
            rlay.addWidget(badge_done)

            btn_action = QPushButton(btn_txt)
            btn_action.setMinimumHeight(36)
            btn_action.clicked.connect(lambda _=False, fn=handler: fn())
            rlay.addWidget(btn_action)

            body_lay.addWidget(row_w)
            self.rows[step_id] = {
                "row": row_w,
                "num": num,
                "indicator": indicator,
                "title": lbl_t,
                "detail": lbl_d,
                "badge": badge_done,
                "button": btn_action,
            }

        card_lay.addWidget(self.setup_body)
        self.setup_card.setVisible(False)
        setup_outer.addWidget(self.setup_card)

    @staticmethod
    def set_button_primary(btn: QPushButton, is_primary: bool) -> None:
        target = "PrimaryButton" if is_primary else ""
        if btn.objectName() != target:
            btn.setObjectName(target)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def is_expanded(self) -> bool:
        return self.strip_visible and not self.strip_collapsed

    def step_visible(self, step_id: str) -> bool:
        if not self.is_expanded():
            return False
        return any(s["id"] == step_id and not s["done"] for s in self.steps)

    def owns_primary(self) -> bool:
        return self.is_expanded() and any(not s["done"] for s in self.steps)

    def toggle(self) -> None:
        if not self.collapsible:
            return
        self.strip_collapsed = not self.strip_collapsed
        if self.steps:
            self.apply_steps(self.steps)
        self.toggled.emit()

    @staticmethod
    def compute_steps(snap: dict) -> list[dict]:
        setup = snap.get("setup_state") or {}
        username = str(setup.get("username") or "").strip()
        user_valid = bool(setup.get("user_valid"))
        pwd_ok = user_valid and bool(setup.get("has_password"))
        account_done = user_valid and pwd_ok
        if account_done:
            account_detail = f"@{username} · Senha guardada no cofre do Windows"
        elif user_valid:
            account_detail = f"@{username} · Guarde a senha no cofre do Windows."
        else:
            account_detail = (
                "Informe seu usuário e senha do Instagram para conectar a conta."
            )

        session_done = bool(snap.get("session_ready"))
        session_detail = (
            "Sessão validada neste computador."
            if session_done
            else "Valide o login com suporte a código 2FA direto no aplicativo."
        )

        cand = snap.get("next_candidate")
        mp4_count = int(setup.get("mp4_count") or 0)
        videos_done = cand is not None or mp4_count > 0
        if videos_done:
            videos_detail = f"{max(1, mp4_count)} vídeo(s) MP4 no cache local."
        else:
            videos_detail = "Nenhum vídeo MP4 no cache local ainda."

        sched = snap.get("schedule") or {}
        post_time = str(setup.get("post_time") or "09:00")
        if not sched.get("supported", True):
            sched_done = True
            sched_detail = "Agendamento automático disponível apenas no Windows."
        elif (
            sched.get("exists") and sched.get("enabled") and sched.get("time_mismatch")
        ):
            sched_done = False
            sched_time = sched.get("scheduled_time")
            if sched_time:
                sched_detail = f"Agendamento do Windows está às {sched_time}, diferente de {post_time}."
            else:
                sched_detail = (
                    f"Horário da tarefa do Windows difere do configurado ({post_time})."
                )
        elif sched.get("exists") and sched.get("enabled"):
            sched_done = True
            sched_detail = f"Agendamento diário ativo ({post_time})."
        elif sched.get("exists"):
            sched_done = False
            sched_detail = f"Agendamento diário está desativado ({post_time})."
        else:
            sched_done = False
            sched_detail = f"Agendamento diário ainda não registrado ({post_time})."

        return [
            {"id": "account", "done": account_done, "detail": account_detail},
            {"id": "session", "done": session_done, "detail": session_detail},
            {"id": "videos", "done": videos_done, "detail": videos_detail},
            {"id": "schedule", "done": sched_done, "detail": sched_detail},
        ]

    def set_busy(self, busy: bool) -> None:
        for step_id, row_info in self.rows.items():
            row_info["button"].setEnabled(
                (not busy) and (step_id != "session" or self.account_done)
            )

    def update_from_snapshot(
        self, snap: dict, *, is_demo: bool, busy: bool = False
    ) -> str | None:
        if is_demo:
            self.steps = []
            self.strip_visible = False
            self.strip_collapsed = False
            self.collapsible = False
            self.account_done = False
            self.setup_card.setVisible(False)
            return None

        steps = self.compute_steps(snap)
        self.steps = steps
        incomplete_steps = any(not s["done"] for s in steps)
        self.strip_visible = incomplete_steps
        if incomplete_steps:
            self.setup_card.setVisible(True)
            return self.apply_steps(steps, busy=busy)

        self.strip_collapsed = False
        self.collapsible = False
        self.account_done = any(s["id"] == "account" and s["done"] for s in steps)
        self.setup_card.setVisible(False)
        return None

    def apply_steps(self, steps: list[dict], *, busy: bool = False) -> str | None:
        done_count = sum(1 for s in steps if s["done"])
        account_done = any(s["id"] == "account" and s["done"] for s in steps)
        self.account_done = account_done

        required_pending = any(not s["done"] for s in steps if s["id"] != "schedule")
        self.collapsible = not required_pending
        if not self.collapsible:
            self.strip_collapsed = False

        self.btn_setup_toggle.setVisible(self.collapsible)
        self.btn_setup_toggle.setText(
            "Mostrar passos" if self.strip_collapsed else "Recolher"
        )
        self.setup_body.setVisible(not self.strip_collapsed)
        if self.strip_collapsed:
            self.lbl_setup_subtitle.setText(
                f"{done_count} de {len(steps)} etapas concluídas · Agendamento diário opcional pendente."
            )
        else:
            self.lbl_setup_subtitle.setText(
                "Conclua os passos abaixo para ativar a publicação automática no Windows."
            )

        subtitle = (
            f"Configuração inicial pendente · {done_count} de {len(steps)} etapas concluídas"
            if (not busy and not self.strip_collapsed)
            else None
        )

        first_pending_seen = False
        for step in steps:
            row_info = self.rows[step["id"]]
            done = bool(step["done"])
            is_next = (not done) and (not first_pending_seen)
            if not done:
                first_pending_seen = True

            detail_txt = step["detail"]
            if step["id"] == "session" and not done and not account_done:
                detail_txt = "Salve usuário e senha na etapa 1 para liberar o login."
            row_info["detail"].setText(detail_txt)
            row_info["badge"].setVisible(done)
            btn: QPushButton = row_info["button"]
            btn.setVisible(not done)
            step_enabled = (not busy) and (step["id"] != "session" or account_done)
            btn.setEnabled(step_enabled)
            self.set_button_primary(btn, is_next)

            ind: QLabel = row_info["indicator"]
            if done:
                ind.setText("✓")
                ind.setStyleSheet(
                    f"background-color: {PALETTE['success_bg']}; color: {PALETTE['success']}; "
                    f"border: 1px solid {PALETTE['success']}; border-radius: 16px; font-weight: 700;"
                )
                row_info["row"].setStyleSheet(
                    "QWidget#Row { background-color: transparent; }"
                )
            elif is_next:
                ind.setText(row_info["num"])
                ind.setStyleSheet(
                    f"background-color: {PALETTE['tint']}; color: {PALETTE['primary']}; "
                    f"border: 1px solid {PALETTE['primary']}; border-radius: 16px; font-weight: 700;"
                )
                row_info["row"].setStyleSheet(
                    f"QWidget#Row {{ background-color: {PALETTE['surface_alt']}; }}"
                )
            else:
                ind.setText(row_info["num"])
                ind.setStyleSheet(
                    f"background-color: {PALETTE['surface_alt']}; color: {PALETTE['text_secondary']}; "
                    f"border: 1px solid {PALETTE['border']}; border-radius: 16px; font-weight: 600;"
                )
                row_info["row"].setStyleSheet(
                    "QWidget#Row { background-color: transparent; }"
                )

        return subtitle
