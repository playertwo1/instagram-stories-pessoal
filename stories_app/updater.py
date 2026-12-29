"""Procura, baixa e aplica atualizações publicadas nas Releases do GitHub (sem dependência do Qt).

Regras de segurança:
- só aceita o instalador publicado no próprio repositório, por HTTPS;
- o SHA-256 precisa constar em `SHA256SUMS.txt` (e bater com o digest da API, quando existir);
- nunca instala enquanto um envio ou sincronização segura `state/process.lock`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO = "playertwo1/instagram-stories-pessoal"
LATEST_API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{REPO}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
CHECKSUMS_NAME = "SHA256SUMS.txt"
CHECK_INTERVAL = timedelta(hours=24)
STATE_FILE_NAME = "update.json"
HANDOFF_FILE_NAME = "update_handoff.json"
HANDOFF_FAILED_MARKER = "update_handoff_failed.txt"

_VERSION_FILE = Path(__file__).with_name("_build_version.txt")
_VERSION_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
_MAX_METADATA_BYTES = 5 * 1024 * 1024
_MAX_INSTALLER_BYTES = 1024 * 1024 * 1024
_CHUNK = 256 * 1024
_TIMEOUT_SECONDS = 20

Opener = Callable[..., object]


class UpdateError(RuntimeError):
    """Falha de atualização com mensagem pronta para a pessoa usuária."""


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    installer_name: str
    installer_url: str
    size: int
    sha256: str


def current_version() -> str:
    """Versão gravada no build; `dev` ao rodar pelo código-fonte."""
    try:
        return _VERSION_FILE.read_text(encoding="utf-8").strip() or "dev"
    except OSError:
        return "dev"


def parse_version(text: str) -> tuple[int, int, int] | None:
    """Aceita apenas versões estáveis `vX.Y.Z`; qualquer outra coisa devolve None."""
    match = _VERSION_RE.fullmatch(text.strip())
    if match is None:
        return None
    return int(match[1]), int(match[2]), int(match[3])


def can_self_update() -> bool:
    """Só o executável empacotado, no Windows e com versão estável, se atualiza sozinho."""
    return (
        sys.platform == "win32"
        and bool(getattr(sys, "frozen", False))
        and parse_version(current_version()) is not None
    )


def _open(url: str, opener: Opener | None):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "StoriesPessoal-Updater",
            "Accept": "application/vnd.github+json"
            if url.startswith("https://api.github.com/")
            else "*/*",
        },
    )
    return (opener or urllib.request.urlopen)(request, timeout=_TIMEOUT_SECONDS)


def _network_error(exc: Exception) -> UpdateError:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (403, 429):
            return UpdateError(
                "O GitHub limitou as consultas por agora. Tente de novo mais tarde."
            )
        return UpdateError(f"O GitHub respondeu com erro {exc.code}.")
    return UpdateError("Não foi possível falar com o GitHub. Verifique a internet.")


def _read_small(url: str, opener: Opener | None) -> bytes:
    try:
        with _open(url, opener) as response:
            data = response.read(_MAX_METADATA_BYTES + 1)
    except (OSError, ValueError) as exc:
        raise _network_error(exc) from exc
    if len(data) > _MAX_METADATA_BYTES:
        raise UpdateError("Resposta inesperada do GitHub.")
    return data


def _checksum_for(sums: str, name: str) -> str | None:
    for line in sums.splitlines():
        parts = line.strip().split(maxsplit=1)
        if len(parts) == 2 and parts[1].lstrip("*") == name:
            digest = parts[0].lower()
            return digest if re.fullmatch(r"[0-9a-f]{64}", digest) else None
    return None


def check_for_update(
    installed: str | None = None, *, opener: Opener | None = None
) -> UpdateInfo | None:
    """Consulta a última release estável. Devolve None quando não há versão mais nova."""
    current = parse_version(installed if installed is not None else current_version())
    if current is None:
        return None
    try:
        release = json.loads(_read_small(LATEST_API_URL, opener))
        tag = str(release["tag_name"])
        assets = {str(asset["name"]): asset for asset in release["assets"]}
    except (ValueError, KeyError, TypeError) as exc:
        raise UpdateError("Resposta inesperada do GitHub.") from exc

    latest = parse_version(tag)
    if (
        latest is None
        or latest <= current
        or release.get("draft")
        or release.get("prerelease")
    ):
        return None

    name = f"StoriesPessoal-Setup-{tag}.exe"
    installer, sums = assets.get(name), assets.get(CHECKSUMS_NAME)
    if installer is None or sums is None:
        # Release ainda sendo publicada ou sem instalador: tenta de novo na próxima consulta.
        return None
    url = str(installer.get("browser_download_url") or "")
    sums_url = str(sums.get("browser_download_url") or "")
    size = installer.get("size")
    if (
        not url.startswith(DOWNLOAD_PREFIX)
        or not sums_url.startswith(DOWNLOAD_PREFIX)
        or not isinstance(size, int)
        or not 0 < size <= _MAX_INSTALLER_BYTES
    ):
        raise UpdateError("A release tem um instalador inválido.")
    digest = _checksum_for(
        _read_small(sums_url, opener).decode("utf-8", errors="replace"), name
    )
    api_digest = str(installer.get("digest") or "").lower()
    if digest is None or (
        api_digest.startswith("sha256:") and api_digest != f"sha256:{digest}"
    ):
        raise UpdateError("A release não tem uma soma de verificação confiável.")
    return UpdateInfo(tag, name, url, size, digest)


def format_size(num_bytes: int) -> str:
    """Formata tamanho de arquivo em KB/MB legível para exibição no painel."""
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    return f"{max(1, round(num_bytes / 1024))} KB"


def _sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def download_installer(
    info: UpdateInfo,
    dest_dir: Path | None = None,
    *,
    opener: Opener | None = None,
    cancelled: Callable[[], bool] = lambda: False,
    on_progress: Callable[[int, int], None] | None = None,
) -> Path:
    """Baixa para arquivo temporário e só entrega o instalador se tamanho e SHA-256 baterem."""
    folder = dest_dir or Path(tempfile.gettempdir()) / "StoriesPessoal-Update"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / info.installer_name
    if (
        target.is_file()
        and target.stat().st_size == info.size
        and _sha256(target) == info.sha256
    ):
        if on_progress is not None:
            on_progress(info.size, info.size)
        return target

    partial = target.with_suffix(".part")
    hasher, received = hashlib.sha256(), 0
    try:
        try:
            with (
                _open(info.installer_url, opener) as response,
                partial.open("wb") as out,
            ):
                while chunk := response.read(_CHUNK):
                    if cancelled():
                        raise UpdateError("Atualização cancelada.")
                    received += len(chunk)
                    if received > info.size:
                        break
                    hasher.update(chunk)
                    out.write(chunk)
                    if on_progress is not None:
                        on_progress(received, info.size)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise _network_error(exc) from exc
        except OSError as exc:
            raise UpdateError(
                "Não foi possível gravar a atualização no disco."
            ) from exc
        if received != info.size or hasher.hexdigest() != info.sha256:
            raise UpdateError(
                "O arquivo baixado não confere com o publicado e foi descartado."
            )
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target


def engine_is_idle(lock_path: Path) -> bool:
    """True quando nenhum envio/sincronização (painel, CLI ou agendador) está em andamento."""
    from filelock import FileLock, Timeout

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(str(lock_path), timeout=0):
            return True
    except Timeout:
        return False


def installer_command(installer: Path, app_dir: Path) -> list[str]:
    return [
        str(installer),
        "/SILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/RELAUNCH=1",
        f"/DIR={app_dir}",
    ]


def _clean_environment() -> dict[str, str]:
    # Sem isto o app reaberto pelo instalador herdaria a pasta temporária do PyInstaller atual.
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(("_PYI_", "_MEIPASS"))
    }
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def launch_installer(
    installer: Path,
    info: UpdateInfo,
    app_dir: Path,
    *,
    popen: Callable[..., object] = subprocess.Popen,
) -> None:
    """Confere o hash de novo e inicia o instalador, que espera o painel fechar."""
    if not installer.is_file() or _sha256(installer) != info.sha256:
        raise UpdateError("O instalador baixado foi alterado e não será executado.")
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        import ctypes

        ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        popen(
            installer_command(installer, app_dir),
            env=_clean_environment(),
            cwd=str(installer.parent),
            close_fds=True,
        )
    except OSError as exc:
        raise UpdateError("O Windows não conseguiu abrir o instalador.") from exc


class UpdatePreferences:
    """Preferência e horário da última consulta, em `state/update.json`."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.auto_check = True
        self.last_check: datetime | None = None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.auto_check = data.get("auto_check") is not False
            stamp = datetime.fromisoformat(data["last_check"])
            self.last_check = stamp if stamp.tzinfo is not None else None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

    def save(self) -> None:
        payload = {
            "auto_check": self.auto_check,
            "last_check": self.last_check.isoformat() if self.last_check else None,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, self.path)

    def is_due(self, now: datetime | None = None) -> bool:
        if not self.auto_check:
            return False
        moment = now or datetime.now(UTC)
        return (
            self.last_check is None
            or self.last_check > moment
            or moment - self.last_check >= CHECK_INTERVAL
        )

    def mark_checked(self, now: datetime | None = None) -> None:
        self.last_check = now or datetime.now(UTC)
        self.save()


def write_handoff_state(state_dir: Path, info: UpdateInfo, installer: Path) -> None:
    """Registra metadados da atualização antes de iniciar o instalador."""
    state_dir.mkdir(parents=True, exist_ok=True)
    target = state_dir / HANDOFF_FILE_NAME
    payload = {
        "version": info.version,
        "installer_name": info.installer_name,
        "installer_url": info.installer_url,
        "size": info.size,
        "sha256": info.sha256,
        "installer_path": str(installer),
    }
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, target)


def clear_handoff_state(state_dir: Path) -> None:
    """Remove marcadores temporários de entrega ao instalador."""
    for name in (HANDOFF_FAILED_MARKER, HANDOFF_FILE_NAME):
        try:
            (state_dir / name).unlink(missing_ok=True)
        except OSError:
            pass


def consume_handoff_failure(state_dir: Path) -> dict[str, object] | None:
    """Se o instalador sinalizou falha ao reabrir o painel, consome o marcador e devolve os dados."""
    marker = state_dir / HANDOFF_FAILED_MARKER
    if not marker.is_file():
        return None
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        pass
    handoff_file = state_dir / HANDOFF_FILE_NAME
    version = ""
    installer_path: Path | None = None
    info: UpdateInfo | None = None
    try:
        data = json.loads(handoff_file.read_text(encoding="utf-8"))
        version = str(data.get("version") or "")
        raw_path = str(data.get("installer_path") or "")
        if raw_path:
            installer_path = Path(raw_path)
        if (
            version
            and data.get("installer_name")
            and data.get("installer_url")
            and isinstance(data.get("size"), int)
            and data.get("sha256")
        ):
            info = UpdateInfo(
                version=version,
                installer_name=str(data["installer_name"]),
                installer_url=str(data["installer_url"]),
                size=int(data["size"]),
                sha256=str(data["sha256"]),
            )
    except (OSError, ValueError, TypeError, KeyError):
        pass
    try:
        handoff_file.unlink(missing_ok=True)
    except OSError:
        pass
    return {"version": version, "installer_path": installer_path, "info": info}
