"""Registro de exceções não tratadas e mensagens fatais do Qt em arquivo de log."""

from __future__ import annotations

import contextlib
import faulthandler
import sys
import traceback
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import qInstallMessageHandler


def install_crash_log(log_dir: Path) -> None:
    """Sem console (pythonw/exe), quedas sumiam sem rastro: grava erros e avisos fatais em logs/."""
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log = open(log_dir / "painel_erros.log", "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    faulthandler.enable(log)

    def _write(text: str) -> None:
        with contextlib.suppress(OSError):
            log.write(f"[{datetime.now().isoformat(timespec='seconds')}] {text}\n")

    def _excepthook(exc_type, exc, tb) -> None:
        _write(
            "Exceção não tratada:\n"
            + "".join(traceback.format_exception(exc_type, exc, tb))
        )

    def _qt_messages(mode, _context, message) -> None:
        if (
            "QThread" in message
            or "fatal" in str(mode).lower()
            or "critical" in str(mode).lower()
        ):
            _write(f"Qt {mode}: {message}")

    sys.excepthook = _excepthook
    qInstallMessageHandler(_qt_messages)
