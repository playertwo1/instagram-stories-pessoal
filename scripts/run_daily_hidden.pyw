"""Roda scripts/run_daily.ps1 sem abrir janela (a tarefa agendada chama este arquivo com pythonw.exe).

Devolve o mesmo código de saída do run_daily.ps1, para o Agendador e o Diagnóstico verem falhas.
"""

import subprocess
import sys
from pathlib import Path

script = Path(__file__).resolve().with_name("run_daily.ps1")
proc = subprocess.run(
    [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
    ],
    cwd=str(script.parent.parent),
    check=False,
    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
)
sys.exit(proc.returncode)
