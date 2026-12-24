#!/usr/bin/env python3
"""Fila circular de vídeos para Stories de Instagram pessoal (API NÃO oficial).

Executar a partir de cron ou Agendador de Tarefas:
    python stories.py post --scheduled

Não tenta contornar desafios, limites, 2FA ou verificações de segurança.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stories_app import health
from stories_app.core.config import (
    RuntimeConfig,
    build_runtime_config,
    runtime_config_from_stories,
    set_runtime_config,
)
from stories_app.core.config import (
    current_profile_name as _core_current_profile_name,
)
from stories_app.core.config import (
    local_now as _core_local_now,
)
from stories_app.core.config import (
    now_utc as _core_now_utc,
)
from stories_app.core.media import (
    MEDIA_ASPECT_TOLERANCE as MEDIA_ASPECT_TOLERANCE,
)
from stories_app.core.media import (
    MEDIA_MAX_DURATION_SECONDS as MEDIA_MAX_DURATION_SECONDS,
)
from stories_app.core.media import (
    MEDIA_MAX_SIZE_BYTES as MEDIA_MAX_SIZE_BYTES,
)
from stories_app.core.media import (
    MEDIA_MIN_DURATION_SECONDS as MEDIA_MIN_DURATION_SECONDS,
)
from stories_app.core.media import (
    MEDIA_REQUIRED_CODEC as MEDIA_REQUIRED_CODEC,
)
from stories_app.core.media import (
    MEDIA_TARGET_ASPECT_RATIO as MEDIA_TARGET_ASPECT_RATIO,
)
from stories_app.core.media import (
    MediaProbeMetadata as MediaProbeMetadata,
)
from stories_app.core.media import (
    make_thumbnail as _core_make_thumbnail,
)
from stories_app.core.media import (
    media_probe as _core_media_probe,
)
from stories_app.core.media import (
    media_validate as _core_media_validate,
)
from stories_app.core.media import (
    parse_and_validate_media_probe as _core_parse_and_validate_media_probe,
)
from stories_app.core.media import (
    video_display_dimensions as _core_video_display_dimensions,
)
from stories_app.core.publish import (
    auth_client as _core_auth_client,
)
from stories_app.core.publish import (
    execute_staged_publish,
    resolve_uncertain_attempt,
)
from stories_app.core.queries import (
    claim_one as _core_claim_one,
)
from stories_app.core.queries import (
    current_cycle as _core_current_cycle,
)
from stories_app.core.queries import (
    database as _core_database,
)
from stories_app.core.queries import (
    ensure_cycle as _core_ensure_cycle,
)
from stories_app.core.queries import (
    finish_cycle_if_done as _core_finish_cycle_if_done,
)
from stories_app.core.queries import (
    get_pause_until as _core_get_pause_until,
)
from stories_app.core.queries import (
    mark_result as _core_mark_result,
)
from stories_app.core.queries import (
    next_video as _core_next_video,
)
from stories_app.core.queries import (
    sha256_file as _core_sha256_file,
)
from stories_app.core.queries import (
    utc_to_local_day as _core_utc_to_local_day,
)
from stories_app.core.sync import (
    record_sync_status as _core_record_sync_status,
)
from stories_app.core.sync import (
    run_sync_sequence,
)
from stories_app.core.sync import (
    sync_drive as _core_sync_drive,
)
from stories_app.core.sync import (
    sync_files as _core_sync_files,
)

# A bandeja abre no login com o PATH da sessão; ferramentas instaladas depois (winget) ficariam invisíveis.
from stories_app.tools import hide_child_consoles as _hide_child_consoles
from stories_app.tools import refresh_path as _refresh_tools_path

ROOT = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
_INITIAL_CONFIG = set_runtime_config(
    build_runtime_config(root=ROOT, load_dotenv_file=True)
)

_refresh_tools_path(ROOT)
_hide_child_consoles()

# Diretório fixo: rclone sync apaga arquivos do DESTINO ausentes no Drive.
# Nunca apontar o cache para uma pasta pessoal!
VIDEO_DIR = _INITIAL_CONFIG.video_dir
STATE_DIR = _INITIAL_CONFIG.state_dir
WORK_DIR = _INITIAL_CONFIG.work_dir
DRIVE_ENABLED = _INITIAL_CONFIG.drive_enabled
DRIVE_REMOTE = _INITIAL_CONFIG.drive_remote
DB_PATH = _INITIAL_CONFIG.db_path
SESSION_PATH = _INITIAL_CONFIG.session_path
THUMB_PATH = _INITIAL_CONFIG.thumb_path
TIMEZONE = _INITIAL_CONFIG.timezone
POST_TIME = _INITIAL_CONFIG.post_time


def current_runtime_config() -> RuntimeConfig:
    """Constrói RuntimeConfig refletindo atributos atuais do módulo (inclui patches de testes)."""
    return runtime_config_from_stories(sys.modules[__name__])


def now_utc() -> str:
    return _core_now_utc()


def local_now() -> datetime:
    return _core_local_now(TIMEZONE)


def utc_to_local_day(iso_utc: str, tz_name: str | None = None) -> str:
    return _core_utc_to_local_day(iso_utc, tz_name or TIMEZONE)


def current_profile_name() -> str:
    return _core_current_profile_name()


def sha256_file(path: Path) -> str:
    return _core_sha256_file(path)


_DEFAULT_SHA256_FILE = sha256_file


def database(path: Path | None = None) -> sqlite3.Connection:
    return _core_database(path=path, config=current_runtime_config())


def current_cycle(conn: sqlite3.Connection) -> int | None:
    return _core_current_cycle(conn)


def finish_cycle_if_done(conn: sqlite3.Connection, cycle_id: int) -> None:
    _core_finish_cycle_if_done(conn, cycle_id)


def sync_drive() -> None:
    """Somente Google Drive -> cache reservado. Nunca grava no Drive."""
    _core_sync_drive(current_runtime_config())


def sync_files(conn: sqlite3.Connection, folder: Path | None = None) -> int:
    """Inventaria arquivos MP4 e mantém o ciclo atual congelado."""
    return _core_sync_files(
        conn, folder=folder, config=current_runtime_config(), sha256_fn=sha256_file
    )


def ensure_cycle(conn: sqlite3.Connection) -> int | None:
    return _core_ensure_cycle(conn)


def next_video(conn: sqlite3.Connection, cycle_id: int):
    return _core_next_video(conn, cycle_id)


def get_pause_until(conn: sqlite3.Connection, profile: str | None = None) -> str | None:
    return _core_get_pause_until(conn, profile=profile)


def claim_one(
    conn: sqlite3.Connection,
    day: str,
    scheduled: bool = False,
    *,
    origin: str | None = None,
    started_at: str | None = None,
    profile: str | None = None,
    allow_during_pause: bool = False,
    framed_copy_sha256: str | None = None,
    framing_mode: str | None = None,
):
    return _core_claim_one(
        conn,
        day,
        scheduled=scheduled,
        origin=origin,
        started_at=started_at,
        profile=profile,
        allow_during_pause=allow_during_pause,
        framed_copy_sha256=framed_copy_sha256,
        framing_mode=framing_mode,
    )


def mark_result(
    conn: sqlite3.Connection,
    attempt_id: int,
    status: str,
    story_pk: str | None = None,
    error: str | None = None,
    *,
    observed_at: str | None = None,
    observed_local_day: str | None = None,
    plausible_end_day: str | None = None,
    finished_at: str | None = None,
    resolved_at: str | None = None,
    resolution_note: str | None = None,
) -> None:
    _core_mark_result(
        conn,
        attempt_id,
        status,
        story_pk=story_pk,
        error=error,
        observed_at=observed_at,
        observed_local_day=observed_local_day,
        plausible_end_day=plausible_end_day,
        finished_at=finished_at,
        resolved_at=resolved_at,
        resolution_note=resolution_note,
        timezone_name=TIMEZONE,
    )


def auth_client(*, interactive: bool = False, code_provider=None):
    return _core_auth_client(
        interactive=interactive,
        code_provider=code_provider,
        config=current_runtime_config(),
    )


def make_thumbnail(
    path: Path,
    output_path: Path | None = None,
    *,
    cancel_event: Any | None = None,
) -> Path:
    return _core_make_thumbnail(
        path,
        output_path=output_path,
        config=current_runtime_config(),
        cancel_event=cancel_event,
    )


def record_sync_status(
    conn: sqlite3.Connection,
    success: bool,
    error: str | None = None,
    *,
    when_utc: str | None = None,
) -> None:
    _core_record_sync_status(conn, success, error=error, when_utc=when_utc)


def publish(conn: sqlite3.Connection, scheduled: bool, *, cl_factory=None) -> None:
    cfg = current_runtime_config()
    moment = local_now()
    if scheduled:
        hour, minute = map(int, cfg.post_time.split(":"))
        if (moment.hour, moment.minute) < (hour, minute):
            print(f"Ainda não chegou o horário {cfg.post_time} ({cfg.timezone}).")
            return
    run_sync_sequence(
        conn,
        config=cfg,
        video_dir=cfg.video_dir,
        drive_sync_fn=sync_drive,
        sync_files_fn=sync_files,
        sanitize_errors=False,
        reraise=True,
    )
    start_day = moment.date().isoformat()
    start_utc = moment.astimezone(UTC).isoformat(timespec="seconds")
    claim = claim_one(conn, start_day, scheduled=scheduled, started_at=start_utc)
    if claim is None:
        print("Sem publicação pendente hoje (ou rodada sem vídeos).")
        return
    attempt_id, item = claim
    source = cfg.video_dir / item["filename"]
    print(f"Tentativa {attempt_id}: ciclo {item['cycle_id']}, arquivo {source.name}")
    resolved_probe_fn = None if media_probe is _DEFAULT_MEDIA_PROBE else media_probe
    resolved_sha256_fn = None if sha256_file is _DEFAULT_SHA256_FILE else sha256_file
    result = execute_staged_publish(
        conn,
        attempt_id=attempt_id,
        upload_source=source,
        expected_sha256=item["sha256"],
        start_local_day=start_day,
        filename=item["filename"],
        cycle_id=item["cycle_id"],
        config=cfg,
        work_dir=cfg.work_dir,
        local_now_fn=local_now,
        probe_fn=resolved_probe_fn,
        thumbnail_fn=make_thumbnail,
        sha256_fn=resolved_sha256_fn,
        cl_factory=cl_factory,
        auth_client_fn=auth_client,
    )
    if result.ok:
        print(
            f"PUBLICADO: {source.name} | Story ID {result.story_pk} | ciclo {item['cycle_id']}"
        )
    elif result.status == "failed":
        print(
            f"PREPARAÇÃO/LOGIN FALHOU: {result.raw_error or result.error_message}. Nenhum upload iniciado.",
            file=sys.stderr,
        )
    else:
        print(
            "RESULTADO INCERTO: confira o Story no aplicativo e execute resolve.",
            file=sys.stderr,
        )
        print(result.raw_error or result.error_message, file=sys.stderr)


def status(conn: sqlite3.Connection) -> None:
    # Exibe o cache atual sem depender de rede; 'sync' atualiza o cache.
    with conn:
        cycle_id = ensure_cycle(conn)
    total = conn.execute("SELECT count(*) AS n FROM videos WHERE active=1").fetchone()[
        "n"
    ]
    print(
        f"Cache: {VIDEO_DIR}\nVídeos únicos ativos: {total}\nFuso: {TIMEZONE} | Horário: {POST_TIME}"
    )
    if cycle_id:
        rows = conn.execute(
            """SELECT ci.position, ci.status, v.filename
               FROM cycle_items ci JOIN videos v ON v.id=ci.video_id
               WHERE ci.cycle_id=? ORDER BY ci.position""",
            (cycle_id,),
        ).fetchall()
        print(f"Ciclo {cycle_id}:")
        for r in rows:
            print(f"  {r['position']:02d}  {r['status']:8s}  {r['filename']}")
    else:
        print("Sem vídeos; não há ciclo aberto.")
    rows = conn.execute(
        """SELECT a.id, a.local_day, a.status, v.filename, a.story_pk
           FROM attempts a JOIN videos v ON v.id=a.video_id
           ORDER BY a.id DESC LIMIT 5"""
    ).fetchall()
    if rows:
        print("Últimas tentativas:")
        for r in rows:
            print(
                f"  #{r['id']} {r['local_day']} {r['status']}: {r['filename']} {r['story_pk'] or ''}"
            )


def resolve(
    conn: sqlite3.Connection,
    resolution: str,
    *,
    attempt_id: int | None = None,
    observed_local_day: str | None = None,
) -> None:
    cfg = current_runtime_config()
    res = resolve_uncertain_attempt(
        conn,
        resolution,
        attempt_id=attempt_id,
        observed_local_day=observed_local_day,
        work_dir=cfg.work_dir,
        config=cfg,
        when_utc=now_utc(),
    )
    if not res.found:
        print("Não há publicação incerta a resolver.")
        return
    if res.status == "posted":
        print("Marcado como publicado após sua verificação manual.")
    else:
        print("Marcado como não publicado; vídeo volta à fila.")


def video_display_dimensions(video_stream: dict) -> tuple[int, int, int]:
    return _core_video_display_dimensions(video_stream)


def media_probe(path: Path) -> dict:
    return _core_media_probe(path)


_DEFAULT_MEDIA_PROBE = media_probe


def parse_and_validate_media_probe(
    path: Path,
    data: dict[str, Any],
) -> tuple[MediaProbeMetadata, list[str]]:
    """Extrai metadados do ffprobe e aplica os critérios conservadores do projeto."""
    return _core_parse_and_validate_media_probe(path, data)


def media_validate(
    path: Path, *, probe_data: dict[str, Any] | None = None
) -> list[str]:
    """Critérios conservadores do projeto, não limites garantidos da plataforma."""
    return _core_media_validate(path, probe_data=probe_data, probe_fn=media_probe)


def media_check() -> bool:
    files = (
        sorted(
            p for p in VIDEO_DIR.iterdir() if p.is_file() and p.suffix.lower() == ".mp4"
        )
        if VIDEO_DIR.is_dir()
        else []
    )
    if not files:
        print("Nenhum MP4 no cache. Execute sync.")
        return False
    if len(files) == 1:
        results = [media_validate(files[0])]
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(files))) as pool:
            results = list(pool.map(media_validate, files))
    okay = True
    for path, issues in zip(files, results, strict=True):
        print(
            ("ERRO " if issues else "OK   ")
            + path.name
            + (": " + "; ".join(issues) if issues else "")
        )
        okay = okay and not issues
    return okay


_DOCTOR_STATUS_TAGS: dict[str, str] = {
    health.OK: "[OK]    ",
    health.WARN: "[AVISO] ",
    health.FAIL: "[FALTA] ",
    health.SKIP: "[PULADO]",
}


def _format_doctor_result(result: health.CheckResult) -> str:
    tag = _DOCTOR_STATUS_TAGS.get(result.status, f"[{result.status.upper()}]")
    if result.status in (health.OK, health.SKIP):
        extra = result.detail
    elif result.detail and result.fix:
        extra = f"{result.detail} — {result.fix}"
    else:
        extra = result.detail or result.fix
    suffix = f": {extra}" if extra else ""
    return f"  {tag} {result.label}{suffix}"


def doctor() -> bool:
    print("DIAGNÓSTICO LOCAL (não realiza publicações nem autenticação):")
    results = [
        health.CheckResult(
            "os_windows",
            "Windows (necessário para o ambiente de produção)",
            health.OK if os.name == "nt" else health.FAIL,
            "Windows detectado."
            if os.name == "nt"
            else "Sistema operacional atual não é Windows.",
        ),
        *health.run_offline_checks(
            env_path=ROOT / ".env",
            video_dir=VIDEO_DIR,
            state_dir=STATE_DIR,
            session_path=SESSION_PATH,
            db_path=DB_PATH,
            which=shutil.which,
            schedule_inspector=None,
        ),
    ]
    for result in results:
        print(_format_doctor_result(result))
    print("Conta Google e Instagram exigem autorização humana; doctor NÃO as verifica.")
    return not any(result.status == health.FAIL for result in results)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Stories em ciclo para conta pessoal do Instagram."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser(
        "status", help="Mostra o cache, a fila e as últimas tentativas (offline)."
    )
    sub.add_parser(
        "sync", help="Sincroniza o Google Drive e atualiza o inventário (sem postar)."
    )
    sub.add_parser(
        "set-password", help="Armazena senha no Gerenciador de Credenciais do Windows."
    )
    sub.add_parser("login", help="Testa autenticação e armazena a sessão local.")
    sub.add_parser(
        "doctor", help="Auditoria local de configuração, sem login/publicação."
    )
    sub.add_parser("preview", help="Exibe próximo vídeo da rodada, sem publicar.")
    sub.add_parser(
        "media-check", help="Valida mídias MP4 locais com ffprobe (sem publicar)."
    )
    p = sub.add_parser("post", help="Publica um único Story (manual ou agendado).")
    p.add_argument(
        "--scheduled",
        action="store_true",
        help="Só publica após POST_TIME e tenta no máximo uma vez por dia.",
    )
    r = sub.add_parser(
        "resolve",
        help="Resolve tentativa cujo resultado é incerto, após conferir no aplicativo.",
    )
    r.add_argument(
        "--id", type=int, default=None, help="ID específico da tentativa incerta."
    )
    group = r.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--posted", action="store_true", help="Confirme que o Story apareceu na conta."
    )
    group.add_argument(
        "--not-posted", action="store_true", help="Confirme que o Story NÃO apareceu."
    )
    d = sub.add_parser(
        "dashboard",
        help="Consulta estruturada e somente leitura para o painel (sem efeitos colaterais).",
    )
    d.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emite JSON versionado do painel.",
    )
    d.add_argument("--page", type=int, default=1)
    d.add_argument("--page-size", type=int, default=20)
    d.add_argument("--status", default=None)
    d.add_argument("--date", default=None)
    pa = sub.add_parser(
        "pause", help="Pausa publicações agendadas até uma data (YYYY-MM-DD)."
    )
    pa.add_argument(
        "--until",
        required=True,
        help="Data de retorno (início do dia selecionado em Brasília).",
    )
    sub.add_parser(
        "resume", help="Retoma agendamento pausado (não publica imediatamente)."
    )
    g = sub.add_parser(
        "gui", help="Abre o painel e ícone na bandeja do Windows (requer PySide6)."
    )
    g.add_argument(
        "--minimized", action="store_true", help="Inicia minimizado na bandeja."
    )
    g.add_argument(
        "--demo",
        action="store_true",
        help="Abre o painel com dados fictícios isolados (sem conta ou mídia real).",
    )
    if getattr(sys, "frozen", False) and (
        len(sys.argv) == 1 or sys.argv[1] in ("--demo", "--minimized")
    ):
        # O .exe de bandeja abre o painel por padrão; aceita --demo/--minimized sem o subcomando.
        sys.argv.insert(1, "gui")
    args = parser.parse_args()
    if args.command == "gui":
        try:
            from stories_app.ui.app import run_gui
        except ImportError as exc:
            print(
                f"Interface indisponível (PySide6 opcional não instalado): {exc}",
                file=sys.stderr,
            )
            sys.exit(2)
        sys.exit(run_gui(minimized=args.minimized, demo=args.demo))
    if args.command == "doctor":
        if not doctor():
            sys.exit(2)
        return
    conn = database()
    try:
        if args.command == "status":
            status(conn)
        elif args.command == "media-check":
            if not media_check():
                sys.exit(2)
        elif args.command == "preview":
            with conn:
                cycle_id = ensure_cycle(conn)
            row = next_video(conn, cycle_id) if cycle_id is not None else None
            print(
                "Próximo: " + str(row["filename"])
                if row
                else "Sem vídeo elegível. Faça sync primeiro."
            )
        elif args.command == "sync":
            from filelock import FileLock

            cfg = current_runtime_config()
            with FileLock(str(cfg.state_dir / "process.lock"), timeout=0):
                res = run_sync_sequence(
                    conn,
                    config=cfg,
                    video_dir=cfg.video_dir,
                    drive_sync_fn=sync_drive,
                    sync_files_fn=sync_files,
                    sanitize_errors=False,
                    reraise=True,
                )
            print(f"Sincronização concluída: {res.count} arquivos MP4 no cache.")
        elif args.command == "set-password":
            username = os.getenv("IG_USERNAME", "").strip()
            if not username:
                raise RuntimeError("Informe IG_USERNAME no .env primeiro.")
            import keyring

            password = getpass.getpass("Senha da sua conta (nao sera exibida): ")
            if not password:
                raise RuntimeError("Senha vazia.")
            keyring.set_password("InstagramStoriesPessoal", username, password)
            print("Senha salva no Gerenciador de Credenciais do usuario atual.")
        elif args.command == "login":
            auth_client(interactive=True)
            print("Login validado e sessão salva localmente.")
        elif args.command == "post":
            from filelock import FileLock

            with FileLock(str(STATE_DIR / "process.lock"), timeout=0):
                publish(conn, scheduled=args.scheduled)
        elif args.command == "resolve":
            resolve(conn, "posted" if args.posted else "not-posted", attempt_id=args.id)
        elif args.command == "dashboard":
            from stories_app.engine import get_dashboard_snapshot

            snap = get_dashboard_snapshot(
                conn,
                page=args.page,
                page_size=args.page_size,
                status_filter=args.status,
                date_filter=args.date,
            )
            if args.as_json:
                print(json.dumps(snap, ensure_ascii=False, indent=2))
            else:
                print(
                    f"Estado: {snap['tray_label']} | Rodada: {snap['cycle']['id'] if snap['cycle'] else 'não definida'}"
                )
        elif args.command == "pause":
            from stories_app.engine import set_pause_until

            pause_res = set_pause_until(conn, args.until)
            print(
                f"Pausado até {pause_res['pause_until_day']}. Próximo disparo previsto: {pause_res['next_eligible_local']}."
            )
        elif args.command == "resume":
            from stories_app.engine import clear_pause

            clear_pause(conn)
            print("Agendamento retomado (nenhum vídeo publicado pela retomada).")
    except Exception as exc:  # noqa: BLE001  # boundary: CLI top-level error handler
        print(f"ERRO: {exc}", file=sys.stderr)
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
