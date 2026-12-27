"""Sondagem e validação de mídia em passagem única (ffprobe) e geração de thumbnails."""

from __future__ import annotations

import copy
import json
import os
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stories_app.sanitizer import sanitize_text

from .config import RuntimeConfig, get_runtime_config

MEDIA_TARGET_ASPECT_RATIO = 9 / 16
MEDIA_ASPECT_TOLERANCE = 0.08
MEDIA_MIN_DURATION_SECONDS = 1
MEDIA_MAX_DURATION_SECONDS = 60
MEDIA_MAX_SIZE_BYTES = 100 * 1024 * 1024
MEDIA_REQUIRED_CODEC = "h264"

_MEDIA_INSPECT_CACHE_MAX = 256
_MEDIA_INSPECT_LOCK = threading.Lock()
_MEDIA_INSPECT_CACHE: dict[tuple[str, int, int], dict] = {}
_MEDIA_PROBE_CACHE: dict[tuple[str, int, int], dict] = {}


def clear_media_inspect_cache() -> None:
    """Limpa os caches em memória de inspect_media_file e media_probe."""
    with _MEDIA_INSPECT_LOCK:
        _MEDIA_INSPECT_CACHE.clear()
        _MEDIA_PROBE_CACHE.clear()


def _media_cache_key(
    path: Path, st: os.stat_result | None = None
) -> tuple[str, int, int] | None:
    if st is None:
        try:
            st = path.stat()
        except OSError:
            return None
    if not stat.S_ISREG(st.st_mode):
        return None
    try:
        resolved = str(path.resolve())
    except OSError:
        resolved = str(path)
    return (resolved, st.st_mtime_ns, st.st_size)


def _get_cached_probe(cache_key: tuple[str, int, int]) -> dict | None:
    with _MEDIA_INSPECT_LOCK:
        cached = _MEDIA_PROBE_CACHE.get(cache_key)
        return copy.deepcopy(cached) if cached is not None else None


def _put_cached_probe(cache_key: tuple[str, int, int], data: dict) -> None:
    with _MEDIA_INSPECT_LOCK:
        if len(_MEDIA_PROBE_CACHE) >= _MEDIA_INSPECT_CACHE_MAX:
            _MEDIA_PROBE_CACHE.pop(next(iter(_MEDIA_PROBE_CACHE)))
        _MEDIA_PROBE_CACHE[cache_key] = copy.deepcopy(data)


def _copy_media_info(info: dict) -> dict:
    copied = dict(info)
    copied["issues"] = list(info.get("issues") or [])
    return copied


@dataclass(frozen=True)
class MediaProbeMetadata:
    duration: float
    size_bytes: int
    width: int
    height: int
    rotation: int
    codec: str | None
    has_audio: bool


def extract_rotation(video_stream: dict) -> int:
    tags = video_stream.get("tags") or {}
    if "rotate" in tags:
        try:
            return int(float(tags["rotate"]))
        except (TypeError, ValueError):
            pass
    for sd in video_stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                return int(float(sd["rotation"]))
            except (TypeError, ValueError):
                pass
    return 0


def video_display_dimensions(video_stream: dict) -> tuple[int, int, int]:
    width = int(video_stream.get("width") or 0)
    height = int(video_stream.get("height") or 0)
    rotation = extract_rotation(video_stream)
    if abs(rotation) % 180 == 90:
        return height, width, rotation
    return width, height, rotation


def media_probe(path: Path) -> dict:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration,size:stream=codec_name,width,height,codec_type:stream_tags=rotate:stream_side_data=rotation",
            "-of",
            "json",
            str(path),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=35,
    )
    if result.returncode != 0:
        raise RuntimeError("ffprobe rejeitou o arquivo: " + result.stderr[:200])
    return json.loads(result.stdout)


def parse_and_validate_media_probe(
    path: Path | None,
    data: dict[str, Any],
) -> tuple[MediaProbeMetadata, list[str]]:
    """Extrai metadados do ffprobe e aplica os critérios conservadores do projeto."""
    fmt = data.get("format") or {}
    duration = float(fmt.get("duration") or 0.0)
    fallback_size = path.stat().st_size if (path is not None and path.exists()) else 0
    size_bytes = int(fmt.get("size") or fallback_size)
    streams = data.get("streams") or []
    videos = [s for s in streams if s.get("codec_type") == "video"]
    audios = [s for s in streams if s.get("codec_type") == "audio"]

    width = height = rotation = 0
    codec: str | None = None
    if videos:
        v = videos[0]
        raw_codec = v.get("codec_name")
        codec = str(raw_codec) if raw_codec is not None else None
        width, height, rotation = video_display_dimensions(v)

    issues: list[str] = []
    if not videos:
        issues.append("sem faixa de vídeo")
    else:
        if codec != MEDIA_REQUIRED_CODEC:
            issues.append("codec de vídeo não é H.264")
        if (
            not width
            or not height
            or abs(width / height - MEDIA_TARGET_ASPECT_RATIO) > MEDIA_ASPECT_TOLERANCE
        ):
            issues.append("proporção diferente de 9:16")
    if duration < MEDIA_MIN_DURATION_SECONDS or duration > MEDIA_MAX_DURATION_SECONDS:
        issues.append("duração fora da faixa operacional 1–60 s")
    if size_bytes > MEDIA_MAX_SIZE_BYTES:
        issues.append("maior que 100 MiB")

    metadata = MediaProbeMetadata(
        duration=duration,
        size_bytes=size_bytes,
        width=width,
        height=height,
        rotation=rotation,
        codec=codec,
        has_audio=bool(audios),
    )
    return metadata, issues


def validate_probe_data(data: dict, *, path: Path | None = None) -> list[str]:
    """Valida metadados já obtidos pelo ffprobe sem invocar o binário novamente."""
    _, issues = parse_and_validate_media_probe(path, data)
    return issues


def media_probe_and_validate(
    path: Path,
    *,
    probe_data: dict | None = None,
    probe_fn: Callable[[Path], dict] | None = None,
) -> tuple[dict | None, list[str]]:
    """Executa ffprobe no máximo uma vez e retorna (dados_probe, lista_de_problemas)."""
    try:
        if probe_data is not None:
            data = probe_data
        elif probe_fn is None or probe_fn is media_probe:
            cache_key = _media_cache_key(path)
            cached = _get_cached_probe(cache_key) if cache_key is not None else None
            if cached is not None:
                data = cached
            else:
                data = media_probe(path)
                if cache_key is not None:
                    _put_cached_probe(cache_key, data)
        else:
            data = probe_fn(path)
        return data, validate_probe_data(data, path=path)
    except (
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
    ) as exc:
        return None, [str(exc)]


def media_validate(
    path: Path,
    *,
    probe_data: dict | None = None,
    probe_fn: Callable[[Path], dict] | None = None,
) -> list[str]:
    """Critérios conservadores do projeto, não limites garantidos da plataforma."""
    _, issues = media_probe_and_validate(path, probe_data=probe_data, probe_fn=probe_fn)
    return issues


def inspect_media_file(
    path: Path,
    *,
    probe_fn: Callable[[Path], dict] | None = None,
) -> dict:
    """Inspeção somente leitura com ffprobe em passagem única. Nunca altera o original."""
    try:
        st = path.stat()
    except OSError:
        st = None
    if st is None or not stat.S_ISREG(st.st_mode):
        return {
            "checked": False,
            "ok": False,
            "status": "missing",
            "orientation": "desconhecida",
            "width": 0,
            "height": 0,
            "rotation": 0,
            "duration": 0.0,
            "size_bytes": 0,
            "codec": None,
            "has_audio": False,
            "issues": ["Arquivo não encontrado no cache local."],
            "summary": "Arquivo ausente no cache local",
            "needs_framing": False,
        }
    cache_key = _media_cache_key(path, st)
    assert cache_key is not None
    with _MEDIA_INSPECT_LOCK:
        cached = _MEDIA_INSPECT_CACHE.get(cache_key)
    if cached is not None:
        return _copy_media_info(cached)

    try:
        use_default_probe = probe_fn is None or probe_fn is media_probe
        if use_default_probe:
            cached_raw = _get_cached_probe(cache_key)
            if cached_raw is not None:
                data = cached_raw
            else:
                data = media_probe(path)
                _put_cached_probe(cache_key, data)
        else:
            assert probe_fn is not None
            data = probe_fn(path)
        meta, issues = parse_and_validate_media_probe(path, data)
        width, height, rotation = meta.width, meta.height, meta.rotation
        duration, size_bytes, codec = meta.duration, meta.size_bytes, meta.codec
        if width and height:
            if (
                abs(width / height - MEDIA_TARGET_ASPECT_RATIO)
                <= MEDIA_ASPECT_TOLERANCE
            ):
                orientation = "vertical"
            elif width > height:
                orientation = "horizontal"
            elif width == height:
                orientation = "quadrado"
            else:
                orientation = "não 9:16"
        else:
            orientation = "desconhecida"

        only_aspect_issue = bool(issues) and all("9:16" in item for item in issues)
        ok = len(issues) == 0
        status = "ok" if ok else ("warning" if only_aspect_issue else "blocked")
        if ok:
            summary = f"Vídeo vertical · {width} × {height} · {codec.upper() if codec else 'MP4'}"
        elif only_aspect_issue:
            summary = f"Vídeo {orientation} ({width} × {height}) · precisa de enquadramento 9:16 antes do envio"
        else:
            summary = "; ".join(issues)
        result = {
            "checked": True,
            "ok": ok,
            "status": status,
            "orientation": orientation,
            "width": width,
            "height": height,
            "rotation": rotation,
            "duration": duration,
            "size_bytes": size_bytes,
            "codec": codec,
            "has_audio": meta.has_audio,
            "issues": issues,
            "summary": summary,
            "needs_framing": orientation != "vertical",
        }
        with _MEDIA_INSPECT_LOCK:
            if len(_MEDIA_INSPECT_CACHE) >= _MEDIA_INSPECT_CACHE_MAX:
                _MEDIA_INSPECT_CACHE.pop(next(iter(_MEDIA_INSPECT_CACHE)))
            _MEDIA_INSPECT_CACHE[cache_key] = _copy_media_info(result)
        return result
    except (
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
    ) as exc:
        msg = sanitize_text(str(exc))
        return {
            "checked": True,
            "ok": False,
            "status": "blocked",
            "orientation": "desconhecida",
            "width": 0,
            "height": 0,
            "rotation": 0,
            "duration": 0.0,
            "size_bytes": path.stat().st_size if path.exists() else 0,
            "codec": None,
            "has_audio": False,
            "issues": [msg],
            "summary": msg,
            "needs_framing": False,
        }


def _run_ffmpeg_thumbnail_cancellable(
    cmd: list[str],
    dest: Path,
    cancel_event: threading.Event,
) -> None:
    if cancel_event.is_set():
        raise RuntimeError("Geração de prévia cancelada.")
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 90.0
    try:
        while proc.poll() is None:
            if cancel_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
                dest.unlink(missing_ok=True)
                raise RuntimeError("Geração de prévia cancelada.")
            if time.monotonic() >= deadline:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
                dest.unlink(missing_ok=True)
                raise subprocess.TimeoutExpired(cmd, 90)
            time.sleep(0.05)
        _, stderr = proc.communicate(timeout=2.0)
    finally:
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
    if proc.returncode != 0:
        dest.unlink(missing_ok=True)
        raise RuntimeError("Erro ao preparar thumbnail: " + (stderr or "")[-500:])


def make_thumbnail(
    path: Path,
    output_path: Path | None = None,
    *,
    config: RuntimeConfig | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    cfg = config or get_runtime_config()
    dest = output_path or cfg.thumb_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    suffix = dest.suffix or ".jpg"
    tmp_fd = tempfile.NamedTemporaryFile(
        dir=dest.parent,
        prefix=".thumb_",
        suffix=suffix,
        delete=False,
    )
    tmp_path = Path(tmp_fd.name)
    tmp_fd.close()
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(path),
        "-frames:v",
        "1",
        str(tmp_path),
    ]
    try:
        try:
            if cancel_event is not None:
                _run_ffmpeg_thumbnail_cancellable(cmd, tmp_path, cancel_event)
            else:
                subprocess.run(
                    cmd,
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=90,
                )
        except FileNotFoundError as exc:
            raise RuntimeError(
                "FFmpeg não encontrado. Instale FFmpeg e adicione ao PATH."
            ) from exc
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(
                "Erro ao preparar thumbnail: " + exc.stderr[-500:]
            ) from exc
        if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            raise RuntimeError("Não foi possível extrair um quadro do vídeo.")
        os.replace(tmp_path, dest)
    finally:
        tmp_path.unlink(missing_ok=True)
    return dest
