"""Leitura, validação e gravação das configurações não secretas do `.env`.

A senha do Instagram nunca vai para o `.env`: fica no Gerenciador de Credenciais do Windows.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

KEYRING_SERVICE = "InstagramStoriesPessoal"
PLACEHOLDER_USER = "SEU_USUARIO"

DEFAULTS = {
    "IG_USERNAME": "",
    "DRIVE_ENABLED": "true",
    "DRIVE_REMOTE": "gdrive:InstagramStories/Entrada",
    "TIMEZONE": "America/Sao_Paulo",
    "POST_TIME": "09:00",
}
FIELDS = tuple(DEFAULTS)

BRAZIL_TIMEZONES: tuple[tuple[str, str], ...] = (
    ("Brasília / São Paulo", "America/Sao_Paulo"),
    ("Manaus", "America/Manaus"),
    ("Rio Branco", "America/Rio_Branco"),
    ("Fernando de Noronha", "America/Noronha"),
    ("Fortaleza", "America/Fortaleza"),
    ("Recife", "America/Recife"),
    ("Salvador / Bahia", "America/Bahia"),
    ("Belém", "America/Belem"),
    ("Cuiabá", "America/Cuiaba"),
    ("Campo Grande", "America/Campo_Grande"),
    ("Porto Velho", "America/Porto_Velho"),
    ("Boa Vista", "America/Boa_Vista"),
)
_TIMEZONE_LABELS: dict[str, str] = {iana: label for label, iana in BRAZIL_TIMEZONES}


def timezone_label(iana_name: str) -> str:
    """Retorna o nome amigável em português para fusos brasileiros conhecidos."""
    return _TIMEZONE_LABELS.get(iana_name, iana_name)


_USER_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def normalize(values: dict[str, str]) -> dict[str, str]:
    out = {
        k: str(values[k] if values.get(k) is not None else DEFAULTS[k]).strip()
        for k in FIELDS
    }
    out["IG_USERNAME"] = out["IG_USERNAME"].lstrip("@")
    out["DRIVE_ENABLED"] = (
        "true"
        if out["DRIVE_ENABLED"].lower() in ("1", "true", "yes", "sim")
        else "false"
    )
    return out


def validate(values: dict[str, str]) -> dict[str, str]:
    """Devolve {campo: mensagem} apenas para os campos inválidos."""
    v = normalize(values)
    errors: dict[str, str] = {}
    user = v["IG_USERNAME"]
    if not user or user == PLACEHOLDER_USER:
        errors["IG_USERNAME"] = "Informe o usuário do Instagram, sem arroba."
    elif not _USER_RE.match(user):
        errors["IG_USERNAME"] = "Use só letras, números, ponto e sublinhado (até 30)."
    if not _TIME_RE.match(v["POST_TIME"]):
        errors["POST_TIME"] = "Use o formato HH:MM, por exemplo 09:00."
    try:
        ZoneInfo(v["TIMEZONE"])
    except (ZoneInfoNotFoundError, ValueError, OSError):
        errors["TIMEZONE"] = "Fuso desconhecido. Exemplo: America/Sao_Paulo."
    if v["DRIVE_ENABLED"] == "true":
        remote = v["DRIVE_REMOTE"]
        if ":" not in remote or not remote.split(":", 1)[1].strip():
            errors["DRIVE_REMOTE"] = (
                "Informe remoto e pasta, por exemplo gdrive:InstagramStories/Entrada."
            )
    return errors


def read_settings(env_path: Path) -> dict[str, str]:
    values = dict(DEFAULTS)
    if env_path.is_file():
        from dotenv import dotenv_values

        with env_path.open("r", encoding="utf-8") as fh:
            parsed = dotenv_values(stream=fh)
        for key, val in parsed.items():
            if key in values and val is not None:
                values[key] = val
    if values["IG_USERNAME"] == PLACEHOLDER_USER:
        values["IG_USERNAME"] = ""
    return normalize(values)


def save_settings(env_path: Path, values: dict[str, str]) -> dict[str, str]:
    """Valida e grava só as chaves conhecidas, preservando comentários e chaves desconhecidas."""
    errors = validate(values)
    if errors:
        raise ValueError("; ".join(f"{k}: {m}" for k, m in errors.items()))
    v = normalize(values)
    lines = (
        env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    )
    pending = dict(v)
    out: list[str] = []
    for line in lines:
        m = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if m and m.group(1) in pending:
            out.append(f"{m.group(1)}={pending.pop(m.group(1))}")
        else:
            out.append(line)
    if pending and out and out[-1].strip():
        out.append("")
    out.extend(f"{k}={val}" for k, val in pending.items())
    env_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".env.", dir=str(env_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(out) + "\n")
        os.replace(tmp, env_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return v


def apply_to_runtime(values: dict[str, str], stories_module=None, *, config=None):
    """Atualiza o RuntimeConfig (e atributos de compatibilidade em stories, se fornecido) sem reiniciar."""
    from .core.config import update_runtime_config

    v = normalize(values)
    for key, val in v.items():
        os.environ[key] = val
    updated = update_runtime_config(v, config=config)
    if stories_module is not None:
        stories_module.DRIVE_ENABLED = updated.drive_enabled
        stories_module.DRIVE_REMOTE = updated.drive_remote
        stories_module.TIMEZONE = updated.timezone
        stories_module.POST_TIME = updated.post_time
    return updated


def has_password(
    username: str, *, get: Callable[[str, str], str | None] | None = None
) -> bool:
    if not username:
        return False
    try:
        if get is None:
            import keyring

            get = keyring.get_password
        return bool(get(KEYRING_SERVICE, username))
    except Exception:  # noqa: BLE001  # boundary: keyring backend errors mean password unavailable
        return False


def store_password(
    username: str,
    password: str,
    *,
    set_fn: Callable[[str, str, str], None] | None = None,
) -> None:
    if not username:
        raise ValueError("Salve o usuário antes de guardar a senha.")
    if not password:
        raise ValueError("Senha vazia.")
    if set_fn is None:
        import keyring

        set_fn = keyring.set_password
    set_fn(KEYRING_SERVICE, username, password)
