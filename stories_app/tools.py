"""Localiza, instala e explica as ferramentas externas (ffmpeg, ffprobe, rclone).

O app pode ter sido aberto antes de a ferramenta ser instalada (ou pela bandeja no login,
com um PATH antigo). Por isso não confiamos só no PATH do processo: relemos o PATH do
registro do Windows e as pastas onde o winget instala, e acrescentamos ao PATH do processo.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .sanitizer import sanitize_text


@dataclass(frozen=True)
class Package:
    winget_id: str
    download_url: str
    manual_steps: str


# ffmpeg e ffprobe vêm no mesmo pacote.
_FFMPEG = Package(
    "Gyan.FFmpeg",
    "https://www.gyan.dev/ffmpeg/builds/",
    "1. Abra o PowerShell e rode:  winget install --id Gyan.FFmpeg -e\n"
    '   (ou baixe "ffmpeg-release-essentials.zip" na página que vai abrir)\n'
    "2. Se baixou o .zip: extraia, por exemplo, em C:\\ffmpeg e adicione C:\\ffmpeg\\bin ao PATH\n"
    '   (Iniciar > "Editar as variáveis de ambiente para sua conta" > Path > Novo).\n'
    "3. Volte aqui e clique em Testar tudo. Não precisa reiniciar o app.",
)
PACKAGES: dict[str, Package] = {
    "ffmpeg": _FFMPEG,
    "ffprobe": _FFMPEG,
    "rclone": Package(
        "Rclone.Rclone",
        "https://rclone.org/downloads/",
        "1. Abra o PowerShell e rode:  winget install --id Rclone.Rclone -e\n"
        '   (ou baixe o .zip "Windows - AMD64" na página que vai abrir)\n'
        "2. Se baixou o .zip: extraia rclone.exe, por exemplo, em C:\\rclone e adicione essa pasta ao PATH.\n"
        "3. Volte aqui e clique em Testar tudo. Não precisa reiniciar o app.",
    ),
}

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def hide_child_consoles() -> bool:
    """Sem console próprio (pythonw ou exe da bandeja), cada ffprobe/powershell/rclone abriria uma
    janela preta piscando. Faz todo processo filho (inclusive os de bibliotecas) nascer sem janela."""
    if os.name != "nt":
        return False
    import ctypes

    if ctypes.windll.kernel32.GetConsoleWindow():
        return False  # rodando num terminal: os filhos usam o mesmo console, sem janela extra
    original = subprocess.Popen.__init__
    if getattr(original, "_stories_no_window", False):
        return True
    keep = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10) | getattr(
        subprocess, "DETACHED_PROCESS", 0x8
    )

    def __init__(self, *args, creationflags=0, **kwargs):
        if not creationflags & keep:
            creationflags |= _NO_WINDOW
        original(self, *args, creationflags=creationflags, **kwargs)

    __init__._stories_no_window = True  # type: ignore[attr-defined]
    subprocess.Popen.__init__ = __init__  # type: ignore[method-assign]
    return True


def _registry_path() -> list[str]:
    if os.name != "nt":
        return []
    import winreg

    out: list[str] = []
    for hive, sub in (
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        ),
        (winreg.HKEY_CURRENT_USER, "Environment"),
    ):
        try:
            with winreg.OpenKey(hive, sub) as key:
                val, _ = winreg.QueryValueEx(key, "Path")
                out += [os.path.expandvars(p) for p in str(val).split(";")]
        except OSError:
            pass
    return out


def _known_dirs(app_root: Path | None) -> list[str]:
    dirs: list[str] = []
    if app_root is not None:
        dirs += [str(app_root / "tools"), str(app_root / "tools" / "bin")]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        winget = Path(local) / "Microsoft" / "WinGet"
        dirs.append(str(winget / "Links"))
        pkgs = winget / "Packages"
        if pkgs.is_dir():
            for pattern in ("Gyan.FFmpeg*/*/bin", "Rclone.Rclone*/*"):
                dirs += [str(p) for p in sorted(pkgs.glob(pattern)) if p.is_dir()]
    return dirs


def refresh_path(app_root: Path | None = None) -> list[str]:
    """Acrescenta ao PATH do processo as pastas do registro e do winget que faltam. Devolve as adicionadas."""
    current = os.environ.get("PATH", "")
    seen = {
        p.strip().rstrip("\\/").lower() for p in current.split(os.pathsep) if p.strip()
    }
    added: list[str] = []
    for d in _registry_path() + _known_dirs(app_root):
        d = d.strip()
        key = d.rstrip("\\/").lower()
        if d and key not in seen and os.path.isdir(d):
            seen.add(key)
            added.append(d)
    if added:
        os.environ["PATH"] = (
            os.pathsep.join([current, *added]) if current else os.pathsep.join(added)
        )
    return added


def has_winget(which: Callable[[str], str | None]) -> bool:
    return bool(which("winget"))


class OperationCancelledError(RuntimeError):
    """Indica cancelamento cooperativo solicitado pelo usuário."""


def _terminate_child(proc: subprocess.Popen) -> None:
    """Encerra somente o processo filho iniciado por nós e coleta saída/descritores."""
    try:
        proc.terminate()
    except OSError:
        return
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
    try:
        proc.communicate(timeout=1)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass


def _run_cancellable(
    cmd: list[str],
    *,
    timeout: float,
    cancel_event: threading.Event | None = None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    popen: Callable[..., subprocess.Popen] = subprocess.Popen,
    encoding: str | None = None,
    errors: str | None = None,
) -> subprocess.CompletedProcess:
    if cancel_event is not None and cancel_event.is_set():
        raise OperationCancelledError("Operação cancelada pelo usuário.")

    extra: dict[str, object] = {}
    if encoding is not None:
        extra["encoding"] = encoding
    if errors is not None:
        extra["errors"] = errors
    if _NO_WINDOW:
        extra["creationflags"] = _NO_WINDOW

    if run is not subprocess.run:
        res = run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=_NO_WINDOW,
            **({k: v for k, v in extra.items() if k != "creationflags"}),
        )
        if cancel_event is not None and cancel_event.is_set():
            raise OperationCancelledError("Operação cancelada pelo usuário.")
        return res

    proc = popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **extra
    )
    deadline = time.monotonic() + timeout
    while True:
        if cancel_event is not None and cancel_event.is_set():
            _terminate_child(proc)
            raise OperationCancelledError("Operação cancelada pelo usuário.")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _terminate_child(proc)
            raise subprocess.TimeoutExpired(cmd, timeout)
        slice_timeout = min(0.2, remaining)
        try:
            stdout, stderr = proc.communicate(timeout=slice_timeout)
            if cancel_event is not None and cancel_event.is_set():
                raise OperationCancelledError("Operação cancelada pelo usuário.")
            return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
        except subprocess.TimeoutExpired:
            continue


def install(
    tool: str,
    *,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    popen: Callable[..., subprocess.Popen] = subprocess.Popen,
    which: Callable[[str], str | None],
    app_root: Path | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[bool, str]:
    """Baixa e instala pelo winget (fonte oficial da Microsoft). Devolve (ok, mensagem)."""
    pkg = PACKAGES[tool]
    if not has_winget(which):
        return (
            False,
            "O winget (Gerenciador de Pacotes do Windows) não está disponível neste PC.",
        )
    cmd = [
        "winget",
        "install",
        "--id",
        pkg.winget_id,
        "--exact",
        "--source",
        "winget",
        "--accept-package-agreements",
        "--accept-source-agreements",
        "--silent",
        "--disable-interactivity",
    ]
    try:
        p = _run_cancellable(
            cmd,
            timeout=900,
            cancel_event=cancel_event,
            run=run,
            popen=popen,
            encoding="utf-8",
            errors="replace",
        )
    except OperationCancelledError:
        return False, "Instalação cancelada pelo usuário."
    except subprocess.TimeoutExpired:
        return False, "A instalação passou de 15 minutos e foi interrompida."
    except OSError as exc:
        return False, sanitize_text(str(exc))
    refresh_path(app_root)
    if which(tool):
        return True, f"{tool} instalado e encontrado."
    tail = sanitize_text((p.stdout or "")[-200:] + " " + (p.stderr or "")[-200:])
    return (
        False,
        f"O winget terminou (código {p.returncode}), mas o {tool} não apareceu. {tail}".strip(),
    )


def remote_name(drive_remote: str) -> str:
    """'gdrive:Pasta' ou 'gdrive,root_folder_id=x:/' -> 'gdrive'."""
    return drive_remote.split(":", 1)[0].split(",", 1)[0].strip()


def connect_drive(
    drive_remote: str,
    *,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    popen: Callable[..., subprocess.Popen] = subprocess.Popen,
    cancel_event: threading.Event | None = None,
) -> tuple[bool, str]:
    """Cria (ou renova) o remoto do rclone para o Google Drive, somente leitura. Abre o navegador para autorizar."""
    name = remote_name(drive_remote)
    if not name:
        return (
            False,
            "Informe a pasta do Drive na aba Configuração (ex.: gdrive:InstagramStories/Entrada).",
        )
    try:
        lr = _run_cancellable(
            ["rclone", "listremotes"],
            timeout=20,
            cancel_event=cancel_event,
            run=run,
            popen=popen,
        )
        exists = f"{name}:" in (lr.stdout or "").split()
        if exists:
            cmd = ["rclone", "config", "reconnect", f"{name}:", "--auto-confirm"]
        else:
            cmd = ["rclone", "config", "create", name, "drive", "scope=drive.readonly"]
        p = _run_cancellable(
            cmd,
            timeout=300,
            cancel_event=cancel_event,
            run=run,
            popen=popen,
        )
    except OperationCancelledError:
        return False, "Conexão com o Google Drive cancelada pelo usuário."
    except subprocess.TimeoutExpired:
        return False, "A autorização no navegador não terminou em 5 minutos."
    except OSError as exc:
        return False, sanitize_text(str(exc))
    if p.returncode != 0:
        return False, "O rclone não concluiu a autorização: " + sanitize_text(
            (p.stderr or "")[-240:]
        )
    return True, f'Google Drive conectado no remoto "{name}" (somente leitura).'


DRIVE_STEPS = (
    "1. Abra o PowerShell na pasta do app e rode:  rclone config\n"
    "2. n (novo remoto) > nome: gdrive > tipo: drive > deixe client_id e secret em branco\n"
    "   > escopo: 2 (drive.readonly) > use o navegador para autorizar com sua conta Google.\n"
    "3. Na aba Configuração, use a pasta no formato gdrive:InstagramStories/Entrada e salve.\n"
    "4. Volte aqui e clique em Testar tudo."
)
