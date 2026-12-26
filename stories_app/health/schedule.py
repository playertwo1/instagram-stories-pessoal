"""Verificação offline da tarefa agendada do Windows."""

from __future__ import annotations

from collections.abc import Callable

from ..sanitizer import sanitize_text
from .models import FAIL, OK, SKIP, WARN, CheckResult


def _schedule_check(
    inspector: Callable[[], dict],
    *,
    expected_post_time: str | None = None,
) -> CheckResult:
    lbl = "Tarefa agendada do Windows"
    try:
        from ..scheduler_info import inspect_windows_task

        info = (
            inspect_windows_task(expected_post_time=expected_post_time)
            if inspector is inspect_windows_task and expected_post_time
            else inspector()
        )
    except Exception as exc:  # noqa: BLE001  # leitura nunca derruba o diagnóstico
        return CheckResult(
            "schedule",
            lbl,
            WARN,
            sanitize_text(str(exc)),
            "Não consegui consultar o Agendador.",
        )
    if not info.get("supported", True):
        return CheckResult("schedule", lbl, SKIP, "Só existe no Windows.")
    if not info.get("exists"):
        return CheckResult(
            "schedule",
            lbl,
            FAIL,
            "",
            "Tarefa ainda não registrada. Clique em Ativar agendamento para publicar automaticamente todo dia.",
            action="register_task",
        )
    if not info.get("enabled", True):
        return CheckResult(
            "schedule",
            lbl,
            FAIL,
            "Existe, mas está desativada.",
            "Clique em Ativar agendamento para reativar a publicação diária.",
            action="register_task",
        )
    sched_time = info.get("scheduled_time")
    if bool(info.get("time_mismatch")) or (
        expected_post_time and sched_time and sched_time != expected_post_time
    ):
        msg = (
            f"Ativa às {sched_time}, diferente do horário configurado ({expected_post_time})."
            if sched_time and expected_post_time
            else "Ativa, mas o horário da tarefa difere do configurado."
        )
        return CheckResult(
            "schedule",
            lbl,
            WARN,
            msg,
            "Clique em Atualizar agendamento para sincronizar o horário no Windows.",
            action="register_task",
        )
    if info.get("timezone_mismatch"):
        return CheckResult(
            "schedule",
            lbl,
            WARN,
            "Ativa, mas o fuso do Windows difere do configurado.",
            "Ajuste o fuso do Windows ou confirme o horário da tarefa.",
        )
    last = info.get("last_result")
    if last not in (None, 0, 267011):  # 267011 = ainda não executou
        return CheckResult(
            "schedule",
            lbl,
            WARN,
            "Ativa, mas a última execução terminou com erro.",
            "Veja a aba Histórico para entender a última falha.",
            technical_detail=f"Código de saída do Agendador do Windows: {last} (consulte logs/)",
        )
    return CheckResult("schedule", lbl, OK, "Registrada e ativa.")
