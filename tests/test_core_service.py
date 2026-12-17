"""Testes unitários da camada compartilhada stories_app/core/ e garantias arquiteturais."""
from __future__ import annotations

import itertools
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import stories
from stories_app import settings_store as ss
from stories_app.core import (
    RESOLUTION_NOTE_NOT_POSTED,
    RESOLUTION_NOTE_POSTED,
    RuntimeConfig,
    build_runtime_config,
    claim_one,
    database,
    ensure_cycle,
    execute_staged_publish,
    find_posted_for_day,
    format_local_dt,
    format_local_hhmm,
    has_posted_for_day,
    inspect_media_file as core_inspect_media_file,
    media_probe_and_validate,
    media_validate,
    parse_utc_iso_to_local,
    resolve_uncertain_attempt,
    run_sync_sequence,
    sha256_file,
    sync_files,
)
from stories_app.engine import (
    Clock,
    get_dashboard_snapshot,
    inspect_media_file as engine_inspect_media_file,
    publish_confirmed,
    resolve_attempt,
)

TZ = ZoneInfo('America/Sao_Paulo')


def _probe_ok() -> dict:
    return {
        'format': {'duration': '12.0', 'size': '1048576'},
        'streams': [
            {'codec_type': 'video', 'codec_name': 'h264', 'width': 1080, 'height': 1920},
            {'codec_type': 'audio', 'codec_name': 'aac'},
        ],
    }


def _make_config(tmp: Path) -> RuntimeConfig:
    cfg = build_runtime_config(root=tmp, load_dotenv_file=False, env={
        'DRIVE_ENABLED': 'false',
        'DRIVE_REMOTE': 'gdrive:InstagramStories/Entrada',
        'TIMEZONE': 'America/Sao_Paulo',
        'POST_TIME': '09:00',
    })
    cfg.video_dir.mkdir(parents=True, exist_ok=True)
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    cfg.work_dir.mkdir(parents=True, exist_ok=True)
    return cfg


class ImportIsolationTests(unittest.TestCase):
    def test_import_order_independence_and_no_circular_or_ui_deps(self):
        modules = [
            'stories_app.core',
            'stories_app.engine',
            'stories_app.settings_store',
            'stories',
        ]
        repo_root = str(Path(__file__).resolve().parents[1])
        # Testa várias permutações (incluindo todas as ordens começando por cada módulo).
        orders = [
            ('stories_app.core', 'stories_app.engine', 'stories_app.settings_store', 'stories'),
            ('stories_app.engine', 'stories_app.settings_store', 'stories_app.core', 'stories'),
            ('stories_app.settings_store', 'stories', 'stories_app.engine', 'stories_app.core'),
            ('stories', 'stories_app.core', 'stories_app.settings_store', 'stories_app.engine'),
        ]
        for order in orders:
            code = '; '.join(f'import {m}' for m in order)
            res = subprocess.run(
                [sys.executable, '-c', f'import sys; sys.path.insert(0, {repo_root!r}); {code}'],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, f'Falha na ordem {order}: {res.stderr}')

        # Verifica que core, engine e settings_store não importam stories nem PySide6.
        check_code = (
            f'import sys; sys.path.insert(0, {repo_root!r}); '
            'import stories_app.core, stories_app.engine, stories_app.settings_store; '
            'assert "stories" not in sys.modules, "stories foi importado indevidamente"; '
            'assert "PySide6" not in sys.modules, "PySide6 foi importado indevidamente"'
        )
        res = subprocess.run([sys.executable, '-c', check_code], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)


class CoreServiceLayerTests(unittest.TestCase):
    def test_runtime_config_and_settings_store_apply(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(Path(d))
            fake_stories = SimpleNamespace(
                DRIVE_ENABLED=True,
                DRIVE_REMOTE='gdrive:old/path',
                TIMEZONE='America/Sao_Paulo',
                POST_TIME='09:00',
            )
            with patch.dict('os.environ', {}, clear=False):
                updated = ss.apply_to_runtime(
                    {
                        'IG_USERNAME': 'demo_user',
                        'DRIVE_ENABLED': 'false',
                        'DRIVE_REMOTE': 'gdrive:Nova/Pasta',
                        'TIMEZONE': 'America/Manaus',
                        'POST_TIME': '14:30',
                    },
                    fake_stories,
                    config=cfg,
                )
            self.assertIs(updated, cfg)
            self.assertFalse(cfg.drive_enabled)
            self.assertEqual(cfg.drive_remote, 'gdrive:Nova/Pasta')
            self.assertEqual(cfg.timezone, 'America/Manaus')
            self.assertEqual(cfg.post_time, '14:30')
            self.assertFalse(fake_stories.DRIVE_ENABLED)
            self.assertEqual(fake_stories.POST_TIME, '14:30')
            self.assertEqual(fake_stories.TIMEZONE, 'America/Manaus')

    def test_core_queries_utc_parsing_and_already_posted_predicate(self):
        dt = parse_utc_iso_to_local('2026-12-01T12:30:00Z', 'America/Sao_Paulo')
        self.assertIsNotNone(dt)
        self.assertEqual(format_local_dt('2026-12-01T12:30:00Z', 'America/Sao_Paulo'), '01/12/2026 09:30')
        self.assertEqual(format_local_hhmm('2026-12-01T12:30:00Z', 'America/Sao_Paulo'), '09:30')
        self.assertIsNone(parse_utc_iso_to_local('invalido', 'America/Sao_Paulo'))

        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(Path(d))
            (cfg.video_dir / 'a.mp4').write_bytes(b'video-a')
            conn = database(config=cfg)
            try:
                sync_files(conn, config=cfg)
                claim = claim_one(conn, '2026-12-01', started_at='2026-12-01T12:00:00+00:00')
                self.assertIsNotNone(claim)
                attempt_id, item = claim
                self.assertFalse(has_posted_for_day(conn, '2026-12-01'))

                fixed_now = datetime(2026, 12, 1, 9, 5, tzinfo=TZ)
                res = execute_staged_publish(
                    conn,
                    attempt_id=attempt_id,
                    upload_source=cfg.video_dir / item['filename'],
                    expected_sha256=item['sha256'],
                    start_local_day='2026-12-01',
                    filename=item['filename'],
                    cycle_id=item['cycle_id'],
                    config=cfg,
                    local_now_fn=lambda: fixed_now,
                    probe_fn=lambda _p: _probe_ok(),
                    thumbnail_fn=lambda p, output_path=None: p,
                    uploader=lambda _p, _t, _m: SimpleNamespace(pk='story-999'),
                )
                self.assertTrue(res.ok)
                self.assertEqual(res.story_pk, 'story-999')
                self.assertTrue(has_posted_for_day(conn, '2026-12-01'))
                posted = find_posted_for_day(conn, '2026-12-01', include_video=True)
                self.assertIsNotNone(posted)
                self.assertEqual(posted['filename'], 'a.mp4')
            finally:
                conn.close()

    def test_run_sync_sequence_records_success_and_sanitized_failure(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(Path(d))
            (cfg.video_dir / 'v1.mp4').write_bytes(b'one')
            conn = database(config=cfg)
            try:
                ok_res = run_sync_sequence(conn, config=cfg, drive_sync_fn=lambda: None)
                self.assertTrue(ok_res.ok)
                self.assertEqual(ok_res.count, 1)
                row = conn.execute('SELECT * FROM sync_metadata WHERE id=1').fetchone()
                self.assertEqual(row['stale'], 0)
                self.assertIsNone(row['last_error'])

                def _boom():
                    raise RuntimeError('Falha no rclone; connection timed out password=segredo')

                err_res = run_sync_sequence(conn, config=cfg, drive_sync_fn=_boom)
                self.assertFalse(err_res.ok)
                self.assertEqual(err_res.error_code, 'network_error')
                row2 = conn.execute('SELECT * FROM sync_metadata WHERE id=1').fetchone()
                self.assertEqual(row2['stale'], 1)
                self.assertNotIn('segredo', row2['last_error'])
            finally:
                conn.close()

    def test_single_pass_ffprobe_in_inspect_and_publish_paths(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(Path(d))
            clip = cfg.video_dir / 'single.mp4'
            clip.write_bytes(b'fake-mp4-bytes')
            calls = []

            def counting_probe(path: Path) -> dict:
                calls.append(path)
                return _probe_ok()

            # 1. core.inspect_media_file -> 1 chamada
            meta = core_inspect_media_file(clip, probe_fn=counting_probe)
            self.assertTrue(meta['ok'])
            self.assertEqual(len(calls), 1)

            # 2. media_validate com probe_data pré-coletado -> 0 novas chamadas
            issues = media_validate(clip, probe_data=_probe_ok(), probe_fn=counting_probe)
            self.assertEqual(issues, [])
            self.assertEqual(len(calls), 1)

            # 3. engine.inspect_media_file -> 1 chamada
            calls.clear()
            with patch.object(stories, 'media_probe', side_effect=counting_probe):
                meta2 = engine_inspect_media_file(clip)
            self.assertTrue(meta2['ok'])
            self.assertEqual(len(calls), 1)

            # 4. stories.publish() -> 1 chamada de ffprobe
            conn = database(config=cfg)
            try:
                fixed = datetime(2026, 12, 2, 9, 10, tzinfo=TZ)
                calls.clear()
                fake_cl = SimpleNamespace(video_upload_to_story=lambda *a, **k: SimpleNamespace(pk='pk-cli-1'))
                with (
                    patch.object(stories, 'VIDEO_DIR', cfg.video_dir),
                    patch.object(stories, 'WORK_DIR', cfg.work_dir),
                    patch.object(stories, 'DRIVE_ENABLED', False),
                    patch.object(stories, 'POST_TIME', '09:00'),
                    patch.object(stories, 'local_now', return_value=fixed),
                    patch.object(stories, 'media_probe', side_effect=counting_probe),
                    patch.object(stories, 'make_thumbnail', side_effect=lambda p, output_path=None: p),
                ):
                    stories.publish(conn, scheduled=False, cl_factory=lambda: fake_cl)
                self.assertEqual(len(calls), 1)

                # 5. engine.publish_confirmed() -> 1 chamada de ffprobe
                clip2 = cfg.video_dir / 'second.mp4'
                clip2.write_bytes(b'fake-mp4-bytes-2')
                sync_files(conn, config=cfg)
                with conn:
                    ensure_cycle(conn)
                snap = get_dashboard_snapshot(
                    conn,
                    video_dir=cfg.video_dir,
                    clock=Clock(lambda: datetime(2026, 12, 3, 9, 10, tzinfo=TZ)),
                    probe_media=False,
                    config=cfg,
                )
                identity = snap['next_candidate']['identity']
                calls.clear()
                with (
                    patch.object(stories, 'media_probe', side_effect=counting_probe),
                    patch.object(stories, 'make_thumbnail', side_effect=lambda p, output_path=None: p),
                ):
                    res = publish_confirmed(
                        conn,
                        identity,
                        uploader=lambda _p, _t, _m: SimpleNamespace(pk='pk-eng-2'),
                        clock=Clock(lambda: datetime(2026, 12, 3, 9, 10, tzinfo=TZ)),
                        video_dir=cfg.video_dir,
                        work_dir=cfg.work_dir,
                        lock_path=cfg.state_dir / 'process.lock',
                        config=cfg,
                    )
                self.assertTrue(res['ok'])
                self.assertEqual(len(calls), 1)
            finally:
                conn.close()

    def test_cli_publish_verifies_staged_sha256_and_sanitizes_errors(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(Path(d))
            clip = cfg.video_dir / 'clip.mp4'
            clip.write_bytes(b'original-bytes')
            conn = database(config=cfg)
            fixed = datetime(2026, 12, 4, 9, 10, tzinfo=TZ)
            try:
                # Caso 1: SHA-256 divergente no arquivo staged impede upload.
                uploads = []
                fake_cl = SimpleNamespace(video_upload_to_story=lambda *a, **k: uploads.append(1))
                with (
                    patch.object(stories, 'VIDEO_DIR', cfg.video_dir),
                    patch.object(stories, 'WORK_DIR', cfg.work_dir),
                    patch.object(stories, 'DRIVE_ENABLED', False),
                    patch.object(stories, 'POST_TIME', '09:00'),
                    patch.object(stories, 'local_now', return_value=fixed),
                    patch.object(stories, 'media_probe', return_value=_probe_ok()),
                    patch.object(stories, 'make_thumbnail', side_effect=lambda p, output_path=None: p),
                    patch.object(stories, 'sha256_file', return_value='0' * 64),
                ):
                    stories.publish(conn, scheduled=False, cl_factory=lambda: fake_cl)
                self.assertEqual(uploads, [])
                att = conn.execute('SELECT * FROM attempts ORDER BY id DESC LIMIT 1').fetchone()
                self.assertEqual(att['status'], 'failed')
                self.assertIn('SHA-256', att['error'])
                self.assertFalse((cfg.work_dir / f'{att["id"]}.mp4').exists())

                # Caso 2: Erro no upload com segredo é sanitizado via classify_error().
                def _fail_upload(*_a, **_k):
                    raise RuntimeError('login_required sessionid=super-secret-token-999')

                fail_cl = SimpleNamespace(video_upload_to_story=_fail_upload)
                with (
                    patch.object(stories, 'VIDEO_DIR', cfg.video_dir),
                    patch.object(stories, 'WORK_DIR', cfg.work_dir),
                    patch.object(stories, 'DRIVE_ENABLED', False),
                    patch.object(stories, 'POST_TIME', '09:00'),
                    patch.object(stories, 'local_now', return_value=fixed),
                    patch.object(stories, 'media_probe', return_value=_probe_ok()),
                    patch.object(stories, 'make_thumbnail', side_effect=lambda p, output_path=None: p),
                ):
                    stories.publish(conn, scheduled=False, cl_factory=lambda: fail_cl)
                att2 = conn.execute('SELECT * FROM attempts ORDER BY id DESC LIMIT 1').fetchone()
                self.assertEqual(att2['status'], 'unknown')
                self.assertNotIn('super-secret-token-999', att2['error'])
                self.assertIn('Sessão expirada', att2['error'])
            finally:
                conn.close()

    def test_cli_resolve_and_engine_resolve_record_finished_at_and_cleanup(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(Path(d))
            (cfg.video_dir / 'r1.mp4').write_bytes(b'video-r1')
            (cfg.video_dir / 'r2.mp4').write_bytes(b'video-r2')
            conn = database(config=cfg)
            try:
                sync_files(conn, config=cfg)
                # 1. stories.resolve() -> posted grava finished_at, resolved_at, nota e apaga staged.
                att1, _ = claim_one(conn, '2026-12-05')
                staged1 = cfg.work_dir / f'{att1}.mp4'
                staged1.write_bytes(b'staged-1')
                with patch.object(stories, 'WORK_DIR', cfg.work_dir):
                    stories.resolve(conn, 'posted', attempt_id=att1)
                row1 = conn.execute('SELECT * FROM attempts WHERE id=?', (att1,)).fetchone()
                self.assertEqual(row1['status'], 'posted')
                self.assertIsNotNone(row1['finished_at'])
                self.assertIsNotNone(row1['resolved_at'])
                self.assertEqual(row1['resolution_note'], RESOLUTION_NOTE_POSTED)
                self.assertFalse(staged1.exists())

                # 2. stories.resolve() -> not-posted grava finished_at, resolved_at, nota e apaga staged.
                att2, _ = claim_one(conn, '2026-12-06')
                staged2 = cfg.work_dir / f'{att2}.mp4'
                staged2.write_bytes(b'staged-2')
                with patch.object(stories, 'WORK_DIR', cfg.work_dir):
                    stories.resolve(conn, 'not-posted', attempt_id=att2)
                row2 = conn.execute('SELECT * FROM attempts WHERE id=?', (att2,)).fetchone()
                self.assertEqual(row2['status'], 'failed')
                self.assertIsNotNone(row2['finished_at'])
                self.assertIsNotNone(row2['resolved_at'])
                self.assertEqual(row2['resolution_note'], RESOLUTION_NOTE_NOT_POSTED)
                self.assertFalse(staged2.exists())

                # 3. engine.resolve_attempt() produz o mesmo estado persistido.
                att3, _ = claim_one(conn, '2026-12-07')
                staged3 = cfg.work_dir / f'{att3}.mp4'
                staged3.write_bytes(b'staged-3')
                res = resolve_attempt(
                    conn,
                    att3,
                    'posted',
                    work_dir=cfg.work_dir,
                    clock=Clock(lambda: datetime(2026, 12, 7, 10, 0, tzinfo=TZ)),
                    config=cfg,
                )
                self.assertTrue(res['ok'])
                row3 = conn.execute('SELECT * FROM attempts WHERE id=?', (att3,)).fetchone()
                self.assertEqual(row3['status'], 'posted')
                self.assertIsNotNone(row3['finished_at'])
                self.assertIsNotNone(row3['resolved_at'])
                self.assertEqual(row3['resolution_note'], RESOLUTION_NOTE_POSTED)
                self.assertFalse(staged3.exists())
            finally:
                conn.close()


if __name__ == '__main__':
    unittest.main()
