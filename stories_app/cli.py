"""Interface de linha de comando (CLI) e comandos operacionais do Stories Pessoal."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import sqlite3
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC
from pathlib import Path
from typing import Any

from stories_app import health
from stories_app.core.config import RuntimeConfig
from stories_app.core.config import now_utc as _core_now_utc
from stories_app.core.media import media_validate as _core_media_validate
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
    count_active_videos,
    list_cycle_items,
    list_recent_attempts,
)
from stories_app.core.queries import (
    database as _core_database,
)
from stories_app.core.queries import (
    ensure_cycle as _core_ensure_cycle,
)
from stories_app.core.queries import (
    next_video as _core_next_video,
)
from stories_app.core.sync import (
    run_sync_sequence,
)
from stories_app.core.sync import (
    sync_files as _core_sync_files,
)
from stories_app.engine.runtime import (
    _loaded_stories_module,
    _resolve_config,
    _resolve_drive_sync_fn,
    _resolve_local_now_fn,
    _resolve_make_thumbnail_fn,
)

_DOCTOR_STATUS_TAGS: dict[str, str] = {
    health.OK: "[OK]    ",
    health.WARN: "[AVISO] ",
    health.FAIL: "[FALTA] ",
    health.SKIP: "[PULADO]",
}


def _resolve_runtime_config() -> RuntimeConfig:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None and hasattr(stories_mod, "current_runtime_config"):
        return stories_mod.current_runtime_config()
    return _resolve_config()


def _resolve_now_utc_fn() -> Callable[[], str]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None and hasattr(stories_mod, "now_utc"):
        return stories_mod.now_utc
    return _core_now_utc


def _resolve_database_fn(cfg: RuntimeConfig) -> Callable[..., sqlite3.Connection]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None and hasattr(stories_mod, "database"):
        return stories_mod.database
    return lambda path=None: _core_database(path=path, config=cfg)


def _resolve_sync_files_fn(cfg: RuntimeConfig) -> Callable[..., int]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None and hasattr(stories_mod, "sync_files"):
        return stories_mod.sync_files
    return lambda conn, folder=None: _core_sync_files(conn, folder=folder, config=cfg)


def _resolve_ensure_cycle_fn() -> Callable[[sqlite3.Connection], int | None]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None and hasattr(stories_mod, "ensure_cycle"):
        return stories_mod.ensure_cycle
    return _core_ensure_cycle


def _resolve_next_video_fn() -> Callable[[sqlite3.Connection, int], Any]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None and hasattr(stories_mod, "next_video"):
        return stories_mod.next_video
    return _core_next_video


def _resolve_claim_one_fn() -> Callable[..., Any]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None and hasattr(stories_mod, "claim_one"):
        return stories_mod.claim_one
    return _core_claim_one


def _resolve_media_validate_fn() -> Callable[[Path], list[str]]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None and hasattr(stories_mod, "media_validate"):
        return stories_mod.media_validate
    return _core_media_validate


def _resolve_auth_client_callable(cfg: RuntimeConfig) -> Callable[..., Any]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None and hasattr(stories_mod, "auth_client"):
        return stories_mod.auth_client
    return lambda *, interactive=False, code_provider=None: _core_auth_client(
        interactive=interactive, code_provider=code_provider, config=cfg
    )


def publish(conn: sqlite3.Connection, scheduled: bool, *, cl_factory=None) -> None:
    cfg = _resolve_runtime_config()
    local_now_fn = _resolve_local_now_fn()
    moment = local_now_fn()
    if scheduled:
        hour, minute = map(int, cfg.post_time.split(":"))
        if (moment.hour, moment.minute) < (hour, minute):
            print(f"Ainda não chegou o horário {cfg.post_time} ({cfg.timezone}).")
            return
    run_sync_sequence(
        conn,
        config=cfg,
        video_dir=cfg.video_dir,
        drive_sync_fn=_resolve_drive_sync_fn(cfg),
        sync_files_fn=_resolve_sync_files_fn(cfg),
        sanitize_errors=False,
        reraise=True,
    )
    start_day = moment.date().isoformat()
    start_utc = moment.astimezone(UTC).isoformat(timespec="seconds")
    claim = _resolve_claim_one_fn()(
        conn, start_day, scheduled=scheduled, started_at=start_utc
    )
    if claim is None:
        print("Sem publicação pendente hoje (ou rodada sem vídeos).")
        return
    attempt_id, item = claim
    source = cfg.video_dir / item["filename"]
    print(f"Tentativa {attempt_id}: ciclo {item['cycle_id']}, arquivo {source.name}")
    stories_mod = _loaded_stories_module()
    resolved_probe_fn = None
    resolved_sha256_fn = None
    if stories_mod is not None:
        if stories_mod.media_probe is not getattr(
            stories_mod, "_DEFAULT_MEDIA_PROBE", None
        ):
            resolved_probe_fn = stories_mod.media_probe
        if stories_mod.sha256_file is not getattr(
            stories_mod, "_DEFAULT_SHA256_FILE", None
        ):
            resolved_sha256_fn = stories_mod.sha256_file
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
        local_now_fn=local_now_fn,
        probe_fn=resolved_probe_fn,
        thumbnail_fn=_resolve_make_thumbnail_fn(cfg),
        sha256_fn=resolved_sha256_fn,
        cl_factory=cl_factory,
        auth_client_fn=_resolve_auth_client_callable(cfg),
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
    cfg = _resolve_runtime_config()
    with conn:
        cycle_id = _resolve_ensure_cycle_fn()(conn)
    total = count_active_videos(conn)
    print(
        f"Cache: {cfg.video_dir}\nVídeos únicos ativos: {total}\nFuso: {cfg.timezone} | Horário: {cfg.post_time}"
    )
    if cycle_id:
        rows = list_cycle_items(conn, cycle_id)
        print(f"Ciclo {cycle_id}:")
        for r in rows:
            print(f"  {r['position']:02d}  {r['status']:8s}  {r['filename']}")
    else:
        print("Sem vídeos; não há ciclo aberto.")
    rows = list_recent_attempts(conn, limit=5)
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
    cfg = _resolve_runtime_config()
    res = resolve_uncertain_attempt(
        conn,
        resolution,
        attempt_id=attempt_id,
        observed_local_day=observed_local_day,
        work_dir=cfg.work_dir,
        config=cfg,
        when_utc=_resolve_now_utc_fn()(),
    )
    if not res.found:
        print("Não há publicação incerta a resolver.")
        return
    if res.status == "posted":
        print("Marcado como publicado após sua verificação manual.")
    else:
        print("Marcado como não publicado; vídeo volta à fila.")


def media_check() -> bool:
    cfg = _resolve_runtime_config()
    files = (
        sorted(
            p
            for p in cfg.video_dir.iterdir()
            if p.is_file() and p.suffix.lower() == ".mp4"
        )
        if cfg.video_dir.is_dir()
        else []
    )
    if not files:
        print("Nenhum MP4 no cache. Execute sync.")
        return False
    validate_fn = _resolve_media_validate_fn()
    if len(files) == 1:
        results = [validate_fn(files[0])]
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(files))) as pool:
            results = list(pool.map(validate_fn, files))
    okay = True
    for path, issues in zip(files, results, strict=True):
        print(
            ("ERRO " if issues else "OK   ")
            + path.name
            + (": " + "; ".join(issues) if issues else "")
        )
        okay = okay and not issues
    return okay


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
    cfg = _resolve_runtime_config()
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
            env_path=cfg.root / ".env",
            video_dir=cfg.video_dir,
            state_dir=cfg.state_dir,
            session_path=cfg.session_path,
            db_path=cfg.db_path,
            which=shutil.which,
            schedule_inspector=None,
        ),
    ]
    for result in results:
        print(_format_doctor_result(result))
    print("Conta Google e Instagram exigem autorização humana; doctor NÃO as verifica.")
    return not any(result.status == health.FAIL for result in results)


def _build_parser() -> argparse.ArgumentParser:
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
    return parser


def main() -> None:
    parser = _build_parser()
    if getattr(sys, "frozen", False) and (
        len(sys.argv) == 1 or sys.argv[1] in ("--demo", "--minimized")
    ):
        # O .exe de bandeja abre o painel por padrão; aceita --demo/--minimized sem o subcomando.
        sys.argv.insert(1, "gui")
    args = parser.parse_args()
    stories_mod = _loaded_stories_module()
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
        doctor_fn = (
            stories_mod.doctor
            if stories_mod is not None and hasattr(stories_mod, "doctor")
            else doctor
        )
        if not doctor_fn():
            sys.exit(2)
        return
    cfg = _resolve_runtime_config()
    conn = _resolve_database_fn(cfg)()
    try:
        if args.command == "status":
            status_fn = (
                stories_mod.status
                if stories_mod is not None and hasattr(stories_mod, "status")
                else status
            )
            status_fn(conn)
        elif args.command == "media-check":
            media_check_fn = (
                stories_mod.media_check
                if stories_mod is not None and hasattr(stories_mod, "media_check")
                else media_check
            )
            if not media_check_fn():
                sys.exit(2)
        elif args.command == "preview":
            with conn:
                cycle_id = _resolve_ensure_cycle_fn()(conn)
            row = (
                _resolve_next_video_fn()(conn, cycle_id)
                if cycle_id is not None
                else None
            )
            print(
                "Próximo: " + str(row["filename"])
                if row
                else "Sem vídeo elegível. Faça sync primeiro."
            )
        elif args.command == "sync":
            from filelock import FileLock

            cfg = _resolve_runtime_config()
            with FileLock(str(cfg.state_dir / "process.lock"), timeout=0):
                res = run_sync_sequence(
                    conn,
                    config=cfg,
                    video_dir=cfg.video_dir,
                    drive_sync_fn=_resolve_drive_sync_fn(cfg),
                    sync_files_fn=_resolve_sync_files_fn(cfg),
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
            _resolve_auth_client_callable(cfg)(interactive=True)
            print("Login validado e sessão salva localmente.")
        elif args.command == "post":
            from filelock import FileLock

            publish_fn = (
                stories_mod.publish
                if stories_mod is not None and hasattr(stories_mod, "publish")
                else publish
            )
            with FileLock(str(cfg.state_dir / "process.lock"), timeout=0):
                publish_fn(conn, scheduled=args.scheduled)
        elif args.command == "resolve":
            resolve_fn = (
                stories_mod.resolve
                if stories_mod is not None and hasattr(stories_mod, "resolve")
                else resolve
            )
            resolve_fn(
                conn,
                "posted" if args.posted else "not-posted",
                attempt_id=args.id,
            )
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
