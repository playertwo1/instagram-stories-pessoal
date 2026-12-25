"""Testes de saúde offline (sem tocar em rede, conta ou mídia)."""

from __future__ import annotations

import shutil
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path

from .. import settings_store as ss
from ..sanitizer import sanitize_text
from . import models as _hm
from .models import _TOOL_LABELS, FAIL, OK, SKIP, WARN, CheckResult, _r


def _resolve_db_check() -> Callable[..., CheckResult]:
    pkg = sys.modules.get("stories_app.health")
    fn = getattr(pkg, "_db_check", None) if pkg is not None else None
    return fn if callable(fn) else _db_check


def _check_settings(
    env_path: Path, settings: dict[str, str], errors: dict[str, str]
) -> list[CheckResult]:
    res: list[CheckResult] = [
        _r(
            "env",
            "Configuração salva",
            env_path.is_file(),
            "Encontrada.",
            "Abra a aba Configuração, preencha e salve.",
            tab="config",
        )
    ]
    field_specs = (
        (
            "IG_USERNAME",
            "Usuário do Instagram",
            "Informe o usuário na aba Configuração.",
        ),
        ("POST_TIME", "Horário de publicação", "Use HH:MM na aba Configuração."),
        (
            "TIMEZONE",
            "Fuso horário",
            "Escolha um fuso horário válido na aba Configuração.",
        ),
    )
    for key, label, hint in field_specs:
        if key in errors:
            res.append(
                CheckResult(key.lower(), label, FAIL, errors[key], hint, "config")
            )
            continue
        val = settings[key]
        if key == "IG_USERNAME":
            res.append(CheckResult(key.lower(), label, OK, "@" + val))
        elif key == "TIMEZONE":
            friendly = ss.timezone_label(val)
            tech = f"Identificador do fuso: {val}" if friendly != val else ""
            res.append(
                CheckResult(key.lower(), label, OK, friendly, technical_detail=tech)
            )
        else:
            res.append(CheckResult(key.lower(), label, OK, val))

    if settings["DRIVE_ENABLED"] != "true":
        res.append(
            CheckResult(
                "drive_remote",
                "Pasta do Google Drive",
                SKIP,
                "Sincronização desligada (usa só o cache local).",
            )
        )
    elif "DRIVE_REMOTE" in errors:
        res.append(
            CheckResult(
                "drive_remote",
                "Pasta do Google Drive",
                FAIL,
                errors["DRIVE_REMOTE"],
                "Corrija o caminho na aba Configuração.",
                "config",
            )
        )
    else:
        res.append(
            CheckResult(
                "drive_remote", "Pasta do Google Drive", OK, settings["DRIVE_REMOTE"]
            )
        )
    return res


def _check_tools(
    settings: dict[str, str], which: Callable[[str], str | None]
) -> list[CheckResult]:
    res: list[CheckResult] = []
    for tool, needed in (
        ("ffmpeg", True),
        ("ffprobe", True),
        ("rclone", settings["DRIVE_ENABLED"] == "true"),
    ):
        tool_label = _TOOL_LABELS.get(tool, tool)
        found = which(tool)
        if found:
            res.append(
                CheckResult(
                    f"bin_{tool}",
                    tool_label,
                    OK,
                    "Instalado e pronto para uso.",
                    technical_detail=f"Ferramenta: {tool} ({found})",
                )
            )
        else:
            res.append(
                CheckResult(
                    f"bin_{tool}",
                    tool_label,
                    FAIL if needed else SKIP,
                    "" if needed else "Não necessário com o Google Drive desligado.",
                    "Não encontrado. Clique em Instalar para baixar e configurar automaticamente."
                    if needed
                    else "",
                    action=f"install:{tool}" if needed else "",
                    technical_detail=f"Ferramenta necessária: {tool}" if needed else "",
                )
            )
    return res


def _check_dependencies() -> CheckResult:
    missing_deps = [pkg for pkg in _hm._REQUIRED_PACKAGES if not _hm._has_package(pkg)]
    if not missing_deps:
        return CheckResult(
            "deps", "Componentes internos do aplicativo", OK, "Presentes."
        )
    missing_detail = (
        f"No module named '{missing_deps[0]}'"
        if len(missing_deps) == 1
        else f"No module named: {', '.join(missing_deps)}"
    )
    return CheckResult(
        "deps",
        "Componentes internos do aplicativo",
        FAIL,
        "Faltam componentes necessários para o aplicativo funcionar.",
        "Reinstale pelo pacote oficial do aplicativo.",
        technical_detail=(
            f"{sanitize_text(missing_detail)}\n"
            "Comando técnico: pip install -r requirements.txt"
        ),
    )


def _check_credentials_and_session(
    settings: dict[str, str],
    errors: dict[str, str],
    session_path: Path,
    password_get: Callable[[str, str], str | None] | None,
) -> list[CheckResult]:
    user = settings["IG_USERNAME"]
    if user and "IG_USERNAME" not in errors:
        has = ss.has_password(user, get=password_get)
        pwd_res = CheckResult(
            "password",
            "Senha no cofre do Windows",
            OK if has else FAIL,
            "Guardada no Gerenciador de Credenciais." if has else "",
            ""
            if has
            else "Na aba Configuração, digite a senha e clique em Salvar configuração.",
            "" if has else "config",
        )
    else:
        pwd_res = CheckResult(
            "password", "Senha no cofre do Windows", SKIP, "Depende do usuário."
        )

    if session_path.is_file() and session_path.stat().st_size > 0:
        sess_res = CheckResult(
            "session",
            "Sessão do Instagram salva",
            OK,
            "Existe uma sessão local (a validade só se confirma testando o login).",
        )
    else:
        sess_res = CheckResult(
            "session",
            "Sessão do Instagram salva",
            WARN,
            "",
            "Ainda não há sessão. Clique em Entrar para criar uma.",
            action="login",
        )
    return [pwd_res, sess_res]


def run_offline_checks(
    *,
    env_path: Path,
    video_dir: Path,
    state_dir: Path,
    session_path: Path,
    db_path: Path,
    which: Callable[[str], str | None] = shutil.which,
    password_get: Callable[[str, str], str | None] | None = None,
    schedule_inspector: Callable[[], dict] | None = None,
    check_windows: bool = True,
) -> list[CheckResult]:
    settings = ss.read_settings(env_path)
    errors = ss.validate(settings)

    res: list[CheckResult] = []
    res.extend(_check_settings(env_path, settings, errors))
    res.extend(_check_tools(settings, which))
    res.append(_check_dependencies())
    res.append(
        _writable("dir_cache", "Pasta do cache de vídeos", video_dir, include_path=True)
    )
    res.append(_writable("dir_state", "Pasta de estado", state_dir))
    res.extend(
        _check_credentials_and_session(settings, errors, session_path, password_get)
    )
    res.append(_resolve_db_check()(db_path))
    res.append(_cache_media_check(video_dir))

    if check_windows and schedule_inspector is not None:
        res.append(_schedule_check(schedule_inspector))
    return res


def _writable(
    id_: str, label: str, path: Path, *, include_path: bool = False
) -> CheckResult:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        detail = (
            f"Existe e permite gravar ({path})."
            if include_path
            else "Existe e permite gravar."
        )
        return CheckResult(id_, label, OK, detail)
    except OSError as exc:
        return CheckResult(
            id_,
            label,
            FAIL,
            sanitize_text(str(exc)),
            "Confira permissões e espaço em disco da pasta do app.",
        )


def _db_check(db_path: Path, *, deep: bool = False) -> CheckResult:
    """Leve por padrão (abre e lê o esquema); a verificação de integridade só sob demanda,
    porque segura uma trava de leitura que atrasaria gravações do app."""
    id_, label = (
        ("db_integrity", "Integridade do banco") if deep else ("db", "Banco da fila")
    )
    if not db_path.is_file():
        fix = (
            ""
            if deep
            else "Ainda não existe; será criado na primeira atualização da fila."
        )
        return CheckResult(
            id_, label, SKIP if deep else WARN, "Ainda não existe." if deep else "", fix
        )
    try:
        conn = sqlite3.connect(
            f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=5
        )
        try:
            if deep:
                result = conn.execute("PRAGMA quick_check").fetchone()[0]
            else:
                conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
                result = "ok"
        finally:
            conn.close()
        if result == "ok":
            return CheckResult(
                id_, label, OK, "Íntegro." if deep else "Abre e responde."
            )
        fix = "Feche o aplicativo e restaure o último backup na pasta backups."
        return CheckResult(
            id_,
            label,
            FAIL,
            "Verificação de integridade falhou.",
            fix,
            technical_detail="Script de backup: scripts/backup_sqlite.ps1",
        )
    except sqlite3.Error as exc:
        fix = "Se outro processo está usando, tente de novo; senão restaure o backup em backups/."
        return CheckResult(id_, label, FAIL, sanitize_text(str(exc)), fix)


def _cache_media_check(video_dir: Path) -> CheckResult:
    try:
        items = video_dir.iterdir() if video_dir.is_dir() else ()
        n = sum(1 for p in items if p.suffix.lower() == ".mp4")
    except OSError:
        n = 0
    if n:
        return CheckResult("media", "Vídeos no cache", OK, f"{n} arquivo(s) .mp4.")
    fix = "Cache vazio: clique em Atualizar fila ou confira a pasta do Drive."
    return CheckResult("media", "Vídeos no cache", WARN, "", fix, action="sync")


def _schedule_check(inspector: Callable[[], dict]) -> CheckResult:
    lbl = "Tarefa agendada do Windows"
    try:
        info = inspector()
    except Exception as exc:  # noqa: BLE001  # leitura nunca derruba o diagnóstico
        msg = sanitize_text(str(exc))
        return CheckResult(
            "schedule", lbl, WARN, msg, "Não consegui consultar o Agendador."
        )
    if not info.get("supported", True):
        return CheckResult("schedule", lbl, SKIP, "Só existe no Windows.")
    if not info.get("exists"):
        fix = "Tarefa ainda não registrada. Clique em Ativar agendamento para publicar automaticamente todo dia."
        return CheckResult("schedule", lbl, FAIL, "", fix, action="register_task")
    if not info.get("enabled", True):
        msg = "Existe, mas está desativada."
        fix = "Clique em Ativar agendamento para reativar a publicação diária."
        return CheckResult("schedule", lbl, FAIL, msg, fix, action="register_task")
    if info.get("timezone_mismatch"):
        msg = "Ativa, mas o fuso do Windows difere do configurado."
        fix = "Ajuste o fuso do Windows ou confirme o horário da tarefa."
        return CheckResult("schedule", lbl, WARN, msg, fix)
    last = info.get("last_result")
    if last not in (None, 0, 267011):  # 267011 = ainda não executou
        msg = "Ativa, mas a última execução terminou com erro."
        fix = "Veja a aba Histórico para entender a última falha."
        tech = f"Código de saída do Agendador do Windows: {last} (consulte logs/)"
        return CheckResult("schedule", lbl, WARN, msg, fix, technical_detail=tech)
    return CheckResult("schedule", lbl, OK, "Registrada e ativa.")
