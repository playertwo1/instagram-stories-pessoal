"""Sondagem e validação de mídia em passagem única (ffprobe) e geração de thumbnails."""
from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

from stories_app.sanitizer import sanitize_text

from .config import RuntimeConfig, get_runtime_config


def extract_rotation(video_stream: dict) -> int:
    tags = video_stream.get('tags') or {}
    if 'rotate' in tags:
        try:
            return int(float(tags['rotate']))
        except (TypeError, ValueError):
            pass
    for sd in video_stream.get('side_data_list') or []:
        if 'rotation' in sd:
            try:
                return int(float(sd['rotation']))
            except (TypeError, ValueError):
                pass
    return 0


def video_display_dimensions(video_stream: dict) -> tuple[int, int, int]:
    width = int(video_stream.get('width') or 0)
    height = int(video_stream.get('height') or 0)
    rotation = extract_rotation(video_stream)
    if abs(rotation) % 180 == 90:
        return height, width, rotation
    return width, height, rotation


def media_probe(path: Path) -> dict:
    result = subprocess.run(
        [
            'ffprobe',
            '-v',
            'error',
            '-show_entries',
            'format=duration,size:stream=codec_name,width,height,codec_type:stream_tags=rotate:stream_side_data=rotation',
            '-of',
            'json',
            str(path),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=35,
    )
    if result.returncode != 0:
        raise RuntimeError('ffprobe rejeitou o arquivo: ' + result.stderr[:200])
    return json.loads(result.stdout)


def validate_probe_data(data: dict, *, path: Path | None = None) -> list[str]:
    """Valida metadados já obtidos pelo ffprobe sem invocar o binário novamente."""
    issues: list[str] = []
    fmt = data.get('format') or {}
    duration = float(fmt.get('duration') or 0)
    fallback_size = path.stat().st_size if (path is not None and path.exists()) else 0
    size = int(fmt.get('size') or fallback_size)
    videos = [s for s in data.get('streams', []) if s.get('codec_type') == 'video']
    if not videos:
        issues.append('sem faixa de vídeo')
    else:
        v = videos[0]
        if v.get('codec_name') != 'h264':
            issues.append('codec de vídeo não é H.264')
        width, height, _ = video_display_dimensions(v)
        if not width or not height or abs(width / height - 9 / 16) > 0.08:
            issues.append('proporção diferente de 9:16')
    if duration < 1 or duration > 60:
        issues.append('duração fora da faixa operacional 1–60 s')
    if size > 100 * 1024 * 1024:
        issues.append('maior que 100 MiB')
    return issues


def media_probe_and_validate(
    path: Path,
    *,
    probe_data: dict | None = None,
    probe_fn: Callable[[Path], dict] | None = None,
) -> tuple[dict | None, list[str]]:
    """Executa ffprobe no máximo uma vez e retorna (dados_probe, lista_de_problemas)."""
    try:
        data = probe_data if probe_data is not None else (probe_fn or media_probe)(path)
        return data, validate_probe_data(data, path=path)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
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
    if not path.is_file():
        return {
            'checked': False,
            'ok': False,
            'status': 'missing',
            'orientation': 'desconhecida',
            'width': 0,
            'height': 0,
            'rotation': 0,
            'duration': 0.0,
            'size_bytes': 0,
            'codec': None,
            'has_audio': False,
            'issues': ['Arquivo não encontrado no cache local.'],
            'summary': 'Arquivo ausente no cache local',
            'needs_framing': False,
        }
    try:
        data = (probe_fn or media_probe)(path)
        fmt = data.get('format') or {}
        duration = float(fmt.get('duration') or 0.0)
        size_bytes = int(fmt.get('size') or path.stat().st_size)
        streams = data.get('streams') or []
        videos = [s for s in streams if s.get('codec_type') == 'video']
        audios = [s for s in streams if s.get('codec_type') == 'audio']
        width = height = rotation = 0
        codec = None
        if videos:
            v = videos[0]
            codec = v.get('codec_name')
            width, height, rotation = video_display_dimensions(v)
        if width and height:
            if abs(width / height - 9 / 16) <= 0.08:
                orientation = 'vertical'
            elif width > height:
                orientation = 'horizontal'
            elif width == height:
                orientation = 'quadrado'
            else:
                orientation = 'não 9:16'
        else:
            orientation = 'desconhecida'

        issues = validate_probe_data(data, path=path)
        only_aspect_issue = (
            bool(issues)
            and all('9:16' in item for item in issues)
            and duration >= 1
            and duration <= 60
            and codec == 'h264'
        )
        ok = len(issues) == 0
        status = 'ok' if ok else ('warning' if only_aspect_issue else 'blocked')
        if ok:
            summary = f'Vídeo vertical · {width} × {height} · {codec.upper() if codec else "MP4"}'
        elif only_aspect_issue:
            summary = f'Vídeo {orientation} ({width} × {height}) · exige enquadramento 9:16 ou ajuste na V2'
        else:
            summary = '; '.join(issues)
        return {
            'checked': True,
            'ok': ok,
            'status': status,
            'orientation': orientation,
            'width': width,
            'height': height,
            'rotation': rotation,
            'duration': duration,
            'size_bytes': size_bytes,
            'codec': codec,
            'has_audio': bool(audios),
            'issues': issues,
            'summary': summary,
            'needs_framing': orientation != 'vertical',
        }
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        msg = sanitize_text(str(exc))
        return {
            'checked': True,
            'ok': False,
            'status': 'blocked',
            'orientation': 'desconhecida',
            'width': 0,
            'height': 0,
            'rotation': 0,
            'duration': 0.0,
            'size_bytes': path.stat().st_size if path.exists() else 0,
            'codec': None,
            'has_audio': False,
            'issues': [msg],
            'summary': msg,
            'needs_framing': False,
        }


def make_thumbnail(
    path: Path,
    output_path: Path | None = None,
    *,
    config: RuntimeConfig | None = None,
) -> Path:
    cfg = config or get_runtime_config()
    dest = output_path or cfg.thumb_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-i', str(path), '-frames:v', '1', str(dest)],
            check=True,
            capture_output=True,
            text=True,
            timeout=90,
        )
    except FileNotFoundError as exc:
        raise RuntimeError('FFmpeg não encontrado. Instale FFmpeg e adicione ao PATH.') from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError('Erro ao preparar thumbnail: ' + exc.stderr[-500:]) from exc
    if not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError('Não foi possível extrair um quadro do vídeo.')
    return dest
