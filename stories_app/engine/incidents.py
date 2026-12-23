"""Deduplicação de incidentes e notificações da bandeja."""

from __future__ import annotations

import sqlite3

from .runtime import Clock


class IncidentTracker:
    """Garante no máximo uma notificação por incidente (mesmo após reiniciar o aplicativo)."""

    def __init__(self, conn: sqlite3.Connection, clock: Clock | None = None) -> None:
        self.conn = conn
        self.clock = clock or Clock()

    def pending_notification(self, snapshot: dict) -> dict | None:
        """Retorna um único aviso seguro (sem nome de vídeo/conta) se houver incidente novo."""
        for incident in self._detect_incidents(snapshot):
            key = incident[0]
            row = self.conn.execute(
                "SELECT notified_at FROM ui_incidents WHERE incident_key=?", (key,)
            ).fetchone()
            if not (row and row["notified_at"]):
                return self._mark_notified(*incident)
        return None

    def _mark_notified(
        self, key: str, kind: str, title: str, body: str, target_tab: str
    ) -> dict:
        now_iso = self.clock.utc_now_iso()
        with self.conn:
            self.conn.execute(
                """INSERT INTO ui_incidents(incident_key, kind, first_seen_at, notified_at)
                   VALUES(?, ?, ?, ?)
                   ON CONFLICT(incident_key) DO UPDATE SET notified_at=excluded.notified_at""",
                (key, kind, now_iso, now_iso),
            )
        return {
            "incident_key": key,
            "kind": kind,
            "title": title,
            "body": body,
            "target_tab": target_tab,
        }

    def _detect_incidents(self, snapshot: dict) -> list[tuple[str, str, str, str, str]]:
        found = [
            i
            for i in (
                self._detect_incident(snapshot),
                self._detect_scheduled_result(snapshot),
            )
            if i
        ]
        return found

    @staticmethod
    def _unfiltered_attempt(snapshot: dict, key: str) -> dict | None:
        summary = snapshot.get("attempt_summary")
        if isinstance(summary, dict):
            attempt = summary.get(key)
            return attempt if isinstance(attempt, dict) else None
        items = (snapshot.get("history") or {}).get("items") or []
        return items[0] if items else None

    def _detect_scheduled_result(
        self, snapshot: dict
    ) -> tuple[str, str, str, str, str] | None:
        """Envio automático de hoje terminou: avisa uma vez (a tarefa roda sem janela)."""
        latest = self._unfiltered_attempt(snapshot, "today_scheduled")
        if not latest:
            return None
        today = self.clock.local_now().date().isoformat()
        if (
            latest.get("origin") != "scheduled"
            or (latest.get("effective_day") or latest.get("local_day")) != today
        ):
            return None
        hhmm = latest.get("observed_hhmm") or latest.get("started_hhmm") or ""
        when = f" às {hhmm}" if hhmm else ""
        if latest.get("status") == "posted":
            return (
                f"posted:{latest['id']}",
                "scheduled_posted",
                "Story publicado",
                f"O Story de hoje foi publicado{when}.",
                "history",
            )
        if latest.get("status") == "failed":
            return (
                f"failed:{latest['id']}",
                "scheduled_failed",
                "Envio automático falhou",
                f"O envio de hoje{when} não foi feito. Abra o Histórico para ver o motivo.",
                "history",
            )
        return None

    def _detect_incident(self, snapshot: dict) -> tuple[str, str, str, str, str] | None:
        block = snapshot.get("blocking_reason") or {}
        code = block.get("code")
        if code == "uncertain_attempt":
            attempt_id = block.get("attempt_id")
            return (
                f"uncertain:{attempt_id}",
                "uncertain_attempt",
                "Stories Pessoal",
                "Há uma tentativa aguardando sua verificação no aplicativo oficial.",
                "history",
            )
        if code == "empty_queue":
            cycle_id = (snapshot.get("cycle") or {}).get("id") or "none"
            return (
                f"empty_queue:{cycle_id}",
                "empty_queue",
                "Stories Pessoal",
                "A fila de vídeos está vazia. Adicione vídeos ou atualize o cache.",
                "queue",
            )
        # Verifica sessão expirada confirmada no último erro de tentativa
        latest = self._unfiltered_attempt(snapshot, "latest")
        if latest and latest.get("error_code") in (
            "session_expired",
            "two_factor_required",
            "challenge_required",
        ):
            return (
                f"session:{latest['id']}:{latest['error_code']}",
                "session_expired",
                "Stories Pessoal",
                "A sessão precisa de revisão antes do próximo envio.",
                "history",
            )
        return None
