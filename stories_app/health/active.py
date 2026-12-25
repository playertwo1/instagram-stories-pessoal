"""Testes ativos (somente leitura) de ferramentas, mídia, Drive e login no Instagram."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..sanitizer import classify_error, sanitize_text
from .models import _TOOL_LABELS, FAIL, OK, SKIP, WARN, CheckResult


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
