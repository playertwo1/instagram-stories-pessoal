"""Testes de saúde do Stories Pessoal: dizem o que está ok e o que precisa ser refeito.

Os testes offline não tocam em rede, em conta ou em mídia. Os ativos (rclone/ffprobe) só leem.
O login no Instagram é uma função separada, chamada apenas por ação explícita do usuário.
Nada aqui publica, sincroniza ou altera arquivos de mídia.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import settings_store as ss
from . import tools
from .sanitizer import classify_error, sanitize_text

OK, WARN, FAIL, SKIP = "ok", "warn", "fail", "skip"


@dataclass(frozen=True)
class CheckResult:
    id: str
    label: str
    status: str
    detail: str = ""
    fix: str = ""
    tab: str = ""  # aba onde o ajuste é feito: 'config' | ''
    action: str = (
        ""  # conserto que o app faz sozinho: install:<tool> | drive_auth | login | sync
    )
    technical_detail: str = ""


_TOOL_LABELS: dict[str, str] = {
    "ffmpeg": "Processador de vídeo",
    "ffprobe": "Leitor de vídeo",
    "rclone": "Conector do Google Drive",
}

_REQUIRED_PACKAGES: tuple[str, ...] = (
    "dotenv",
    "filelock",
    "instagrapi",
    "keyring",
    "tzdata",
)


def _has_package(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ImportError:
        return False
    except ValueError:
        return sys.modules.get(name) is not None


def _r(
    id_: str,
    label: str,
    ok: bool,
    detail_ok: str = "",
    fix: str = "",
    *,
    fail_status: str = FAIL,
    tab: str = "",
) -> CheckResult:
    if ok:
        return CheckResult(id_, label, OK, detail_ok)
    return CheckResult(id_, label, fail_status, "", fix, tab)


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
    res: list[CheckResult] = []
    settings = ss.read_settings(env_path)
    errors = ss.validate(settings)

    res.append(
        _r(
            "env",
            "Configuração salva",
            env_path.is_file(),
            "Encontrada.",
            "Abra a aba Configuração, preencha e salve.",
            tab="config",
        )
    )
    for key, label, hint in (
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
    ):
        if key in errors:
            res.append(
                CheckResult(key.lower(), label, FAIL, errors[key], hint, "config")
            )
        else:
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
    if settings["DRIVE_ENABLED"] == "true":
        if "DRIVE_REMOTE" in errors:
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
                    "drive_remote",
                    "Pasta do Google Drive",
                    OK,
                    settings["DRIVE_REMOTE"],
                )
            )
    else:
        res.append(
            CheckResult(
                "drive_remote",
                "Pasta do Google Drive",
                SKIP,
                "Sincronização desligada (usa só o cache local).",
            )
        )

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

    missing_deps = [pkg for pkg in _REQUIRED_PACKAGES if not _has_package(pkg)]
    if not missing_deps:
        res.append(
            CheckResult("deps", "Componentes internos do aplicativo", OK, "Presentes.")
        )
    else:
        missing_detail = (
            f"No module named '{missing_deps[0]}'"
            if len(missing_deps) == 1
            else f"No module named: {', '.join(missing_deps)}"
        )
        res.append(
            CheckResult(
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
        )

    for dir_id, label, path in (
        ("dir_cache", "Pasta do cache de vídeos", video_dir),
        ("dir_state", "Pasta de estado", state_dir),
    ):
        res.append(_writable(dir_id, label, path))

    user = settings["IG_USERNAME"]
    if user and "IG_USERNAME" not in errors:
        has = ss.has_password(user, get=password_get)
        res.append(
            CheckResult(
                "password",
                "Senha no cofre do Windows",
                OK if has else FAIL,
                "Guardada no Gerenciador de Credenciais." if has else "",
                ""
                if has
                else "Na aba Configuração, digite a senha e clique em Salvar configuração.",
                "" if has else "config",
            )
        )
    else:
        res.append(
            CheckResult(
                "password", "Senha no cofre do Windows", SKIP, "Depende do usuário."
            )
        )

    if session_path.is_file() and session_path.stat().st_size > 0:
        res.append(
            CheckResult(
                "session",
                "Sessão do Instagram salva",
                OK,
                "Existe uma sessão local (a validade só se confirma testando o login).",
            )
        )
    else:
        res.append(
            CheckResult(
                "session",
                "Sessão do Instagram salva",
                WARN,
                "",
                "Ainda não há sessão. Clique em Entrar para criar uma.",
                action="login",
            )
        )

    res.append(_db_check(db_path))
    res.append(_cache_media_check(video_dir))

    if check_windows and schedule_inspector is not None:
        res.append(_schedule_check(schedule_inspector))
    return res


def _writable(id_: str, label: str, path: Path) -> CheckResult:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return CheckResult(id_, label, OK, "Existe e permite gravar.")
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
        return CheckResult(
            id_,
            label,
            WARN if not deep else SKIP,
            "" if not deep else "Ainda não existe.",
            "Ainda não existe; será criado na primeira atualização da fila."
            if not deep
            else "",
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
        return CheckResult(
            id_,
            label,
            FAIL,
            "Verificação de integridade falhou.",
            "Feche o aplicativo e restaure o último backup na pasta backups.",
            technical_detail="Script de backup: scripts/backup_sqlite.ps1",
        )
    except sqlite3.Error as exc:
        return CheckResult(
            id_,
            label,
            FAIL,
            sanitize_text(str(exc)),
            "Se outro processo está usando, tente de novo; senão restaure o backup em backups/.",
        )


def _cache_media_check(video_dir: Path) -> CheckResult:
    try:
        n = (
            sum(1 for p in video_dir.iterdir() if p.suffix.lower() == ".mp4")
            if video_dir.is_dir()
            else 0
        )
    except OSError:
        n = 0
    if n:
        return CheckResult("media", "Vídeos no cache", OK, f"{n} arquivo(s) .mp4.")
    return CheckResult(
        "media",
        "Vídeos no cache",
        WARN,
        "",
        "Cache vazio: clique em Atualizar fila ou confira a pasta do Drive.",
        action="sync",
    )


def _schedule_check(inspector: Callable[[], dict]) -> CheckResult:
    try:
        info = inspector()
    except Exception as exc:  # noqa: BLE001  # leitura nunca derruba o diagnóstico
        return CheckResult(
            "schedule",
            "Tarefa agendada do Windows",
            WARN,
            sanitize_text(str(exc)),
            "Não consegui consultar o Agendador.",
        )
    if not info.get("supported", True):
        return CheckResult(
            "schedule", "Tarefa agendada do Windows", SKIP, "Só existe no Windows."
        )
    if not info.get("exists"):
        return CheckResult(
            "schedule",
            "Tarefa agendada do Windows",
            FAIL,
            "",
            "Tarefa ainda não registrada. Clique em Ativar agendamento para publicar automaticamente todo dia.",
            action="register_task",
        )
    if not info.get("enabled", True):
        return CheckResult(
            "schedule",
            "Tarefa agendada do Windows",
            FAIL,
            "Existe, mas está desativada.",
            "Clique em Ativar agendamento para reativar a publicação diária.",
            action="register_task",
        )
    if info.get("timezone_mismatch"):
        return CheckResult(
            "schedule",
            "Tarefa agendada do Windows",
            WARN,
            "Ativa, mas o fuso do Windows difere do configurado.",
            "Ajuste o fuso do Windows ou confirme o horário da tarefa.",
        )
    last = info.get("last_result")
    if last not in (None, 0, 267011):  # 267011 = ainda não executou
        return CheckResult(
            "schedule",
            "Tarefa agendada do Windows",
            WARN,
            "Ativa, mas a última execução terminou com erro.",
            "Veja a aba Histórico para entender a última falha.",
            technical_detail=f"Código de saída do Agendador do Windows: {last} (consulte logs/)",
        )
    return CheckResult(
        "schedule", "Tarefa agendada do Windows", OK, "Registrada e ativa."
    )


# ---- Testes ativos (somente leitura), por ação explícita ----------------------------------


def _check_tool_run(
    tool: str,
    *,
    run: Callable[..., subprocess.CompletedProcess],
    which: Callable[[str], str | None],
) -> CheckResult:
    tool_label = _TOOL_LABELS.get(tool, tool)
    if not which(tool):
        return CheckResult(
            f"run_{tool}",
            f"Teste do {tool_label.lower()}",
            FAIL,
            "",
            "Clique em Instalar para baixar e configurar automaticamente.",
            action=f"install:{tool}",
            technical_detail=f"Ferramenta ausente: {tool}",
        )
    try:
        p = run([tool, "-version"], capture_output=True, text=True, timeout=20)
        first_line = (
            (p.stdout or "").splitlines()[0][:120]
            if (p.stdout or "").splitlines()
            else ""
        )
        if p.returncode == 0:
            return CheckResult(
                f"run_{tool}",
                f"Teste do {tool_label.lower()}",
                OK,
                "Funcionando corretamente.",
                technical_detail=first_line,
            )
        err_line = sanitize_text((p.stderr or p.stdout or "")[:160])
        return CheckResult(
            f"run_{tool}",
            f"Teste do {tool_label.lower()}",
            FAIL,
            "A ferramenta não respondeu como esperado.",
            "Reinstale a ferramenta pelo botão Instalar.",
            action=f"install:{tool}",
            technical_detail=f"{tool} retornou código {p.returncode}"
            + (f": {err_line}" if err_line else ""),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return CheckResult(
            f"run_{tool}",
            f"Teste do {tool_label.lower()}",
            FAIL,
            "Não foi possível executar a ferramenta de vídeo.",
            "Reinstale a ferramenta pelo botão Instalar.",
            action=f"install:{tool}",
            technical_detail=f"{tool}: {sanitize_text(str(exc))}",
        )


def _check_probe_sample(
    video_dir: Path,
    *,
    run: Callable[..., subprocess.CompletedProcess],
    which: Callable[[str], str | None],
) -> CheckResult:
    sample = None
    try:
        sample = (
            next(
                (p for p in sorted(video_dir.iterdir()) if p.suffix.lower() == ".mp4"),
                None,
            )
            if video_dir.is_dir()
            else None
        )
    except OSError:
        sample = None
    if sample is None or not which("ffprobe"):
        return CheckResult(
            "probe_sample",
            "Leitura de um vídeo do cache",
            SKIP,
            "Sem vídeo no cache para testar.",
        )
    try:
        p = run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name,width,height",
                "-of",
                "csv=p=0",
                str(sample),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        stream_info = (p.stdout or "").strip()[:80]
        ok = p.returncode == 0 and bool(stream_info)
        return CheckResult(
            "probe_sample",
            "Leitura de um vídeo do cache",
            OK if ok else FAIL,
            "Vídeo do cache lido com sucesso."
            if ok
            else "Não foi possível ler o vídeo de teste.",
            ""
            if ok
            else "O arquivo do cache não abre. Atualize a fila para baixar de novo.",
            technical_detail=f"Arquivo: {sample.name} · Fluxo: {stream_info}"
            if ok
            else sanitize_text((p.stderr or "")[:160]),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return CheckResult(
            "probe_sample",
            "Leitura de um vídeo do cache",
            FAIL,
            "Não foi possível ler o vídeo de teste.",
            "Atualize a fila.",
            technical_detail=sanitize_text(str(exc)),
        )


def _check_drive_list(
    settings: dict[str, str],
    *,
    run: Callable[..., subprocess.CompletedProcess],
    which: Callable[[str], str | None],
) -> CheckResult:
    if settings.get("DRIVE_ENABLED") != "true":
        return CheckResult(
            "drive_list", "Acesso à pasta do Drive", SKIP, "Sincronização desligada."
        )
    if not which("rclone"):
        return CheckResult(
            "drive_list",
            "Acesso à pasta do Drive",
            FAIL,
            "",
            "Instale o conector do Google Drive para sincronizar vídeos.",
            action="install:rclone",
            technical_detail="Ferramenta ausente: rclone",
        )
    try:
        p = run(
            [
                "rclone",
                "lsf",
                settings["DRIVE_REMOTE"],
                "--files-only",
                "--include",
                "*.mp4",
                "--include",
                "*.MP4",
                "--max-depth",
                "1",
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )
        if p.returncode == 0:
            n = len([ln for ln in (p.stdout or "").splitlines() if ln.strip()])
            return CheckResult(
                "drive_list",
                "Acesso à pasta do Drive",
                OK if n else WARN,
                f"{n} vídeo(s) .mp4 na pasta."
                if n
                else "Acessou, mas a pasta não tem .mp4.",
                "" if n else "Coloque vídeos .mp4 na pasta do Drive.",
            )
        _code, msg = classify_error("falha no rclone " + (p.stderr or "")[-300:])
        return CheckResult(
            "drive_list",
            "Acesso à pasta do Drive",
            FAIL,
            msg,
            "Clique em Conectar Drive para autorizar de novo no navegador (somente leitura).",
            action="drive_auth",
            technical_detail=sanitize_text((p.stderr or "")[-200:]),
        )
    except subprocess.TimeoutExpired:
        return CheckResult(
            "drive_list",
            "Acesso à pasta do Drive",
            FAIL,
            "Tempo esgotado (45 s).",
            "Verifique a internet e tente de novo.",
        )
    except OSError as exc:
        return CheckResult(
            "drive_list",
            "Acesso à pasta do Drive",
            FAIL,
            "Não foi possível acessar o Google Drive.",
            "Reinstale o conector do Google Drive.",
            action="install:rclone",
            technical_detail=sanitize_text(str(exc)),
        )


def run_active_checks(
    *,
    settings: dict[str, str],
    video_dir: Path,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
) -> list[CheckResult]:
    with ThreadPoolExecutor(max_workers=4) as pool:
        f_ffmpeg = pool.submit(_check_tool_run, "ffmpeg", run=run, which=which)
        f_ffprobe = pool.submit(_check_tool_run, "ffprobe", run=run, which=which)
        f_sample = pool.submit(_check_probe_sample, video_dir, run=run, which=which)
        f_drive = pool.submit(_check_drive_list, settings, run=run, which=which)
        return [
            f_ffmpeg.result(),
            f_ffprobe.result(),
            f_sample.result(),
            f_drive.result(),
        ]


def check_instagram_login(auth_fn: Callable[[], object]) -> CheckResult:
    """Faz login real (ação explícita do usuário). Nunca publica; só valida e salva a sessão."""
    try:
        auth_fn()
        return CheckResult(
            "ig_login",
            "Login no Instagram",
            OK,
            "Login validado e sessão salva localmente.",
        )
    except Exception as exc:  # noqa: BLE001  # boundary: classify any login/network/instagrapi error
        code, msg = classify_error(exc)
        fixes = {
            "two_factor_required": "Clique em Entrar novamente e informe o código 2FA quando solicitado no aplicativo.",
            "challenge_required": "Abra o app oficial do Instagram, confirme que foi você e só então tente de novo.",
            "session_expired": "Confira usuário e senha (aba Configuração) e tente de novo.",
        }
        return CheckResult(
            "ig_login",
            "Login no Instagram",
            FAIL,
            msg,
            fixes.get(code, "Confira usuário e senha e tente de novo mais tarde."),
            tab=""
            if code in ("two_factor_required", "challenge_required")
            else "config",
            action="login",
        )


def summarize(results: list[CheckResult]) -> tuple[str, str]:
    """(nível, frase) — nível: ok | warn | fail."""
    fails = [r for r in results if r.status == FAIL]
    warns = [r for r in results if r.status == WARN]
    if fails:
        return FAIL, f"Precisa refazer {len(fails)} item(ns): " + ", ".join(
            r.label for r in fails[:4]
        ) + ("…" if len(fails) > 4 else "")
    if warns:
        return WARN, f"Funciona, com {len(warns)} aviso(s): " + ", ".join(
            r.label for r in warns[:4]
        ) + ("…" if len(warns) > 4 else "")
    return OK, "Tudo certo: nada precisa ser refeito."


class HealthService:
    """Reúne caminhos e dependências para a interface (e os testes) sem acoplar ao Qt."""

    def __init__(
        self,
        *,
        env_path: Path,
        video_dir: Path,
        state_dir: Path,
        session_path: Path,
        db_path: Path,
        stories_module=None,
        runtime_config=None,
        which: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        password_get: Callable[[str, str], str | None] | None = None,
        password_set: Callable[[str, str, str], None] | None = None,
        schedule_inspector: Callable[[], dict] | None = None,
        register_task_fn: Callable[[str], tuple[bool, str]] | None = None,
        login_fn: Callable[[], object] | None = None,
        enable_active: bool = True,
        app_root: Path | None = None,
    ) -> None:
        self.app_root = app_root
        self.env_path = env_path
        self.video_dir = video_dir
        self.state_dir = state_dir
        self.session_path = session_path
        self.db_path = db_path
        self.stories_module = stories_module
        self.runtime_config = runtime_config
        self.which = which
        self.runner = runner
        self.password_get = password_get
        self.password_set = password_set
        self.schedule_inspector = schedule_inspector
        self.register_task_fn = register_task_fn
        self.login_fn = login_fn
        self.enable_active = enable_active
        self._cache_lock = threading.RLock()
        self._cache_version = 0
        self._settings_cache_key: tuple[bool, int, int] | None = None
        self._settings_cache_value: dict[str, str] | None = None
        self._password_cache: dict[tuple[tuple[bool, int, int], str], bool] = {}

    @property
    def cache_version(self) -> int:
        with self._cache_lock:
            return self._cache_version

    def _env_stat_key(self) -> tuple[bool, int, int]:
        try:
            st = os.stat(self.env_path)
            return (True, st.st_mtime_ns, st.st_size)
        except OSError:
            return (False, 0, 0)

    def invalidate_cache(self) -> None:
        with self._cache_lock:
            self._settings_cache_key = None
            self._settings_cache_value = None
            self._password_cache.clear()
            self._cache_version += 1

    def settings(self) -> dict[str, str]:
        stat_key = self._env_stat_key()
        with self._cache_lock:
            if (
                self._settings_cache_value is not None
                and self._settings_cache_key == stat_key
            ):
                return dict(self._settings_cache_value)
            version_before = self._cache_version
        data = ss.read_settings(self.env_path)
        with self._cache_lock:
            if self._cache_version == version_before:
                self._settings_cache_key = stat_key
                self._settings_cache_value = dict(data)
        return dict(data)

    def save(self, values: dict[str, str]) -> dict[str, str]:
        saved = ss.save_settings(self.env_path, values)
        if self.runtime_config is not None or self.stories_module is not None:
            ss.apply_to_runtime(saved, self.stories_module, config=self.runtime_config)
        self.invalidate_cache()
        from .scheduler_info import invalidate_windows_task_cache

        invalidate_windows_task_cache()
        return saved

    def has_password(self, username: str | None = None) -> bool:
        target_user = (
            (username if username is not None else self.settings()["IG_USERNAME"])
            .strip()
            .lstrip("@")
        )
        cache_key = (self._env_stat_key(), target_user)
        with self._cache_lock:
            if cache_key in self._password_cache:
                return self._password_cache[cache_key]
            version_before = self._cache_version
        result = ss.has_password(target_user, get=self.password_get)
        with self._cache_lock:
            if self._cache_version == version_before:
                self._password_cache[cache_key] = result
        return result

    def save_password(self, password: str, *, username: str | None = None) -> None:
        target_user = (
            (username if username is not None else self.settings()["IG_USERNAME"])
            .strip()
            .lstrip("@")
        )
        ss.store_password(target_user, password, set_fn=self.password_set)
        self.invalidate_cache()

    def offline(self, *, include_schedule: bool = True) -> list[CheckResult]:
        if self.enable_active:
            tools.refresh_path(self.app_root)
        return run_offline_checks(
            env_path=self.env_path,
            video_dir=self.video_dir,
            state_dir=self.state_dir,
            session_path=self.session_path,
            db_path=self.db_path,
            which=self.which,
            password_get=self.password_get,
            schedule_inspector=self.schedule_inspector if include_schedule else None,
        )

    def active(self) -> list[CheckResult]:
        if not self.enable_active:
            return [
                CheckResult(
                    "active",
                    "Testes de ferramentas e Drive",
                    SKIP,
                    "Indisponíveis neste modo.",
                )
            ]
        cfg = self.settings()
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_active = pool.submit(
                run_active_checks,
                settings=cfg,
                video_dir=self.video_dir,
                run=self.runner,
                which=self.which,
            )
            f_db = pool.submit(_db_check, self.db_path, deep=True)
            return f_active.result() + [f_db.result()]

    def run_all(self) -> list[CheckResult]:
        if self.enable_active:
            tools.refresh_path(self.app_root)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_off = pool.submit(self.offline)
            f_act = pool.submit(self.active)
            return f_off.result() + f_act.result()

    def install_tool(
        self, tool: str, *, cancel_event: threading.Event | None = None
    ) -> tuple[bool, str]:
        if not self.enable_active:
            return False, "Indisponível no modo de demonstração."
        return tools.install(
            tool,
            run=self.runner,
            which=self.which,
            app_root=self.app_root,
            cancel_event=cancel_event,
        )

    def connect_drive(
        self, *, cancel_event: threading.Event | None = None
    ) -> tuple[bool, str]:
        if not self.enable_active:
            return False, "Indisponível no modo de demonstração."
        if not self.which("rclone"):
            return False, "Instale o conector do Google Drive primeiro."
        return tools.connect_drive(
            self.settings()["DRIVE_REMOTE"],
            run=self.runner,
            cancel_event=cancel_event,
        )

    def register_task(self) -> tuple[bool, str]:
        hhmm = self.settings().get("POST_TIME") or "09:00"
        if self.register_task_fn is not None:
            return self.register_task_fn(hhmm)
        if not self.enable_active:
            return False, "Indisponível no modo de demonstração."
        from .scheduler_info import register_windows_task

        return register_windows_task(hhmm, self.app_root or self.env_path.parent)

    def login(self) -> CheckResult:
        if self.login_fn is None:
            return CheckResult(
                "ig_login", "Login no Instagram", SKIP, "Indisponível neste modo."
            )
        return check_instagram_login(self.login_fn)
