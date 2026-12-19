#!/usr/bin/env python3
"""Fila circular de vídeos para Stories de Instagram pessoal (API NÃO oficial).

Executar a partir de cron ou Agendador de Tarefas:
    python stories.py post --scheduled

Não tenta contornar desafios, limites, 2FA ou verificações de segurança.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

ROOT = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
load_dotenv(ROOT / '.env')
# A bandeja abre no login com o PATH da sessão; ferramentas instaladas depois (winget) ficariam invisíveis.
from stories_app import pipeline  # noqa: E402
from stories_app.tools import hide_child_consoles as _hide_child_consoles  # noqa: E402
from stories_app.tools import refresh_path as _refresh_tools_path  # noqa: E402

_refresh_tools_path(ROOT)
_hide_child_consoles()
# Diretório fixo: rclone sync apaga arquivos do DESTINO ausentes no Drive.
# Nunca apontar o cache para uma pasta pessoal!
VIDEO_DIR = ROOT / 'data' / 'cache'
STATE_DIR = ROOT / 'state'
WORK_DIR = STATE_DIR / 'work'
DRIVE_ENABLED = os.getenv('DRIVE_ENABLED', 'true').lower() in ('1', 'true', 'yes')
DRIVE_REMOTE = os.getenv('DRIVE_REMOTE', 'gdrive:InstagramStories/Entrada')
DB_PATH = STATE_DIR / 'stories.sqlite3'
SESSION_PATH = STATE_DIR / 'session.json'
THUMB_PATH = STATE_DIR / 'thumbnail.jpg'
TIMEZONE = os.getenv('TIMEZONE', 'America/Sao_Paulo')
POST_TIME = os.getenv('POST_TIME', '09:00')

MEDIA_TARGET_ASPECT_RATIO = 9 / 16
MEDIA_ASPECT_TOLERANCE = 0.08
MEDIA_MIN_DURATION_SECONDS = 1
MEDIA_MAX_DURATION_SECONDS = 60
MEDIA_MAX_SIZE_BYTES = 100 * 1024 * 1024
MEDIA_REQUIRED_CODEC = 'h264'


def now_utc() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')


def local_now() -> datetime:
    return datetime.now(ZoneInfo(TIMEZONE))


def utc_to_local_day(iso_utc: str, tz_name: str | None = None) -> str:
    dt = datetime.fromisoformat(iso_utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(ZoneInfo(tz_name or TIMEZONE)).date().isoformat()


def current_profile_name() -> str:
    return os.getenv('IG_USERNAME', '').strip() or 'default'


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def database(path: Path | None = None) -> sqlite3.Connection:
    db_file = path or DB_PATH
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    conn.execute('PRAGMA busy_timeout = 30000')
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS videos (
            id INTEGER PRIMARY KEY,
            sha256 TEXT NOT NULL UNIQUE,
            filename TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            first_seen_at TEXT NOT NULL,
            file_size INTEGER,
            mtime_ns INTEGER
        );
        CREATE TABLE IF NOT EXISTS cycles (
            id INTEGER PRIMARY KEY,
            started_at TEXT NOT NULL,
            completed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS cycle_items (
            cycle_id INTEGER NOT NULL REFERENCES cycles(id),
            video_id INTEGER NOT NULL REFERENCES videos(id),
            position INTEGER NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending','claimed','posted','skipped')),
            posted_at TEXT,
            PRIMARY KEY(cycle_id, video_id)
        );
        CREATE TABLE IF NOT EXISTS attempts (
            id INTEGER PRIMARY KEY,
            local_day TEXT NOT NULL,
            cycle_id INTEGER NOT NULL,
            video_id INTEGER NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('claimed','posted','failed','unknown')),
            started_at TEXT NOT NULL,
            finished_at TEXT,
            story_pk TEXT,
            error TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS uq_one_active_post_per_day
        ON attempts(local_day) WHERE status IN ('claimed', 'posted', 'unknown');
        CREATE TABLE IF NOT EXISTS profile_settings (
            profile TEXT PRIMARY KEY,
            pause_until_day TEXT,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ui_incidents (
            incident_key TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            notified_at TEXT
        );
        CREATE TABLE IF NOT EXISTS sync_metadata (
            id INTEGER PRIMARY KEY CHECK(id = 1),
            last_attempt_at TEXT,
            last_success_at TEXT,
            last_error TEXT,
            stale INTEGER NOT NULL DEFAULT 0
        );
    ''')
    existing_video_cols = {row['name'] for row in conn.execute('PRAGMA table_info(videos)').fetchall()}
    video_migrations = [
        ('file_size', 'INTEGER'),
        ('mtime_ns', 'INTEGER'),
    ]
    for col_name, col_def in video_migrations:
        if col_name not in existing_video_cols:
            conn.execute(f'ALTER TABLE videos ADD COLUMN {col_name} {col_def}')
    existing_cols = {row['name'] for row in conn.execute('PRAGMA table_info(attempts)').fetchall()}
    migrations = [
        ('origin', "TEXT NOT NULL DEFAULT 'legacy'"),
        ('observed_at', 'TEXT'),
        ('observed_local_day', 'TEXT'),
        ('plausible_end_day', 'TEXT'),
        ('resolved_at', 'TEXT'),
        ('resolution_note', 'TEXT'),
        ('framed_copy_sha256', 'TEXT'),
        ('framing_mode', 'TEXT'),
    ]
    for col_name, col_def in migrations:
        if col_name not in existing_cols:
            conn.execute(f'ALTER TABLE attempts ADD COLUMN {col_name} {col_def}')
    conn.execute('''
        CREATE UNIQUE INDEX IF NOT EXISTS uq_one_posted_per_observed_day
        ON attempts(observed_local_day)
        WHERE status = 'posted' AND observed_local_day IS NOT NULL
    ''')
    secondary_indexes = (
        '''
        CREATE INDEX IF NOT EXISTS idx_cycles_open
        ON cycles(id DESC)
        WHERE completed_at IS NULL
        ''',
        '''
        CREATE INDEX IF NOT EXISTS idx_cycle_items_cycle_pos
        ON cycle_items(cycle_id, position)
        ''',
        '''
        CREATE INDEX IF NOT EXISTS idx_cycle_items_cycle_status_pos
        ON cycle_items(cycle_id, status, position)
        ''',
        '''
        CREATE INDEX IF NOT EXISTS idx_attempts_status_id
        ON attempts(status, id DESC)
        ''',
        '''
        CREATE INDEX IF NOT EXISTS idx_attempts_eff_day_id
        ON attempts(COALESCE(observed_local_day, local_day), id DESC)
        ''',
        '''
        CREATE INDEX IF NOT EXISTS idx_attempts_posted_local_day
        ON attempts(local_day, id DESC)
        WHERE status = 'posted' AND observed_local_day IS NULL
        ''',
        '''
        CREATE INDEX IF NOT EXISTS idx_attempts_posted_plausible_day
        ON attempts(plausible_end_day, id DESC)
        WHERE status = 'posted' AND observed_local_day IS NULL AND plausible_end_day IS NOT NULL
        ''',
    )
    for index_ddl in secondary_indexes:
        conn.execute(index_ddl)
    conn.commit()
    return conn


def current_cycle(conn: sqlite3.Connection) -> int | None:
    row = conn.execute('SELECT id FROM cycles WHERE completed_at IS NULL ORDER BY id DESC LIMIT 1').fetchone()
    return row['id'] if row else None


def finish_cycle_if_done(conn: sqlite3.Connection, cycle_id: int) -> None:
    remaining = conn.execute('''SELECT count(*) AS n FROM cycle_items
        WHERE cycle_id=? AND status IN ('pending', 'claimed')''', (cycle_id,)).fetchone()['n']
    if remaining == 0:
        conn.execute('UPDATE cycles SET completed_at=COALESCE(completed_at, ?) WHERE id=?',
                     (now_utc(), cycle_id))


def sync_drive() -> None:
    """Somente Google Drive -> cache reservado. Nunca grava no Drive."""
    if not DRIVE_ENABLED:
        return
    if ':' not in DRIVE_REMOTE or not DRIVE_REMOTE.split(':', 1)[1].strip():
        raise RuntimeError('DRIVE_REMOTE precisa apontar para uma pasta, ex: gdrive:InstagramStories/Entrada')
    target = VIDEO_DIR.resolve()
    if target != (ROOT / 'data' / 'cache').resolve():
        raise RuntimeError('Destino do rclone precisa ser o cache dedicado do projeto.')
    target.mkdir(parents=True, exist_ok=True)
    cmd = ['rclone', 'sync', DRIVE_REMOTE, str(target), '--include', '*.mp4',
           '--include', '*.MP4', '--retries', '1', '--transfers', '2',
           '--checkers', '4', '--fast-list']
    try:
        result = subprocess.run(cmd, check=False, text=True, capture_output=True, timeout=1800)
    except FileNotFoundError as exc:
        raise RuntimeError('rclone não encontrado. Instale e coloque rclone.exe no PATH.') from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('Tempo esgotado ao sincronizar Google Drive.') from exc
    if result.returncode != 0:
        raise RuntimeError('Falha no rclone; fila não foi atualizada: ' + result.stderr[-800:])


def sync_files(conn: sqlite3.Connection, folder: Path | None = None) -> int:
    """Inventaria arquivos MP4 e mantém o ciclo atual congelado.

    Conteúdo novo só entra na próxima rodada, nunca no meio desta.
    """
    target_folder = folder or VIDEO_DIR
    target_folder.mkdir(parents=True, exist_ok=True)
    files = sorted((p for p in target_folder.iterdir() if p.is_file() and p.suffix.lower() == '.mp4'),
                   key=lambda p: p.name.lower())
    existing_rows = conn.execute(
        'SELECT filename, sha256, file_size, mtime_ns FROM videos ORDER BY active DESC, id DESC'
    ).fetchall()
    cached_hashes: dict[tuple[str, int, int], str] = {}
    for row in existing_rows:
        if row['file_size'] is not None and row['mtime_ns'] is not None:
            cached_hashes.setdefault((row['filename'], row['file_size'], row['mtime_ns']), row['sha256'])

    records: list[tuple[str, str, int, int]] = []
    for path in files:
        st = os.stat(path)
        file_size = st.st_size
        mtime_ns = st.st_mtime_ns
        digest = cached_hashes.get((path.name, file_size, mtime_ns))
        if digest is None:
            digest = sha256_file(path)
        records.append((digest, path.name, file_size, mtime_ns))

    with conn:
        conn.execute('UPDATE videos SET active=0')
        seen_at = now_utc()
        for digest, filename, file_size, mtime_ns in records:
            conn.execute('''INSERT INTO videos(sha256, filename, active, first_seen_at, file_size, mtime_ns)
                VALUES(?,?,1,?,?,?) ON CONFLICT(sha256) DO UPDATE
                SET filename=excluded.filename,
                    active=1,
                    file_size=excluded.file_size,
                    mtime_ns=excluded.mtime_ns''',
                (digest, filename, seen_at, file_size, mtime_ns))
        cycle_id = current_cycle(conn)
        if cycle_id is not None:
            conn.execute('''UPDATE cycle_items SET status='skipped'
                WHERE cycle_id=? AND status='pending' AND video_id IN
                (SELECT id FROM videos WHERE active=0)''', (cycle_id,))
            finish_cycle_if_done(conn, cycle_id)
    return len(files)


def ensure_cycle(conn: sqlite3.Connection) -> int | None:
    current = current_cycle(conn)
    if current is not None:
        return current
    rows = conn.execute('SELECT id FROM videos WHERE active=1 ORDER BY id').fetchall()
    # Uma nova permutação realmente aleatória, persistida no banco para estabilidade.
    rows = [row['id'] for row in rows]
    secrets.SystemRandom().shuffle(rows)
    if not rows:
        return None
    cur = conn.execute('INSERT INTO cycles(started_at) VALUES(?)', (now_utc(),))
    cycle_id = cur.lastrowid
    for position, video_id in enumerate(rows, 1):
        conn.execute('INSERT INTO cycle_items(cycle_id,video_id,position,status) VALUES(?,?,?,\'pending\')',
                     (cycle_id, video_id, position))
    return cycle_id


def next_video(conn: sqlite3.Connection, cycle_id: int):
    return conn.execute('''SELECT ci.cycle_id, ci.video_id, v.filename, v.sha256, ci.position
        FROM cycle_items ci JOIN videos v ON v.id=ci.video_id
        WHERE ci.cycle_id=? AND ci.status='pending' AND v.active=1
        ORDER BY ci.position LIMIT 1''', (cycle_id,)).fetchone()


def get_pause_until(conn: sqlite3.Connection, profile: str | None = None) -> str | None:
    prof = profile or current_profile_name()
    row = conn.execute('SELECT pause_until_day FROM profile_settings WHERE profile=?', (prof,)).fetchone()
    if not row or not row['pause_until_day']:
        return None
    return str(row['pause_until_day'])


def claim_one(
    conn: sqlite3.Connection,
    day: str,
    scheduled: bool = False,
    *,
    origin: str | None = None,
    started_at: str | None = None,
    profile: str | None = None,
    allow_during_pause: bool = False,
    framed_copy_sha256: str | None = None,
    framing_mode: str | None = None,
):
    """Reserva o próximo vídeo. Se a aplicação cair, a reserva bloqueará novos posts
    até o usuário conferir o Story e resolver o estado incerto.
    """
    conn.execute('BEGIN IMMEDIATE')
    try:
        stuck = conn.execute('''SELECT id, local_day, status FROM attempts
            WHERE status IN ('claimed', 'unknown') ORDER BY id DESC LIMIT 1''').fetchone()
        if stuck:
            raise RuntimeError(f'Publicação {stuck["id"]} ({stuck["local_day"]}) '
                               f'está {stuck["status"]}. Confira no Instagram e use resolve.')
        pause_until = get_pause_until(conn, profile=profile)
        if pause_until and day < pause_until:
            if scheduled:
                conn.commit()
                return None
            if not allow_during_pause:
                raise RuntimeError(f'Agendamento pausado até {pause_until}. Confirme explicitamente o envio durante a pausa.')
        if pipeline.find_posted_attempt_for_day(conn, day) is not None:
            conn.commit()
            return None
        if scheduled and conn.execute(
            'SELECT 1 FROM attempts WHERE local_day=? OR observed_local_day=? LIMIT 1',
            (day, day),
        ).fetchone() is not None:
            # Uma tentativa automática por dia; login falho não gera loop a cada 10 minutos.
            conn.commit()
            return None
        cycle_id = ensure_cycle(conn)
        if cycle_id is None:
            conn.commit()
            return None
        item = next_video(conn, cycle_id)
        if item is None:
            finish_cycle_if_done(conn, cycle_id)
            conn.commit()
            return None
        resolved_origin = origin or ('scheduled' if scheduled else 'manual')
        cur = conn.execute(
            '''INSERT INTO attempts(
                   local_day, cycle_id, video_id, status, started_at, origin, framed_copy_sha256, framing_mode
               ) VALUES(?,?,?,'claimed',?,?,?,?)''',
            (day, cycle_id, item['video_id'], started_at or now_utc(), resolved_origin, framed_copy_sha256, framing_mode),
        )
        conn.execute('''UPDATE cycle_items SET status='claimed'
            WHERE cycle_id=? AND video_id=? AND status='pending' ''',
            (cycle_id, item['video_id']))
        conn.commit()
        return cur.lastrowid, item
    except Exception:
        conn.rollback()
        raise


def mark_result(
    conn: sqlite3.Connection,
    attempt_id: int,
    status: str,
    story_pk: str | None = None,
    error: str | None = None,
    *,
    observed_at: str | None = None,
    observed_local_day: str | None = None,
    plausible_end_day: str | None = None,
    finished_at: str | None = None,
    resolved_at: str | None = None,
    resolution_note: str | None = None,
) -> None:
    if status not in ('posted', 'failed', 'unknown'):
        raise ValueError('Estado inválido')
    with conn:
        attempt = conn.execute('SELECT * FROM attempts WHERE id=?', (attempt_id,)).fetchone()
        if not attempt or attempt['status'] not in ('claimed', 'unknown'):
            raise ValueError('Tentativa inexistente ou já resolvida')
        fin_at = finished_at or now_utc()
        obs_at = attempt['observed_at']
        obs_day = attempt['observed_local_day']
        plaus_day = plausible_end_day if plausible_end_day is not None else attempt['plausible_end_day']
        if status == 'posted' and (observed_at is not None or observed_local_day is not None):
            obs_at = observed_at or fin_at
            obs_day = observed_local_day or utc_to_local_day(obs_at)
        conn.execute(
            '''UPDATE attempts
               SET status=?, finished_at=?, story_pk=?, error=?,
                   observed_at=?, observed_local_day=?, plausible_end_day=?,
                   resolved_at=COALESCE(?, resolved_at),
                   resolution_note=COALESCE(?, resolution_note)
               WHERE id=?''',
            (
                status,
                fin_at,
                story_pk,
                (error or '')[:1000],
                obs_at,
                obs_day,
                plaus_day,
                resolved_at,
                (resolution_note or '')[:500] if resolution_note is not None else None,
                attempt_id,
            ),
        )
        if status == 'posted':
            conn.execute('''UPDATE cycle_items SET status='posted', posted_at=?
                WHERE cycle_id=? AND video_id=?''',
                (obs_at or fin_at, attempt['cycle_id'], attempt['video_id']))
            finish_cycle_if_done(conn, attempt['cycle_id'])
        elif status == 'failed':
            conn.execute('''UPDATE cycle_items SET status='pending'
                WHERE cycle_id=? AND video_id=?''',
                (attempt['cycle_id'], attempt['video_id']))
        # unknown mantém 'claimed': nenhuma repetição até resolução manual.


def auth_client(*, interactive: bool = False, code_provider=None):
    username = os.getenv('IG_USERNAME', '').strip()
    if not username:
        raise RuntimeError('Configure IG_USERNAME no .env (sem arroba).')
    import keyring
    password = keyring.get_password('InstagramStoriesPessoal', username)
    if not password:
        raise RuntimeError('Senha ausente no Gerenciador de Credenciais. Execute set-password.')
    from instagrapi import (
        Client,  # carregamento tardio permite simular sem acessar Instagram
    )
    from instagrapi.exceptions import TwoFactorRequired
    cl = Client()
    if SESSION_PATH.exists():
        cl.load_settings(SESSION_PATH)
    try:
        cl.login(username, password)
    except TwoFactorRequired:
        if code_provider is not None:
            raw_code = code_provider()
            code = (raw_code or '').strip()
            if not code:
                raise RuntimeError('Código 2FA não informado.')
            cl.login(username, password, verification_code=code)
        else:
            if not interactive or not sys.stdin.isatty():
                raise
            code = getpass.getpass('Código 2FA do Instagram: ').strip()
            if not code:
                raise RuntimeError('Código 2FA não informado.')
            cl.login(username, password, verification_code=code)
    cl.dump_settings(SESSION_PATH)
    try:
        SESSION_PATH.chmod(0o600)
    except OSError:
        pass
    return cl


def make_thumbnail(path: Path, output_path: Path | None = None) -> Path:
    dest = output_path or THUMB_PATH
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-i', str(path),
                        '-frames:v', '1', str(dest)],
                       check=True, capture_output=True, text=True, timeout=90)
    except FileNotFoundError as e:
        raise RuntimeError('FFmpeg não encontrado. Instale FFmpeg e adicione ao PATH.') from e
    except subprocess.CalledProcessError as e:
        raise RuntimeError('Erro ao preparar thumbnail: ' + e.stderr[-500:]) from e
    if not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError('Não foi possível extrair um quadro do vídeo.')
    return dest


def record_sync_status(conn: sqlite3.Connection, success: bool, error: str | None = None, *, when_utc: str | None = None) -> None:
    ts = when_utc or now_utc()
    with conn:
        if success:
            conn.execute(
                '''INSERT INTO sync_metadata(id, last_attempt_at, last_success_at, last_error, stale)
                   VALUES(1, ?, ?, NULL, 0)
                   ON CONFLICT(id) DO UPDATE SET
                     last_attempt_at=excluded.last_attempt_at,
                     last_success_at=excluded.last_success_at,
                     last_error=NULL,
                     stale=0''',
                (ts, ts),
            )
        else:
            conn.execute(
                '''INSERT INTO sync_metadata(id, last_attempt_at, last_success_at, last_error, stale)
                   VALUES(1, ?, NULL, ?, 1)
                   ON CONFLICT(id) DO UPDATE SET
                     last_attempt_at=excluded.last_attempt_at,
                     last_error=excluded.last_error,
                     stale=1''',
                (ts, (error or '')[:500]),
            )


def publish(conn: sqlite3.Connection, scheduled: bool, *, cl_factory=None) -> None:
    moment = local_now()
    if scheduled:
        hour, minute = map(int, POST_TIME.split(':'))
        if (moment.hour, moment.minute) < (hour, minute):
            print(f'Ainda não chegou o horário {POST_TIME} ({TIMEZONE}).')
            return
    pipeline.sync_and_record(
        conn,
        drive_sync_fn=sync_drive,
        sync_files_fn=sync_files,
        record_sync_status_fn=record_sync_status,
        reraise=True,
    )
    start_utc = moment.astimezone(UTC).isoformat(timespec='seconds')
    claim = claim_one(conn, moment.date().isoformat(), scheduled=scheduled, started_at=start_utc)
    if claim is None:
        print('Sem publicação pendente hoje (ou rodada sem vídeos).')
        return
    attempt_id, item = claim
    source = VIDEO_DIR / item['filename']
    print(f'Tentativa {attempt_id}: ciclo {item["cycle_id"]}, arquivo {source.name}')
    result = pipeline.stage_and_upload_attempt(
        conn,
        attempt_id,
        source,
        moment.date().isoformat(),
        work_dir=WORK_DIR,
        local_now_fn=local_now,
        media_validate_fn=media_validate,
        media_probe_fn=media_probe,
        video_display_dimensions_fn=video_display_dimensions,
        make_thumbnail_fn=make_thumbnail,
        mark_result_fn=mark_result,
        auth_client_fn=auth_client,
        cl_factory=cl_factory,
    )
    if result.status == 'failed':
        print(f'PREPARAÇÃO/LOGIN FALHOU: {result.exception}. Nenhum upload iniciado.', file=sys.stderr)
        return
    if result.status == 'unknown':
        print('RESULTADO INCERTO: confira o Story no aplicativo e execute resolve.', file=sys.stderr)
        print(str(result.exception), file=sys.stderr)
        return
    print(f'PUBLICADO: {source.name} | Story ID {result.story_pk} | ciclo {item["cycle_id"]}')


def status(conn: sqlite3.Connection) -> None:
    # Exibe o cache atual sem depender de rede; 'sync' atualiza o cache.
    with conn:
        cycle_id = ensure_cycle(conn)
    total = conn.execute('SELECT count(*) AS n FROM videos WHERE active=1').fetchone()['n']
    print(f'Cache: {VIDEO_DIR}\nVídeos únicos ativos: {total}\nFuso: {TIMEZONE} | Horário: {POST_TIME}')
    if cycle_id:
        rows = conn.execute('''SELECT ci.position, ci.status, v.filename
            FROM cycle_items ci JOIN videos v ON v.id=ci.video_id
            WHERE ci.cycle_id=? ORDER BY ci.position''', (cycle_id,)).fetchall()
        print(f'Ciclo {cycle_id}:')
        for r in rows:
            print(f'  {r["position"]:02d}  {r["status"]:8s}  {r["filename"]}')
    else:
        print('Sem vídeos; não há ciclo aberto.')
    rows = conn.execute('''SELECT a.id, a.local_day, a.status, v.filename, a.story_pk
        FROM attempts a JOIN videos v ON v.id=a.video_id
        ORDER BY a.id DESC LIMIT 5''').fetchall()
    if rows:
        print('Últimas tentativas:')
        for r in rows:
            print(f'  #{r["id"]} {r["local_day"]} {r["status"]}: {r["filename"]} {r["story_pk"] or ""}')


def resolve(conn: sqlite3.Connection, resolution: str, *, attempt_id: int | None = None, observed_local_day: str | None = None) -> None:
    res = pipeline.resolve_uncertain_attempt(
        conn,
        resolution,
        attempt_id=attempt_id,
        observed_local_day=observed_local_day,
        work_dir=WORK_DIR,
        mark_result_fn=mark_result,
        now_utc_fn=now_utc,
    )
    if not res.found:
        print('Não há publicação incerta a resolver.')
        return
    if res.status == 'posted':
        print('Marcado como publicado após sua verificação manual.')
    else:
        print('Marcado como não publicado; vídeo volta à fila.')


def _extract_rotation(video_stream: dict) -> int:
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
    rotation = _extract_rotation(video_stream)
    if abs(rotation) % 180 == 90:
        return height, width, rotation
    return width, height, rotation


def media_probe(path: Path) -> dict:
    result = subprocess.run(
        ['ffprobe', '-v', 'error', '-show_entries',
         'format=duration,size:stream=codec_name,width,height,codec_type:stream_tags=rotate:stream_side_data=rotation',
         '-of', 'json', str(path)], check=False, capture_output=True, text=True, timeout=35)
    if result.returncode != 0:
        raise RuntimeError('ffprobe rejeitou o arquivo: ' + result.stderr[:200])
    return json.loads(result.stdout)


@dataclass(frozen=True)
class MediaProbeMetadata:
    duration: float
    size_bytes: int
    width: int
    height: int
    rotation: int
    codec: str | None
    has_audio: bool


def parse_and_validate_media_probe(
    path: Path,
    data: dict[str, Any],
) -> tuple[MediaProbeMetadata, list[str]]:
    """Extrai metadados do ffprobe e aplica os critérios conservadores do projeto."""
    fmt = data.get('format') or {}
    duration = float(fmt.get('duration') or 0.0)
    size_bytes = int(fmt.get('size') or path.stat().st_size)
    streams = data.get('streams') or []
    videos = [s for s in streams if s.get('codec_type') == 'video']
    audios = [s for s in streams if s.get('codec_type') == 'audio']

    width = height = rotation = 0
    codec: str | None = None
    if videos:
        v = videos[0]
        raw_codec = v.get('codec_name')
        codec = str(raw_codec) if raw_codec is not None else None
        width, height, rotation = video_display_dimensions(v)

    issues: list[str] = []
    if not videos:
        issues.append('sem faixa de vídeo')
    else:
        if codec != MEDIA_REQUIRED_CODEC:
            issues.append('codec de vídeo não é H.264')
        if not width or not height or abs(width / height - MEDIA_TARGET_ASPECT_RATIO) > MEDIA_ASPECT_TOLERANCE:
            issues.append('proporção diferente de 9:16')
    if duration < MEDIA_MIN_DURATION_SECONDS or duration > MEDIA_MAX_DURATION_SECONDS:
        issues.append('duração fora da faixa operacional 1–60 s')
    if size_bytes > MEDIA_MAX_SIZE_BYTES:
        issues.append('maior que 100 MiB')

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


def media_validate(path: Path, *, probe_data: dict[str, Any] | None = None) -> list[str]:
    """Critérios conservadores do projeto, não limites garantidos da plataforma."""
    try:
        data = probe_data if probe_data is not None else media_probe(path)
        _, issues = parse_and_validate_media_probe(path, data)
        return issues
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        return [str(exc)]


def media_check() -> bool:
    files = sorted(p for p in VIDEO_DIR.iterdir() if p.is_file() and p.suffix.lower() == '.mp4') if VIDEO_DIR.is_dir() else []
    if not files:
        print('Nenhum MP4 no cache. Execute sync.')
        return False
    okay = True
    for path in files:
        issues = media_validate(path)
        print(('ERRO ' if issues else 'OK   ') + path.name +
              (': '+ '; '.join(issues) if issues else ''))
        okay = okay and not issues
    return okay


def doctor() -> bool:
    print('DIAGNÓSTICO LOCAL (não realiza publicações nem autenticação):')
    checks = []
    checks.append(('Windows (necessário para o ambiente de produção)', os.name == 'nt'))
    checks.append(('.env existe', (ROOT / '.env').is_file()))
    user = os.getenv('IG_USERNAME', '').strip()
    checks.append(('Usuário do Instagram preenchido', bool(user) and user != 'SEU_USUARIO'))
    checks.append(('Caminho Drive configurado', ':' in DRIVE_REMOTE and bool(DRIVE_REMOTE.split(':', 1)[1].strip())))
    checks.append(('Fuso configurado', TIMEZONE == 'America/Sao_Paulo'))
    for binary in ['rclone','ffmpeg','ffprobe']:
        checks.append((binary + ' no PATH', shutil.which(binary) is not None))
    try:
        import dotenv  # noqa: F401
        import filelock  # noqa: F401
        import instagrapi  # noqa: F401
        import keyring
        import tzdata  # noqa: F401
        checks.append(('Dependências Python instaladas', True))
    except ImportError:
        checks.append(('Dependências Python instaladas', False))
    checks.append(('Pasta de cache pronta', VIDEO_DIR.is_dir()))
    checks.append(('Diretório de estado pronto', STATE_DIR.is_dir()))
    if os.name == 'nt' and user and user != 'SEU_USUARIO':
        try:
            import keyring
            checks.append(('Senha no cofre do usuário atual', bool(keyring.get_password('InstagramStoriesPessoal', user))))
        except Exception:  # noqa: BLE001  # diagnostic: keyring backend errors report missing password
            checks.append(('Senha no cofre do usuário atual', False))
    for name, ok in checks:
        print(('  [OK]   ' if ok else '  [FALTA]') + ' ' + name)
    print('Conta Google e Instagram exigem autorização humana; doctor NÃO as verifica.')
    return all(ok for _,ok in checks)


def main() -> None:
    parser = argparse.ArgumentParser(description='Stories em ciclo para conta pessoal do Instagram.')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('status', help='Mostra o cache, a fila e as últimas tentativas (offline).')
    sub.add_parser('sync', help='Sincroniza o Google Drive e atualiza o inventário (sem postar).')
    sub.add_parser('set-password', help='Armazena senha no Gerenciador de Credenciais do Windows.')
    sub.add_parser('login', help='Testa autenticação e armazena a sessão local.')
    sub.add_parser('doctor', help='Auditoria local de configuração, sem login/publicação.')
    sub.add_parser('preview', help='Exibe próximo vídeo da rodada, sem publicar.')
    sub.add_parser('media-check', help='Valida mídias MP4 locais com ffprobe (sem publicar).')
    p = sub.add_parser('post', help='Publica um único Story (manual ou agendado).')
    p.add_argument('--scheduled', action='store_true', help='Só publica após POST_TIME e tenta no máximo uma vez por dia.')
    r = sub.add_parser('resolve', help='Resolve tentativa cujo resultado é incerto, após conferir no aplicativo.')
    r.add_argument('--id', type=int, default=None, help='ID específico da tentativa incerta.')
    group = r.add_mutually_exclusive_group(required=True)
    group.add_argument('--posted', action='store_true', help='Confirme que o Story apareceu na conta.')
    group.add_argument('--not-posted', action='store_true', help='Confirme que o Story NÃO apareceu.')
    d = sub.add_parser('dashboard', help='Consulta estruturada e somente leitura para o painel (sem efeitos colaterais).')
    d.add_argument('--json', action='store_true', dest='as_json', help='Emite JSON versionado do painel.')
    d.add_argument('--page', type=int, default=1)
    d.add_argument('--page-size', type=int, default=20)
    d.add_argument('--status', default=None)
    d.add_argument('--date', default=None)
    pa = sub.add_parser('pause', help='Pausa publicações agendadas até uma data (YYYY-MM-DD).')
    pa.add_argument('--until', required=True, help='Data de retorno (início do dia selecionado em Brasília).')
    sub.add_parser('resume', help='Retoma agendamento pausado (não publica imediatamente).')
    g = sub.add_parser('gui', help='Abre o painel e ícone na bandeja do Windows (requer PySide6).')
    g.add_argument('--minimized', action='store_true', help='Inicia minimizado na bandeja.')
    g.add_argument('--demo', action='store_true', help='Abre o painel com dados fictícios isolados (sem conta ou mídia real).')
    if getattr(sys, 'frozen', False) and (len(sys.argv) == 1 or sys.argv[1] in ('--demo', '--minimized')):
        # O .exe de bandeja abre o painel por padrão; aceita --demo/--minimized sem o subcomando.
        sys.argv.insert(1, 'gui')
    args = parser.parse_args()
    if args.command == 'gui':
        try:
            from stories_app.ui.app import run_gui
        except ImportError as exc:
            print(f'Interface indisponível (PySide6 opcional não instalado): {exc}', file=sys.stderr)
            sys.exit(2)
        sys.exit(run_gui(minimized=args.minimized, demo=args.demo))
    conn = database()
    try:
        if args.command == 'status':
            status(conn)
        elif args.command == 'doctor':
            if not doctor():
                sys.exit(2)
        elif args.command == 'media-check':
            if not media_check():
                sys.exit(2)
        elif args.command == 'preview':
            with conn:
                cycle_id = ensure_cycle(conn)
            row = next_video(conn, cycle_id) if cycle_id is not None else None
            print('Próximo: '+str(row['filename']) if row else 'Sem vídeo elegível. Faça sync primeiro.')
        elif args.command == 'sync':
            from filelock import FileLock
            with FileLock(str(STATE_DIR / 'process.lock'), timeout=0):
                sync_res = pipeline.sync_and_record(
                    conn,
                    drive_sync_fn=sync_drive,
                    sync_files_fn=sync_files,
                    record_sync_status_fn=record_sync_status,
                    reraise=True,
                )
            print(f'Sincronização concluída: {sync_res.count} arquivos MP4 no cache.')
        elif args.command == 'set-password':
            username = os.getenv('IG_USERNAME', '').strip()
            if not username:
                raise RuntimeError('Informe IG_USERNAME no .env primeiro.')
            import keyring
            password = getpass.getpass('Senha da sua conta (nao sera exibida): ')
            if not password:
                raise RuntimeError('Senha vazia.')
            keyring.set_password('InstagramStoriesPessoal', username, password)
            print('Senha salva no Gerenciador de Credenciais do usuario atual.')
        elif args.command == 'login':
            auth_client(interactive=True)
            print('Login validado e sessão salva localmente.')
        elif args.command == 'post':
            from filelock import FileLock
            with FileLock(str(STATE_DIR / 'process.lock'), timeout=0):
                publish(conn, scheduled=args.scheduled)
        elif args.command == 'resolve':
            resolve(conn, 'posted' if args.posted else 'not-posted', attempt_id=args.id)
        elif args.command == 'dashboard':
            from stories_app.engine import get_dashboard_snapshot
            snap = get_dashboard_snapshot(
                conn,
                page=args.page,
                page_size=args.page_size,
                status_filter=args.status,
                date_filter=args.date,
            )
            if args.as_json:
                print(json.dumps(snap, ensure_ascii=False, indent=2))
            else:
                print(f'Estado: {snap["tray_label"]} | Rodada: {snap["cycle"]["id"] if snap["cycle"] else "não definida"}')
        elif args.command == 'pause':
            from stories_app.engine import set_pause_until
            res = set_pause_until(conn, args.until)
            print(f'Pausado até {res["pause_until_day"]}. Próximo disparo previsto: {res["next_eligible_local"]}.')
        elif args.command == 'resume':
            from stories_app.engine import clear_pause
            clear_pause(conn)
            print('Agendamento retomado (nenhum vídeo publicado pela retomada).')
    except Exception as exc:  # noqa: BLE001  # boundary: CLI top-level error handler
        print(f'ERRO: {exc}', file=sys.stderr)
        sys.exit(1)
    finally:
        conn.close()


if __name__ == '__main__':
    main()
