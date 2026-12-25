"""Modelos, constantes e resumo dos testes de saúde do Stories Pessoal."""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass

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
