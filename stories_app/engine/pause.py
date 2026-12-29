"""Agendamento de pausa e cálculo da próxima execução prevista."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ..core.config import RuntimeConfig, current_profile_name
from ..core.queries import get_pause_until
from .runtime import Clock, _resolve_config


def compute_next_scheduled_run(
    now_local: datetime,
    post_time: str,
    *,
    pause_until_day: str | None = None,
    today_posted: bool = False,
    timezone_name: str | None = None,
) -> datetime:
    """Calcula a próxima execução prevista em horário local (sem inventar se bloqueado)."""
    hour, minute = map(int, post_time.split(":"))
    candidate_date = now_local.date()
    if today_posted or (now_local.hour, now_local.minute) >= (hour, minute):
        candidate_date = candidate_date + timedelta(days=1)
    if pause_until_day:
        resume_d = date.fromisoformat(pause_until_day)
        candidate_date = max(candidate_date, resume_d)
    tz = timezone_name or _resolve_config().timezone
    return datetime.combine(candidate_date, time(hour, minute), tzinfo=ZoneInfo(tz))


def get_pause_state(
    conn: sqlite3.Connection,
    *,
    profile: str | None = None,
    clock: Clock | None = None,
    post_time: str | None = None,
    config: RuntimeConfig | None = None,
    _pause_row_out: list[sqlite3.Row | None] | None = None,
) -> dict:
    cfg = _resolve_config(config)
    clk = clock or Clock()
    now_loc = clk.local_now()
    today = now_loc.date().isoformat()
    prof = profile or current_profile_name()
    if _pause_row_out is not None:
        pause_row = conn.execute(
            "SELECT pause_until_day, updated_at FROM profile_settings WHERE profile = ?",
            (prof,),
        ).fetchone()
        _pause_row_out.append(pause_row)
        pause_until_day = (
            pause_row["pause_until_day"] if pause_row is not None else None
        )
    else:
        pause_until_day = get_pause_until(conn, profile=prof)
    active = bool(pause_until_day and today < pause_until_day)
    pt = post_time or cfg.post_time
    next_dt = compute_next_scheduled_run(
        now_loc,
        pt,
        pause_until_day=pause_until_day if active else None,
        timezone_name=cfg.timezone,
    )
    display = None
    if pause_until_day:
        try:
            display = date.fromisoformat(pause_until_day).strftime("%d/%m")
        except ValueError:
            display = pause_until_day
    return {
        "profile": prof,
        "active": active,
        "pause_until_day": pause_until_day if active else None,
        "pause_until_display": display if active else None,
        "next_eligible_local": next_dt.strftime("%d/%m às %H:%M"),
        "next_eligible_iso": next_dt.isoformat(),
    }


def set_pause_until(
    conn: sqlite3.Connection,
    pause_until_day: str,
    *,
    profile: str | None = None,
    clock: Clock | None = None,
    config: RuntimeConfig | None = None,
) -> dict:
    """Grava pausa durável no SQLite até o início do dia selecionado em Brasília."""
    target_date = date.fromisoformat(pause_until_day)
    clk = clock or Clock()
    now_loc = clk.local_now()
    if target_date <= now_loc.date():
        raise ValueError("Escolha uma data futura para pausar o agendamento.")
    prof = profile or current_profile_name()
    with conn:
        conn.execute(
            """INSERT INTO profile_settings(profile, pause_until_day, updated_at)
               VALUES(?, ?, ?)
               ON CONFLICT(profile) DO UPDATE SET
                 pause_until_day=excluded.pause_until_day,
                 updated_at=excluded.updated_at""",
            (prof, target_date.isoformat(), clk.utc_now_iso()),
        )
    return get_pause_state(conn, profile=prof, clock=clk, config=config)


def clear_pause(
    conn: sqlite3.Connection,
    *,
    profile: str | None = None,
    clock: Clock | None = None,
    config: RuntimeConfig | None = None,
) -> dict:
    """Remove a pausa sem publicar automaticamente."""
    clk = clock or Clock()
    prof = profile or current_profile_name()
    with conn:
        conn.execute(
            """INSERT INTO profile_settings(profile, pause_until_day, updated_at)
               VALUES(?, NULL, ?)
               ON CONFLICT(profile) DO UPDATE SET
                 pause_until_day=NULL,
                 updated_at=excluded.updated_at""",
            (prof, clk.utc_now_iso()),
        )
    return get_pause_state(conn, profile=prof, clock=clk, config=config)
