#!/usr/bin/env python3
"""Fila circular de vídeos para Stories de Instagram pessoal (API NÃO oficial).

Executar a partir de cron ou Agendador de Tarefas:
    python stories.py post --scheduled

Não tenta contornar desafios, limites, 2FA ou verificações de segurança.
"""
from __future__ import annotations

import argparse
import hashlib
import getpass
import os
import secrets
import shutil
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / '.env')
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


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def local_now() -> datetime:
    return datetime.now(ZoneInfo(TIMEZONE))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def database(path: Path = DB_PATH) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    conn.execute('PRAGMA busy_timeout = 30000')
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS videos (
            id INTEGER PRIMARY KEY,
            sha256 TEXT NOT NULL UNIQUE,
            filename TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            first_seen_at TEXT NOT NULL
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
    ''')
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
        result = subprocess.run(cmd, text=True, capture_output=True, timeout=1800)
    except FileNotFoundError as exc:
        raise RuntimeError('rclone não encontrado. Instale e coloque rclone.exe no PATH.') from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('Tempo esgotado ao sincronizar Google Drive.') from exc
    if result.returncode != 0:
        raise RuntimeError('Falha no rclone; fila não foi atualizada: ' + result.stderr[-800:])


def sync_files(conn: sqlite3.Connection, folder: Path = VIDEO_DIR) -> int:
    """Inventaria arquivos MP4 e mantém o ciclo atual congelado.

    Conteúdo novo só entra na próxima rodada, nunca no meio desta.
    """
    folder.mkdir(parents=True, exist_ok=True)
    files = sorted((p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == '.mp4'),
                   key=lambda p: p.name.lower())
    with conn:
        conn.execute('UPDATE videos SET active=0')
        for path in files:
            conn.execute('''INSERT INTO videos(sha256, filename, active, first_seen_at)
                VALUES(?,?,1,?) ON CONFLICT(sha256) DO UPDATE
                SET filename=excluded.filename, active=1''',
                (sha256_file(path), path.name, now_utc()))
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
    return conn.execute('''SELECT ci.cycle_id, ci.video_id, v.filename, ci.position
        FROM cycle_items ci JOIN videos v ON v.id=ci.video_id
        WHERE ci.cycle_id=? AND ci.status='pending' AND v.active=1
        ORDER BY ci.position LIMIT 1''', (cycle_id,)).fetchone()


def claim_one(conn: sqlite3.Connection, day: str, scheduled: bool = False):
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
        existing = conn.execute('SELECT status FROM attempts WHERE local_day=? ORDER BY id DESC',
                                (day,)).fetchall()
        if any(r['status'] == 'posted' for r in existing):
            conn.commit()
            return None
        if scheduled and existing:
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
        cur = conn.execute('''INSERT INTO attempts(local_day,cycle_id,video_id,status,started_at)
            VALUES(?,?,?,'claimed',?)''', (day, cycle_id, item['video_id'], now_utc()))
        conn.execute('''UPDATE cycle_items SET status='claimed'
            WHERE cycle_id=? AND video_id=? AND status='pending' ''',
            (cycle_id, item['video_id']))
        conn.commit()
        return cur.lastrowid, item
    except Exception:
        conn.rollback()
        raise


def mark_result(conn: sqlite3.Connection, attempt_id: int, status: str,
                story_pk: str | None = None, error: str | None = None) -> None:
    if status not in ('posted', 'failed', 'unknown'):
        raise ValueError('Estado inválido')
    with conn:
        attempt = conn.execute('SELECT * FROM attempts WHERE id=?', (attempt_id,)).fetchone()
        if not attempt or attempt['status'] not in ('claimed', 'unknown'):
            raise ValueError('Tentativa inexistente ou já resolvida')
        conn.execute('''UPDATE attempts SET status=?, finished_at=?, story_pk=?, error=? WHERE id=?''',
                     (status, now_utc(), story_pk, (error or '')[:1000], attempt_id))
        if status == 'posted':
            conn.execute('''UPDATE cycle_items SET status='posted', posted_at=?
                WHERE cycle_id=? AND video_id=?''',
                (now_utc(), attempt['cycle_id'], attempt['video_id']))
            finish_cycle_if_done(conn, attempt['cycle_id'])
        elif status == 'failed':
            conn.execute('''UPDATE cycle_items SET status='pending'
                WHERE cycle_id=? AND video_id=?''',
                (attempt['cycle_id'], attempt['video_id']))
        # unknown mantém 'claimed': nenhuma repetição até resolução manual.


def auth_client():
    username = os.getenv('IG_USERNAME', '').strip()
    if not username:
        raise RuntimeError('Configure IG_USERNAME no .env (sem arroba).')
    import keyring
    password = keyring.get_password('InstagramStoriesPessoal', username)
    if not password:
        raise RuntimeError('Senha ausente no Gerenciador de Credenciais. Execute set-password.')
    from instagrapi import Client  # carregamento tardio permite simular sem acessar Instagram
    cl = Client()
    if SESSION_PATH.exists():
        cl.load_settings(SESSION_PATH)
    cl.login(username, password)
    cl.dump_settings(SESSION_PATH)
    try:
        SESSION_PATH.chmod(0o600)
    except OSError:
        pass
    return cl


def make_thumbnail(path: Path) -> Path:
    try:
        subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-i', str(path),
                        '-frames:v', '1', str(THUMB_PATH)],
                       check=True, capture_output=True, text=True, timeout=90)
    except FileNotFoundError as e:
        raise RuntimeError('FFmpeg não encontrado. Instale FFmpeg e adicione ao PATH.') from e
    except subprocess.CalledProcessError as e:
        raise RuntimeError('Erro ao preparar thumbnail: ' + e.stderr[-500:]) from e
    if not THUMB_PATH.exists() or THUMB_PATH.stat().st_size == 0:
        raise RuntimeError('Não foi possível extrair um quadro do vídeo.')
    return THUMB_PATH


def publish(conn: sqlite3.Connection, scheduled: bool) -> None:
    moment = local_now()
    if scheduled:
        hour, minute = map(int, POST_TIME.split(':'))
        if (moment.hour, moment.minute) < (hour, minute):
            print(f'Ainda não chegou o horário {POST_TIME} ({TIMEZONE}).')
            return
    sync_drive()
    sync_files(conn)
    claim = claim_one(conn, moment.date().isoformat(), scheduled=scheduled)
    if claim is None:
        print('Sem publicação pendente hoje (ou rodada sem vídeos).')
        return
    attempt_id, item = claim
    source = VIDEO_DIR / item['filename']
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    staged = WORK_DIR / f'{attempt_id}.mp4'
    print(f'Tentativa {attempt_id}: ciclo {item["cycle_id"]}, arquivo {source.name}')
    try:
        shutil.copy2(source, staged)
        problems = media_validate(staged)
        if problems:
            raise RuntimeError('Vídeo fora do perfil recomendado: ' + '; '.join(problems))
        thumbnail = make_thumbnail(staged)
        cl = auth_client()
    except Exception as exc:
        mark_result(conn, attempt_id, 'failed', error=str(exc))
        staged.unlink(missing_ok=True)
        print(f'PREPARAÇÃO/LOGIN FALHOU: {exc}. Nenhum upload iniciado.', file=sys.stderr)
        return
    try:
        story = cl.video_upload_to_story(staged, thumbnail=thumbnail, resize_mode='fit')
        pk = str(getattr(story, 'pk', '') or '')
        if not pk:
            raise RuntimeError('A biblioteca não confirmou o identificador do Story.')
    except Exception as exc:
        # Não refazer upload automaticamente: o servidor pode ter publicado apesar do erro.
        mark_result(conn, attempt_id, 'unknown', error=str(exc))
        print('RESULTADO INCERTO: confira o Story no aplicativo e execute resolve.', file=sys.stderr)
        print(str(exc), file=sys.stderr)
        return
    mark_result(conn, attempt_id, 'posted', story_pk=pk)
    staged.unlink(missing_ok=True)
    print(f'PUBLICADO: {source.name} | Story ID {pk} | ciclo {item["cycle_id"]}')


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


def resolve(conn: sqlite3.Connection, resolution: str) -> None:
    row = conn.execute('''SELECT * FROM attempts WHERE status IN ('claimed','unknown')
        ORDER BY id DESC LIMIT 1''').fetchone()
    if not row:
        print('Não há publicação incerta a resolver.')
        return
    if resolution == 'posted':
        mark_result(conn, row['id'], 'posted', story_pk='confirmado-manualmente')
        (WORK_DIR / f'{row["id"]}.mp4').unlink(missing_ok=True)
        print('Marcado como publicado após sua verificação manual.')
    else:
        mark_result(conn, row['id'], 'failed', error='Confirmado manualmente como não publicado')
        (WORK_DIR / f'{row["id"]}.mp4').unlink(missing_ok=True)
        print('Marcado como não publicado; vídeo volta à fila.')



def media_probe(path: Path) -> dict:
    result = subprocess.run(
        ['ffprobe', '-v', 'error', '-show_entries',
         'format=duration,size:stream=codec_name,width,height,codec_type',
         '-of', 'json', str(path)], capture_output=True, text=True, timeout=35)
    if result.returncode != 0:
        raise RuntimeError('ffprobe rejeitou o arquivo: ' + result.stderr[:200])
    return json.loads(result.stdout)


def media_validate(path: Path) -> list[str]:
    """Critérios conservadores do projeto, não limites garantidos da plataforma."""
    issues = []
    try:
        data = media_probe(path)
        duration = float(data.get('format', {}).get('duration') or 0)
        size = int(data.get('format', {}).get('size') or path.stat().st_size)
        videos = [s for s in data.get('streams', []) if s.get('codec_type') == 'video']
        if not videos:
            issues.append('sem faixa de vídeo')
        else:
            v = videos[0]
            if v.get('codec_name') != 'h264':
                issues.append('codec de vídeo não é H.264')
            width, height = int(v.get('width') or 0), int(v.get('height') or 0)
            if not width or not height or abs(width/height - 9/16) > .08:
                issues.append('proporção diferente de 9:16')
        if duration < 1 or duration > 60:
            issues.append('duração fora da faixa operacional 1–60 s')
        if size > 100 * 1024 * 1024:
            issues.append('maior que 100 MiB')
    except Exception as exc:
        issues.append(str(exc))
    return issues


def media_check() -> bool:
    files = sorted(p for p in VIDEO_DIR.iterdir() if p.is_file() and p.suffix.lower() == '.mp4') if VIDEO_DIR.is_dir() else []
    if not files:
        print('Nenhum MP4 no cache. Execute sync.'); return False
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
        import instagrapi, keyring, filelock, dotenv, tzdata  # noqa: F401
        checks.append(('Dependências Python instaladas', True))
    except ImportError:
        checks.append(('Dependências Python instaladas', False))
    checks.append(('Pasta de cache pronta', VIDEO_DIR.is_dir()))
    checks.append(('Diretório de estado pronto', STATE_DIR.is_dir()))
    if os.name == 'nt' and user and user != 'SEU_USUARIO':
        try:
            import keyring
            checks.append(('Senha no cofre do usuário atual', bool(keyring.get_password('InstagramStoriesPessoal', user))))
        except Exception:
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
    group = r.add_mutually_exclusive_group(required=True)
    group.add_argument('--posted', action='store_true', help='Confirme que o Story apareceu na conta.')
    group.add_argument('--not-posted', action='store_true', help='Confirme que o Story NÃO apareceu.')
    args = parser.parse_args()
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
                sync_drive()
                count = sync_files(conn)
            print(f'Sincronização concluída: {count} arquivos MP4 no cache.')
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
            auth_client()
            print('Login validado e sessão salva localmente.')
        elif args.command == 'post':
            from filelock import FileLock
            with FileLock(str(STATE_DIR / 'process.lock'), timeout=0):
                publish(conn, scheduled=args.scheduled)
        elif args.command == 'resolve':
            resolve(conn, 'posted' if args.posted else 'not-posted')
    except Exception as exc:
        print(f'ERRO: {exc}', file=sys.stderr)
        sys.exit(1)
    finally:
        conn.close()


if __name__ == '__main__':
    main()
