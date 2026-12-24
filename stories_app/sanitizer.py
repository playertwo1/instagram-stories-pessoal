"""Sanitização de erros, logs e caminhos para exibição segura na interface."""

from __future__ import annotations

import os
import re
from pathlib import Path

_SECRET_PATTERNS = [
    re.compile(
        r'(?i)(password|senha|sessionid|csrftoken|authorization|bearer|token|cookie|secret)\s*[:=]\s*["\']?([^\s"\',;}{]+)'
    ),
    re.compile(
        r'(?i)"(sessionid|ds_user_id|csrftoken|mid|rur|ig_did|password)"\s*:\s*"[^"]*"'
    ),
    re.compile(r"(?i)session\.json"),
]


def sanitize_text(text: str | None, *, root: Path | None = None) -> str:
    """Remove segredos, tokens, caminhos pessoais e tracebacks brutos."""
    if not text:
        return ""
    cleaned = str(text).strip()
    # Remove linhas de traceback Python se houver.
    if "Traceback (most recent call last):" in cleaned:
        lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
        cleaned = lines[-1] if lines else "Erro interno."
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub(
            lambda m: (
                f"{m.group(1)}=[oculto]"
                if m.lastindex and m.lastindex >= 1
                else "[oculto]"
            ),
            cleaned,
        )
    home = str(Path.home())
    if home:
        cleaned = cleaned.replace(home, "~")
    user = os.getenv("USERNAME") or os.getenv("USER") or ""
    if user and len(user) >= 2:
        cleaned = re.sub(
            rf"(?i)[A-Za-z]:\\Users\\{re.escape(user)}",
            r"C:\\Users\\<usuario>",
            cleaned,
        )
    if root is not None:
        cleaned = cleaned.replace(str(root), "<projeto>")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:280]


def classify_error(exc_or_text: Exception | str) -> tuple[str, str]:
    """Classifica erro operacional em (codigo_seguro, mensagem_amigavel)."""
    raw = str(exc_or_text or "")
    low = raw.lower()
    if "twofactor" in low or "2fa" in low or "código 2fa" in low:
        return (
            "two_factor_required",
            "Verificação em duas etapas (2FA) exigida. Clique em Entrar no Instagram e informe o código de verificação no aplicativo.",
        )
    if "challenge" in low or "checkpoint" in low:
        return (
            "challenge_required",
            "O Instagram solicitou verificação de segurança. Confira no aplicativo oficial antes de tentar novamente.",
        )
    if (
        "login_required" in low
        or "sessão" in low
        or "session" in low
        or "unauthorized" in low
        or "senha ausente" in low
    ):
        return (
            "session_expired",
            "Sessão expirada ou ausente. Clique em Entrar no Instagram para renovar o acesso antes de publicar.",
        )
    if "rclone" in low and ("não encontrado" in low or "not found" in low):
        return (
            "rclone_missing",
            "Conector do Google Drive não encontrado. Use a aba Diagnóstico para instalar.",
        )
    if (
        "falha no rclone" in low
        or "tempo esgotado ao sincronizar" in low
        or "connection" in low
        or "network" in low
        or "timed out" in low
        or "timeout" in low
    ):
        return (
            "network_error",
            "Falha de conexão ou tempo esgotado. Os dados em cache foram preservados.",
        )
    if "ffmpeg" in low or "ffprobe" in low:
        return ("media_tool_error", sanitize_text(raw))
    if "espaço" in low or "no space" in low:
        return ("disk_full", "Espaço insuficiente em disco para gerar a cópia local.")
    if "unknown" in low or "claimed" in low or "resolve" in low:
        return (
            "uncertain_attempt",
            "Há uma tentativa com resultado incerto aguardando sua verificação no Instagram.",
        )
    return ("error", sanitize_text(raw) or "Falha operacional.")
