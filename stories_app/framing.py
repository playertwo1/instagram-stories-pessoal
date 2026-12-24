"""Enquadramento 9:16 (V2) com renderização local em cópia temporária via FFmpeg."""

from __future__ import annotations

import queue
import shutil
import stat
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from .core.config import get_runtime_config
from .core.queries import sha256_file
from .engine import inspect_media_file

TARGET_WIDTH = 1080
TARGET_HEIGHT = 1920
DEFAULT_BG_COLOR = "#11121B"
FRAMED_DIR = get_runtime_config().work_dir / "framed"
DEFAULT_RENDER_TIMEOUT = 300.0  # segundos; folgado para vídeos de até 60 s
STDERR_TAIL_CHARS = 64 * 1024


@dataclass
class FramedCopyResult:
    copy_path: Path
    copy_sha256: str
    original_sha256: str
    mode: str
    offset: float
    width: int
    height: int
    duration: float
    has_audio: bool


def build_ffmpeg_filter(
    mode: str, offset: float = 0.0, *, bg_color: str = DEFAULT_BG_COLOR
) -> str:
    """Gera filtro FFmpeg 1080x1920 para 'fit' (Encaixar) ou 'fill' (Preencher)."""
    clamped = max(-1.0, min(1.0, float(offset)))
    ratio = (clamped + 1.0) / 2.0
    if mode == "fit":
        return (
            f"scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=decrease,"
            f"pad={TARGET_WIDTH}:{TARGET_HEIGHT}:(ow-iw)/2:(oh-ih)/2:color={bg_color},"
            "setsar=1,fps=30"
        )
    if mode == "fill":
        return (
            f"scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={TARGET_WIDTH}:{TARGET_HEIGHT}:(iw-{TARGET_WIDTH})*{ratio:.4f}:(ih-{TARGET_HEIGHT})*{ratio:.4f},"
            "setsar=1,fps=30"
        )
    raise ValueError(f"Modo de enquadramento inválido: {mode}")


def compute_crop_rect(src_w: int, src_h: int, mode: str, offset: float = 0.0) -> dict:
    """Calcula retângulos de prévia 9:16 para exibição na UI."""
    if src_w <= 0 or src_h <= 0:
        return {
            "mode": mode,
            "scale": 1.0,
            "crop_x": 0.0,
            "crop_y": 0.0,
            "crop_w": 1.0,
            "crop_h": 1.0,
        }
    target_ratio = TARGET_WIDTH / TARGET_HEIGHT
    src_ratio = src_w / src_h
    clamped = max(-1.0, min(1.0, float(offset)))
    ratio = (clamped + 1.0) / 2.0
    if mode == "fit":
        return {
            "mode": "fit",
            "src_ratio": src_ratio,
            "target_ratio": target_ratio,
            "offset": clamped,
        }
    if src_ratio > target_ratio:
        visible_w_frac = target_ratio / src_ratio
        crop_x = (1.0 - visible_w_frac) * ratio
        return {
            "mode": "fill",
            "crop_x": crop_x,
            "crop_y": 0.0,
            "crop_w": visible_w_frac,
            "crop_h": 1.0,
            "offset": clamped,
        }
    visible_h_frac = src_ratio / target_ratio
    crop_y = (1.0 - visible_h_frac) * ratio
    return {
        "mode": "fill",
        "crop_x": 0.0,
        "crop_y": crop_y,
        "crop_w": 1.0,
        "crop_h": visible_h_frac,
        "offset": clamped,
    }


def _drain_stderr(stream: IO[str], tail: deque[str]) -> None:
    """Lê o stderr até o fim, guardando em ``tail`` só os últimos caracteres."""
    size = 0
    for chunk in iter(lambda: stream.readline(4096), ""):
        tail.append(chunk)
        size += len(chunk)
        while size > STDERR_TAIL_CHARS:
            size -= len(tail.popleft())


def _queue_lines(stream: IO[str], lines: queue.Queue[str]) -> None:
    for line in iter(stream.readline, ""):
        lines.put(line)


def _stop_process(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def _discard(path: Path) -> None:
    """Apaga a cópia temporária sem esconder o erro que motivou o descarte."""
    for _ in range(5):
        try:
            path.unlink(missing_ok=True)
            return
        except OSError:  # no Windows o arquivo pode seguir em uso por um instante
            time.sleep(0.2)


def render_framed_copy(
    source_path: Path,
    mode: str,
    offset: float = 0.0,
    *,
    out_dir: Path | None = None,
    original_sha256: str | None = None,
    progress_cb: Callable[[int], None] | None = None,
    cancel_event: threading.Event | None = None,
    disk_usage_fn: Callable[[Path], object] | None = None,
    timeout: float | None = DEFAULT_RENDER_TIMEOUT,
) -> FramedCopyResult:
    """Renderiza cópia local 1080x1920 em segundo plano sem modificar o original."""
    try:
        src_stat_before = source_path.stat()
    except OSError:
        src_stat_before = None
    if src_stat_before is None or not stat.S_ISREG(src_stat_before.st_mode):
        raise RuntimeError("Arquivo original não encontrado no cache local.")
    src_fingerprint_before = (src_stat_before.st_size, src_stat_before.st_mtime_ns)

    orig_sha = original_sha256 or sha256_file(source_path)
    meta = inspect_media_file(source_path)
    if meta["duration"] <= 0 or meta["width"] <= 0 or meta["height"] <= 0:
        raise RuntimeError("Não foi possível ler metadados do vídeo original.")
    if meta["duration"] < 1 or meta["duration"] > 60:
        raise RuntimeError(
            "Duração fora da faixa operacional 1–60 s; não é possível enquadrar."
        )

    target_dir = out_dir or FRAMED_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    # Checagem conservadora de espaço em disco antes de iniciar o render.
    src_size = src_stat_before.st_size
    min_required = max(50 * 1024 * 1024, src_size * 2)
    usage = (disk_usage_fn or shutil.disk_usage)(target_dir)
    if getattr(usage, "free", 0) < min_required:
        raise RuntimeError("Espaço insuficiente em disco para gerar a cópia local.")

    stamp = int(time.time() * 1000)
    out_path = target_dir / f"{orig_sha[:12]}_{mode}_{stamp}.mp4"
    vf = build_ffmpeg_filter(mode, offset)
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source_path),
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
    ]
    if meta["has_audio"]:
        cmd.extend(["-c:a", "aac", "-b:a", "128k"])
    else:
        cmd.append("-an")
    cmd.extend(
        ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(out_path)]
    )

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "FFmpeg não encontrado. Instale FFmpeg e adicione ao PATH."
        ) from exc

    total_us = max(1, int(meta["duration"] * 1_000_000))
    cancelled = timed_out = completed = False
    stderr_tail: deque[str] = deque()
    lines: queue.Queue[str] = queue.Queue()
    readers: list[tuple[threading.Thread, IO[str]]] = []
    try:
        assert proc.stdout is not None and proc.stderr is not None
        # Os dois pipes são lidos em threads: um pipe cheio trava o FFmpeg, e readline() bloqueia.
        for target, stream, sink in (
            (_queue_lines, proc.stdout, lines),
            (_drain_stderr, proc.stderr, stderr_tail),
        ):
            reader = threading.Thread(target=target, args=(stream, sink), daemon=True)
            reader.start()
            readers.append((reader, stream))

        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            if (
                deadline is not None
                and time.monotonic() >= deadline
                and proc.poll() is None
            ):
                timed_out = True
                break
            try:
                line = lines.get(timeout=0.1).strip()
            except queue.Empty:
                if proc.poll() is not None:
                    break
                continue
            if line.startswith("out_time_us="):
                try:
                    out_us = int(line.split("=", 1)[1])
                    pct = max(0, min(99, int((out_us / total_us) * 100)))
                    if progress_cb is not None:
                        progress_cb(pct)
                except ValueError:
                    pass
        _stop_process(proc)
        rc = proc.wait(timeout=5)
        completed = True
    finally:
        _stop_process(proc)
        for reader, stream in readers:
            reader.join(timeout=5)
            # Fechar um pipe com leitura pendente bloquearia; nesse caso a thread daemon fica.
            if not reader.is_alive():
                stream.close()
        if not completed:
            _discard(out_path)

    stderr_text = "".join(stderr_tail.copy())

    if cancelled:
        _discard(out_path)
        raise RuntimeError("Renderização cancelada pelo usuário.")

    if timed_out:
        _discard(out_path)
        detail = f" {stderr_text[-300:]}" if stderr_text else ""
        raise RuntimeError(
            "A renderização da cópia local passou do tempo limite e foi interrompida."
            + detail
        )

    if rc != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
        _discard(out_path)
        raise RuntimeError(
            "Falha ao gerar cópia local: " + (stderr_text[-300:] or f"código {rc}")
        )

    # Garante que o original não foi substituído durante o render.
    try:
        src_stat_after = source_path.stat()
    except OSError:
        src_stat_after = None
    if src_stat_after is None or not stat.S_ISREG(src_stat_after.st_mode):
        _discard(out_path)
        raise RuntimeError(
            "O arquivo original mudou durante o processamento. Cópia descartada."
        )
    if (
        src_stat_after.st_size,
        src_stat_after.st_mtime_ns,
    ) != src_fingerprint_before and sha256_file(source_path) != orig_sha:
        _discard(out_path)
        raise RuntimeError(
            "O arquivo original mudou durante o processamento. Cópia descartada."
        )

    # Valida a cópia gerada com ffprobe em passagem única.
    out_meta = inspect_media_file(out_path)
    issues = out_meta["issues"]
    if issues:
        _discard(out_path)
        raise RuntimeError("Cópia gerada reprovada na validação: " + "; ".join(issues))
    if out_meta["width"] != TARGET_WIDTH or out_meta["height"] != TARGET_HEIGHT:
        _discard(out_path)
        raise RuntimeError(
            f"Dimensões inesperadas na cópia: {out_meta['width']}x{out_meta['height']}."
        )
    if meta["has_audio"] and not out_meta["has_audio"]:
        _discard(out_path)
        raise RuntimeError("A cópia gerada perdeu a faixa de áudio original.")

    if progress_cb is not None:
        progress_cb(100)

    return FramedCopyResult(
        copy_path=out_path,
        copy_sha256=sha256_file(out_path),
        original_sha256=orig_sha,
        mode=mode,
        offset=max(-1.0, min(1.0, float(offset))),
        width=out_meta["width"],
        height=out_meta["height"],
        duration=out_meta["duration"],
        has_audio=out_meta["has_audio"],
    )


def cleanup_abandoned_copies(
    framed_dir: Path | None = None,
    *,
    protected_paths: set[Path] | None = None,
    protected_hashes: set[str] | None = None,
    max_age_seconds: float = 24 * 3600,
    max_keep: int = 5,
    now_ts: float | None = None,
) -> list[Path]:
    """Remove cópias temporárias abandonadas protegendo arquivos em uso ou em envio.

    ``protected_hashes`` deve conter hashes SHA-256 dos vídeos originais,
    correspondentes ao prefixo ``{orig_sha[:12]}_`` gerado por ``render_framed_copy``.
    """
    target = framed_dir or FRAMED_DIR
    if not target.is_dir():
        return []
    prot_resolved = {p.resolve() for p in (protected_paths or set()) if p}
    prot_prefixes = tuple(f"{h[:12]}_" for h in (protected_hashes or set()) if h)
    current_time = now_ts if now_ts is not None else time.time()

    candidates = sorted(
        (p for p in target.iterdir() if p.is_file() and p.suffix.lower() == ".mp4"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    removed: list[Path] = []
    kept = 0
    for path in candidates:
        if path.resolve() in prot_resolved:
            continue
        if prot_prefixes and path.name.startswith(prot_prefixes):
            continue
        age = current_time - path.stat().st_mtime
        if age > max_age_seconds or kept >= max_keep:
            try:
                path.unlink(missing_ok=True)
                removed.append(path)
            except OSError:
                pass
        else:
            kept += 1
    return removed
