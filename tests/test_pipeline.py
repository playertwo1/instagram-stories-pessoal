import io
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stories
from stories_app import pipeline
from stories_app.engine import (
    Clock,
    get_dashboard_snapshot,
    publish_confirmed,
    resolve_attempt,
    sync_queue,
)

TZ = ZoneInfo('America/Sao_Paulo')


def _probe_ok(width: int = 1080, height: int = 1920) -> dict:
    return {
        'format': {'duration': '12.0', 'size': '2097152'},
        'streams': [
            {'codec_type': 'video', 'codec_name': 'h264', 'width': width, 'height': height},
            {'codec_type': 'audio', 'codec_name': 'aac'},
        ],
    }


class PipelineHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vdir = self.base / 'cache'
        self.wdir = self.base / 'work'
        self.tdir = self.base / 'thumbs'
        self.vdir.mkdir()
        self.db_path = self.base / 'stories.sqlite3'
        self.lock_path = self.base / 'process.lock'
        self.session_path = self.base / 'session.json'
        self.session_path.write_text('{"ok": true}', encoding='utf-8')
        self.conn = stories.database(self.db_path)
        self.addCleanup(self.conn.close)

    def _add_video(self, name: str, data: bytes) -> Path:
        p = self.vdir / name
        p.write_bytes(data)
        stories.sync_files(self.conn, self.vdir)
        return p

    def test_sync_and_record_success_and_failure(self) -> None:
        (self.vdir / 'v1.mp4').write_bytes(b'video-1')
        res = pipeline.sync_and_record(
            self.conn,
            drive_sync_fn=lambda: None,
            sync_files_fn=stories.sync_files,
            record_sync_status_fn=stories.record_sync_status,
            video_dir=self.vdir,
            when_utc_fn=lambda: '2026-12-01T12:00:00+00:00',
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.count, 1)
        meta = self.conn.execute('SELECT * FROM sync_metadata WHERE id=1').fetchone()
        self.assertEqual(meta['stale'], 0)
        self.assertEqual(meta['last_success_at'], '2026-12-01T12:00:00+00:00')
        self.assertIsNone(meta['last_error'])

        # Failure without reraise records sanitized message and returns SyncResult(ok=False)
        res_err = pipeline.sync_and_record(
            self.conn,
            drive_sync_fn=lambda: (_ for _ in ()).throw(RuntimeError('raw-error-detail')),
            sync_files_fn=stories.sync_files,
            record_sync_status_fn=stories.record_sync_status,
            video_dir=self.vdir,
            when_utc_fn=lambda: '2026-12-01T13:00:00+00:00',
            error_formatter=lambda exc: f'sanitized:{exc}',
        )
        self.assertFalse(res_err.ok)
        self.assertEqual(res_err.error_message, 'sanitized:raw-error-detail')
        meta2 = self.conn.execute('SELECT * FROM sync_metadata WHERE id=1').fetchone()
        self.assertEqual(meta2['stale'], 1)
        self.assertEqual(meta2['last_error'], 'sanitized:raw-error-detail')

        # Failure with reraise=True records status and propagates exception
        with self.assertRaises(RuntimeError):
            pipeline.sync_and_record(
                self.conn,
                drive_sync_fn=lambda: (_ for _ in ()).throw(RuntimeError('cli-sync-boom')),
                sync_files_fn=stories.sync_files,
                record_sync_status_fn=stories.record_sync_status,
                reraise=True,
            )
        meta3 = self.conn.execute('SELECT * FROM sync_metadata WHERE id=1').fetchone()
        self.assertEqual(meta3['stale'], 1)
        self.assertIn('cli-sync-boom', meta3['last_error'])

    def test_find_posted_attempt_for_day_rollover_semantics(self) -> None:
        self._add_video('a.mp4', b'a')
        self._add_video('b.mp4', b'b')
        with self.conn:
            cid = stories.ensure_cycle(self.conn)
        vid = self.conn.execute('SELECT id FROM videos ORDER BY id LIMIT 1').fetchone()['id']

        # Case 1: observed_local_day differs from local_day (crossed midnight) -> counts only on observed_local_day
        with self.conn:
            self.conn.execute(
                '''INSERT INTO attempts(local_day, observed_local_day, cycle_id, video_id, status, started_at)
                   VALUES('2026-12-01', '2026-12-02', ?, ?, 'posted', '2026-12-02T02:59:00+00:00')''',
                (cid, vid),
            )
        self.assertIsNone(pipeline.find_posted_attempt_for_day(self.conn, '2026-12-01'))
        row_obs = pipeline.find_posted_attempt_for_day(self.conn, '2026-12-02', include_filename=True)
        self.assertIsNotNone(row_obs)
        self.assertEqual(row_obs['observed_local_day'], '2026-12-02')
        self.assertIn('filename', row_obs.keys())

        # Case 2: observed_local_day is NULL -> falls back to local_day OR plausible_end_day
        with self.conn:
            self.conn.execute(
                '''INSERT INTO attempts(local_day, observed_local_day, plausible_end_day, cycle_id, video_id, status, started_at)
                   VALUES('2026-12-05', NULL, '2026-12-06', ?, ?, 'posted', '2026-12-06T02:59:00+00:00')''',
                (cid, vid),
            )
        self.assertIsNotNone(pipeline.find_posted_attempt_for_day(self.conn, '2026-12-05'))
        self.assertIsNotNone(pipeline.find_posted_attempt_for_day(self.conn, '2026-12-06'))
        self.assertIsNone(pipeline.find_posted_attempt_for_day(self.conn, '2026-12-07'))

    def test_stage_and_upload_failure_rollover_unknown_and_success(self) -> None:
        src = self._add_video('clip.mp4', b'clip-bytes')
        with self.conn:
            stories.ensure_cycle(self.conn)

        # 1) SHA mismatch -> failed and staged file deleted
        attempt1, _ = stories.claim_one(self.conn, '2026-12-01', scheduled=False)
        res_sha = pipeline.stage_and_upload_attempt(
            self.conn,
            attempt1,
            src,
            '2026-12-01',
            work_dir=self.wdir,
            local_now_fn=lambda: datetime(2026, 12, 1, 10, 0, tzinfo=TZ),
            media_validate_fn=lambda _: [],
            media_probe_fn=lambda _: _probe_ok(),
            video_display_dimensions_fn=stories.video_display_dimensions,
            make_thumbnail_fn=lambda p, output_path=None: p,
            mark_result_fn=stories.mark_result,
            uploader=lambda s, t, m: type('S', (), {'pk': 'never'})(),
            expected_sha256='0' * 64,
            sha256_fn=stories.sha256_file,
        )
        self.assertEqual(res_sha.status, 'failed')
        self.assertFalse((self.wdir / f'{attempt1}.mp4').exists())

        # 2) Upload timeout across midnight -> unknown, plausible_end_day set, staged file preserved
        attempt2, _ = stories.claim_one(self.conn, '2026-12-01', scheduled=False)
        res_unk = pipeline.stage_and_upload_attempt(
            self.conn,
            attempt2,
            src,
            '2026-12-01',
            work_dir=self.wdir,
            local_now_fn=lambda: datetime(2026, 12, 2, 0, 2, tzinfo=TZ),
            media_validate_fn=lambda _: [],
            media_probe_fn=lambda _: _probe_ok(),
            video_display_dimensions_fn=stories.video_display_dimensions,
            make_thumbnail_fn=lambda p, output_path=None: p,
            mark_result_fn=stories.mark_result,
            uploader=lambda s, t, m: (_ for _ in ()).throw(TimeoutError('upload timed out')),
        )
        self.assertEqual(res_unk.status, 'unknown')
        self.assertTrue((self.wdir / f'{attempt2}.mp4').exists())
        row_unk = self.conn.execute('SELECT status, plausible_end_day FROM attempts WHERE id=?', (attempt2,)).fetchone()
        self.assertEqual(row_unk['status'], 'unknown')
        self.assertEqual(row_unk['plausible_end_day'], '2026-12-02')

        # 3) Resolve via CLI stories.resolve('not-posted') -> unlinks staged file and returns item to queue
        buf = io.StringIO()
        with patch.object(stories, 'WORK_DIR', self.wdir), redirect_stdout(buf):
            stories.resolve(self.conn, 'not-posted', attempt_id=attempt2)
        self.assertIn('Marcado como não publicado', buf.getvalue())
        self.assertFalse((self.wdir / f'{attempt2}.mp4').exists())
        row_res = self.conn.execute('SELECT status, resolution_note FROM attempts WHERE id=?', (attempt2,)).fetchone()
        self.assertEqual(row_res['status'], 'failed')
        self.assertEqual(row_res['resolution_note'], pipeline.MANUAL_NOT_POSTED_NOTE)

        # 4) Successful upload with non-exact 9:16 dimensions -> resize_mode='fit', posted, staged unlinked
        seen_modes = []
        attempt3, _ = stories.claim_one(self.conn, '2026-12-02', scheduled=False)
        res_ok = pipeline.stage_and_upload_attempt(
            self.conn,
            attempt3,
            src,
            '2026-12-02',
            work_dir=self.wdir,
            local_now_fn=lambda: datetime(2026, 12, 2, 9, 15, tzinfo=TZ),
            media_validate_fn=lambda _: [],
            media_probe_fn=lambda _: _probe_ok(width=1000, height=1800),
            video_display_dimensions_fn=stories.video_display_dimensions,
            make_thumbnail_fn=lambda p, output_path=None: p,
            mark_result_fn=stories.mark_result,
            uploader=lambda s, t, m: seen_modes.append(m) or type('S', (), {'pk': 'pk-99'})(),
        )
        self.assertEqual(res_ok.status, 'posted')
        self.assertEqual(res_ok.story_pk, 'pk-99')
        self.assertEqual(seen_modes, ['fit'])
        self.assertFalse((self.wdir / f'{attempt3}.mp4').exists())

    def test_cli_publish_and_resolve_preserve_stdout_stderr_contracts(self) -> None:
        self._add_video('cli.mp4', b'cli-video')
        with self.conn:
            stories.ensure_cycle(self.conn)

        class TimeoutClient:
            def video_upload_to_story(self, staged, thumbnail=None, resize_mode=None):
                raise TimeoutError('socket timeout')

        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(stories, 'VIDEO_DIR', self.vdir),
            patch.object(stories, 'WORK_DIR', self.wdir),
            patch.object(stories, 'DRIVE_ENABLED', False),
            patch.object(stories, 'local_now', return_value=datetime(2026, 12, 10, 10, 0, tzinfo=TZ)),
            patch.object(stories, 'media_probe', return_value=_probe_ok()),
            patch.object(stories, 'make_thumbnail', side_effect=lambda p, output_path=None: p),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            stories.publish(self.conn, scheduled=False, cl_factory=lambda: TimeoutClient())

        self.assertIn('Tentativa 1:', out.getvalue())
        self.assertIn('RESULTADO INCERTO:', err.getvalue())
        self.assertIn('socket timeout', err.getvalue())
        self.assertTrue((self.wdir / '1.mp4').exists())

        # Resolve as posted via CLI
        out2 = io.StringIO()
        with patch.object(stories, 'WORK_DIR', self.wdir), redirect_stdout(out2):
            stories.resolve(self.conn, 'posted')
        self.assertIn('Marcado como publicado', out2.getvalue())
        self.assertFalse((self.wdir / '1.mp4').exists())
        row = self.conn.execute('SELECT status, story_pk, resolution_note FROM attempts WHERE id=1').fetchone()
        self.assertEqual(row['status'], 'posted')
        self.assertEqual(row['story_pk'], 'confirmado-manualmente')
        self.assertEqual(row['resolution_note'], pipeline.MANUAL_POSTED_NOTE)

        # Calling resolve again prints empty message
        out3 = io.StringIO()
        with patch.object(stories, 'WORK_DIR', self.wdir), redirect_stdout(out3):
            stories.resolve(self.conn, 'posted')
        self.assertIn('Não há publicação incerta a resolver.', out3.getvalue())

    def test_engine_sync_publish_and_resolve_parity(self) -> None:
        self._add_video('eng.mp4', b'eng-video')
        with self.conn:
            stories.ensure_cycle(self.conn)

        # sync_queue success
        sres = sync_queue(
            self.conn,
            video_dir=self.vdir,
            lock_path=self.lock_path,
            drive_sync_fn=lambda: None,
            clock=Clock(lambda: datetime(2026, 12, 11, 8, 0, tzinfo=TZ)),
        )
        self.assertTrue(sres['ok'])
        self.assertEqual(sres['count'], 1)

        with patch.object(stories, 'media_probe', return_value=_probe_ok()):
            snap = get_dashboard_snapshot(
                self.conn,
                video_dir=self.vdir,
                clock=Clock(lambda: datetime(2026, 12, 11, 9, 0, tzinfo=TZ)),
                schedule_inspector=lambda: {'supported': True, 'exists': False, 'enabled': False, 'task_name': 'T'},
                session_path=self.session_path,
            )
        identity = snap['next_candidate']['identity']

        # publish_confirmed with do_sync=True failure returns sanitized error dict
        fail_sync = publish_confirmed(
            self.conn,
            identity,
            do_sync=True,
            drive_sync_fn=lambda: (_ for _ in ()).throw(RuntimeError('Falha no rclone; connection timed out')),
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
            clock=Clock(lambda: datetime(2026, 12, 11, 9, 5, tzinfo=TZ)),
        )
        self.assertFalse(fail_sync['ok'])
        self.assertEqual(fail_sync['code'], 'network_error')

        # resolve_attempt rejects invalid resolution
        with self.assertRaises(ValueError):
            resolve_attempt(self.conn, 999, 'invalid')

        # resolve_attempt returns ok=False when attempt does not exist
        not_found = resolve_attempt(self.conn, 999, 'posted', work_dir=self.wdir)
        self.assertFalse(not_found['ok'])

    def test_stage_and_upload_probe_reuse_and_corrupt_error(self) -> None:
        src = self._add_video('probe_once.mp4', b'clip-bytes-1')
        src_sha = stories.sha256_file(src)
        with self.conn:
            stories.ensure_cycle(self.conn)

        # 1) Without caller probe_data, real stories.media_validate probes staged file once
        probe_calls: list[Path] = []

        def fake_probe(p: Path) -> dict:
            probe_calls.append(p)
            return _probe_ok()

        attempt1, _ = stories.claim_one(self.conn, '2026-12-12', scheduled=False)
        with patch.object(stories, 'media_probe', side_effect=AssertionError('should use probe_data')):
            res1 = pipeline.stage_and_upload_attempt(
                self.conn,
                attempt1,
                src,
                '2026-12-12',
                work_dir=self.wdir,
                local_now_fn=lambda: datetime(2026, 12, 12, 9, 0, tzinfo=TZ),
                media_validate_fn=stories.media_validate,
                media_probe_fn=fake_probe,
                video_display_dimensions_fn=stories.video_display_dimensions,
                make_thumbnail_fn=lambda p, output_path=None: p,
                mark_result_fn=stories.mark_result,
                uploader=lambda s, t, m: type('S', (), {'pk': 'pk-1'})(),
            )
        self.assertEqual(res1.status, 'posted')
        self.assertEqual(len(probe_calls), 1)

        # 2) With probe_data AND matching expected_sha256, media_probe_fn is skipped (0 calls)
        probe_calls.clear()
        src2 = self._add_video('probe_cached.mp4', b'clip-bytes-2')
        src2_sha = stories.sha256_file(src2)
        attempt2, _ = stories.claim_one(self.conn, '2026-12-13', scheduled=False)
        with patch.object(stories, 'media_probe', side_effect=AssertionError('should use probe_data')):
            res2 = pipeline.stage_and_upload_attempt(
                self.conn,
                attempt2,
                src2,
                '2026-12-13',
                work_dir=self.wdir,
                local_now_fn=lambda: datetime(2026, 12, 13, 9, 0, tzinfo=TZ),
                media_validate_fn=stories.media_validate,
                media_probe_fn=fake_probe,
                video_display_dimensions_fn=stories.video_display_dimensions,
                make_thumbnail_fn=lambda p, output_path=None: p,
                mark_result_fn=stories.mark_result,
                uploader=lambda s, t, m: type('S', (), {'pk': 'pk-2'})(),
                expected_sha256=src2_sha,
                sha256_fn=stories.sha256_file,
                probe_data=_probe_ok(),
            )
        self.assertEqual(res2.status, 'posted')
        self.assertEqual(len(probe_calls), 0)

        # 3) With probe_data WITHOUT expected_sha256, probe_data is NOT reused (1 call)
        probe_calls.clear()
        src3 = self._add_video('probe_unverified.mp4', b'clip-bytes-3')
        attempt3, _ = stories.claim_one(self.conn, '2026-12-14', scheduled=False)
        with patch.object(stories, 'media_probe', side_effect=AssertionError('should use probed')):
            res3 = pipeline.stage_and_upload_attempt(
                self.conn,
                attempt3,
                src3,
                '2026-12-14',
                work_dir=self.wdir,
                local_now_fn=lambda: datetime(2026, 12, 14, 9, 0, tzinfo=TZ),
                media_validate_fn=stories.media_validate,
                media_probe_fn=fake_probe,
                video_display_dimensions_fn=stories.video_display_dimensions,
                make_thumbnail_fn=lambda p, output_path=None: p,
                mark_result_fn=stories.mark_result,
                uploader=lambda s, t, m: type('S', (), {'pk': 'pk-3'})(),
                probe_data=_probe_ok(),
            )
        self.assertEqual(res3.status, 'posted')
        self.assertEqual(len(probe_calls), 1)

        # 4) Corrupt file probe error preserves 'Vídeo fora do perfil recomendado: ' prefix
        attempt4, _ = stories.claim_one(self.conn, '2026-12-15', scheduled=False)
        res4 = pipeline.stage_and_upload_attempt(
            self.conn,
            attempt4,
            src,
            '2026-12-15',
            work_dir=self.wdir,
            local_now_fn=lambda: datetime(2026, 12, 15, 9, 0, tzinfo=TZ),
            media_validate_fn=stories.media_validate,
            media_probe_fn=lambda _: (_ for _ in ()).throw(RuntimeError('arquivo corrompido')),
            video_display_dimensions_fn=stories.video_display_dimensions,
            make_thumbnail_fn=lambda p, output_path=None: p,
            mark_result_fn=stories.mark_result,
            uploader=lambda s, t, m: type('S', (), {'pk': 'never'})(),
            expected_sha256=src_sha,
            sha256_fn=stories.sha256_file,
        )
        self.assertEqual(res4.status, 'failed')
        self.assertEqual(res4.error_message, 'Vídeo fora do perfil recomendado: arquivo corrompido')

    def test_database_creates_secondary_indexes_on_fresh_and_legacy_db(self) -> None:
        expected_indexes = {
            'idx_cycles_open',
            'idx_cycle_items_cycle_pos',
            'idx_cycle_items_cycle_status_pos',
            'idx_attempts_status_id',
            'idx_attempts_eff_day_id',
            'idx_attempts_posted_local_day',
            'idx_attempts_posted_plausible_day',
        }

        def index_names(conn: sqlite3.Connection) -> set[str]:
            return {
                row['name']
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
            }

        # Fresh database + idempotent reopen
        self.assertTrue(expected_indexes.issubset(index_names(self.conn)))
        reopened = stories.database(self.db_path)
        self.addCleanup(reopened.close)
        self.assertTrue(expected_indexes.issubset(index_names(reopened)))

        # Legacy database without migrated columns on videos or attempts
        legacy_path = self.base / 'legacy.sqlite3'
        raw = sqlite3.connect(str(legacy_path))
        raw.executescript('''
            CREATE TABLE videos (
                id INTEGER PRIMARY KEY,
                sha256 TEXT NOT NULL UNIQUE,
                filename TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                first_seen_at TEXT NOT NULL
            );
            CREATE TABLE cycles (
                id INTEGER PRIMARY KEY,
                started_at TEXT NOT NULL,
                completed_at TEXT
            );
            CREATE TABLE cycle_items (
                cycle_id INTEGER NOT NULL REFERENCES cycles(id),
                video_id INTEGER NOT NULL REFERENCES videos(id),
                position INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending','claimed','posted','skipped')),
                posted_at TEXT,
                PRIMARY KEY(cycle_id, video_id)
            );
            CREATE TABLE attempts (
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
        ''')
        raw.execute(
            "INSERT INTO videos(sha256, filename, active, first_seen_at) VALUES('sha-leg', 'legacy.mp4', 1, '2026-01-01T00:00:00+00:00')"
        )
        raw.execute("INSERT INTO cycles(started_at) VALUES('2026-01-01T00:00:00+00:00')")
        raw.execute(
            "INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at) VALUES('2026-01-02', 1, 1, 'posted', '2026-01-02T12:00:00+00:00')"
        )
        raw.commit()
        raw.close()

        upgraded = stories.database(legacy_path)
        self.addCleanup(upgraded.close)
        self.assertTrue(expected_indexes.issubset(index_names(upgraded)))

        # Repeated open on upgraded database remains idempotent and preserves legacy data
        upgraded_again = stories.database(legacy_path)
        self.addCleanup(upgraded_again.close)
        self.assertTrue(expected_indexes.issubset(index_names(upgraded_again)))
        found = pipeline.find_posted_attempt_for_day(upgraded_again, '2026-01-02', include_filename=True)
        self.assertIsNotNone(found)
        self.assertEqual(found['filename'], 'legacy.mp4')

    def test_explain_query_plan_uses_indexes_and_preserves_rollover_semantics(self) -> None:
        self._add_video('v1.mp4', b'v1')
        self._add_video('v2.mp4', b'v2')
        with self.conn:
            cid = stories.ensure_cycle(self.conn)
        vid = self.conn.execute('SELECT id FROM videos ORDER BY id LIMIT 1').fetchone()['id']

        def plan_details(sql: str, params: tuple = ()) -> list[str]:
            return [row['detail'] for row in self.conn.execute(f'EXPLAIN QUERY PLAN {sql}', params).fetchall()]

        # 1. current_cycle
        p_cycle = plan_details('SELECT id FROM cycles WHERE completed_at IS NULL ORDER BY id DESC LIMIT 1')
        self.assertTrue(any('idx_cycles_open' in d for d in p_cycle), p_cycle)
        self.assertFalse(any(d == 'SCAN cycles' for d in p_cycle), p_cycle)

        # 2. next_video
        p_next = plan_details(
            '''SELECT ci.cycle_id, ci.video_id, v.filename, v.sha256, ci.position
               FROM cycle_items ci JOIN videos v ON v.id=ci.video_id
               WHERE ci.cycle_id=? AND ci.status='pending' AND v.active=1
               ORDER BY ci.position LIMIT 1''',
            (cid,),
        )
        self.assertTrue(any('idx_cycle_items_cycle_status_pos' in d for d in p_next), p_next)
        self.assertFalse(any('USE TEMP B-TREE FOR ORDER BY' in d for d in p_next), p_next)

        # 3. cycle_items listing
        p_items = plan_details(
            '''SELECT ci.cycle_id, ci.video_id, ci.position, ci.status, ci.posted_at,
                      v.filename, v.sha256, v.active
               FROM cycle_items ci
               JOIN videos v ON v.id = ci.video_id
               WHERE ci.cycle_id=?
               ORDER BY ci.position''',
            (cid,),
        )
        self.assertTrue(any('idx_cycle_items_cycle_pos' in d for d in p_items), p_items)
        self.assertFalse(any('USE TEMP B-TREE FOR ORDER BY' in d for d in p_items), p_items)

        # 4. finish_cycle_if_done
        p_finish = plan_details(
            "SELECT count(*) AS n FROM cycle_items WHERE cycle_id=? AND status IN ('pending', 'claimed')",
            (cid,),
        )
        self.assertTrue(any('idx_cycle_items_cycle_status_pos' in d for d in p_finish), p_finish)

        # 5. stuck_row
        p_stuck = plan_details(
            '''SELECT a.*, v.filename
               FROM attempts a JOIN videos v ON v.id = a.video_id
               WHERE a.status IN ('claimed', 'unknown')
               ORDER BY a.id DESC LIMIT 1'''
        )
        self.assertTrue(any('idx_attempts_status_id' in d for d in p_stuck), p_stuck)
        self.assertFalse(any(d.startswith('SCAN a') for d in p_stuck), p_stuck)

        # 6. find_posted_attempt_for_day and core.queries.find_posted_for_day (both include_filename/include_video False and True)
        from stories_app.core import queries as core_queries

        for id_sql in (pipeline._POSTED_FOR_DAY_ID_SQL, core_queries._POSTED_FOR_DAY_ID_SQL):
            for sql in (
                f'SELECT * FROM attempts WHERE id = ({id_sql})',
                f'SELECT a.*, v.filename FROM attempts a JOIN videos v ON v.id = a.video_id WHERE a.id = ({id_sql})',
            ):
                p_posted = plan_details(sql, ('2026-12-01', '2026-12-01', '2026-12-01'))
                self.assertTrue(any('uq_one_posted_per_observed_day' in d for d in p_posted), p_posted)
                self.assertTrue(any('idx_attempts_posted_local_day' in d for d in p_posted), p_posted)
                self.assertTrue(any('idx_attempts_posted_plausible_day' in d for d in p_posted), p_posted)
                self.assertFalse(any(d.startswith(('SCAN attempts', 'SCAN a')) for d in p_posted), p_posted)

        # 7. today_scheduled_row
        p_sched = plan_details(
            '''SELECT a.*
               FROM attempts a
               WHERE LOWER(COALESCE(a.origin, '')) = 'scheduled'
                 AND COALESCE(a.observed_local_day, a.local_day) = ?
               ORDER BY a.id DESC LIMIT 1''',
            ('2026-12-01',),
        )
        self.assertTrue(any('idx_attempts_eff_day_id' in d for d in p_sched), p_sched)
        self.assertFalse(any(d.startswith('SCAN a') for d in p_sched), p_sched)

        # 8. Filtered get_history_page queries (status and effective date)
        for sql, params, expected_idx in (
            ('SELECT COUNT(*) AS n FROM attempts a WHERE a.status = ?', ('failed',), 'idx_attempts_status_id'),
            (
                'SELECT a.*, v.filename, v.sha256 FROM attempts a JOIN videos v ON v.id = a.video_id WHERE a.status = ? ORDER BY a.id DESC LIMIT ? OFFSET ?',
                ('failed', 20, 0),
                'idx_attempts_status_id',
            ),
            (
                'SELECT COUNT(*) AS n FROM attempts a WHERE COALESCE(a.observed_local_day, a.local_day) = ?',
                ('2026-12-01',),
                'idx_attempts_eff_day_id',
            ),
            (
                'SELECT a.*, v.filename, v.sha256 FROM attempts a JOIN videos v ON v.id = a.video_id WHERE COALESCE(a.observed_local_day, a.local_day) = ? ORDER BY a.id DESC LIMIT ? OFFSET ?',
                ('2026-12-01', 20, 0),
                'idx_attempts_eff_day_id',
            ),
        ):
            p_hist = plan_details(sql, params)
            self.assertTrue(any(expected_idx in d for d in p_hist), p_hist)
            self.assertFalse(any(d.startswith('SCAN a') for d in p_hist), p_hist)

        # Verify UNION ALL rollover semantics across all three branches & highest-id precedence
        with self.conn:
            c1 = self.conn.execute(
                '''INSERT INTO attempts(local_day, observed_local_day, plausible_end_day, cycle_id, video_id, status, started_at)
                   VALUES('2026-12-10', NULL, '2026-12-11', ?, ?, 'posted', '2026-12-11T02:59:00+00:00')''',
                (cid, vid),
            ).lastrowid
            c2 = self.conn.execute(
                '''INSERT INTO attempts(local_day, observed_local_day, plausible_end_day, cycle_id, video_id, status, started_at)
                   VALUES('2026-12-11', '2026-12-11', NULL, ?, ?, 'posted', '2026-12-11T12:00:00+00:00')''',
                (cid, vid),
            ).lastrowid
            # Row with observed_local_day set must NOT match its local_day or plausible_end_day
            self.conn.execute(
                '''INSERT INTO attempts(local_day, observed_local_day, plausible_end_day, cycle_id, video_id, status, started_at)
                   VALUES('2026-12-15', '2026-12-16', '2026-12-17', ?, ?, 'posted', '2026-12-16T03:00:00+00:00')''',
                (cid, vid),
            )
        # On 2026-12-10: only c1 (branch 2: local_day)
        r_10 = pipeline.find_posted_attempt_for_day(self.conn, '2026-12-10')
        self.assertIsNotNone(r_10)
        self.assertEqual(r_10['id'], c1)
        r_10_core = core_queries.find_posted_for_day(self.conn, '2026-12-10')
        self.assertIsNotNone(r_10_core)
        self.assertEqual(r_10_core['id'], c1)
        # On 2026-12-11: both c1 (branch 3: plausible_end_day) and c2 (branch 1: observed_local_day) match -> highest id (c2) wins
        r_11 = pipeline.find_posted_attempt_for_day(self.conn, '2026-12-11', include_filename=True)
        self.assertIsNotNone(r_11)
        self.assertEqual(r_11['id'], c2)
        self.assertIn('filename', r_11.keys())
        r_11_core = core_queries.find_posted_for_day(self.conn, '2026-12-11', include_video=True)
        self.assertIsNotNone(r_11_core)
        self.assertEqual(r_11_core['id'], c2)
        self.assertIn('filename', r_11_core.keys())
        # On 2026-12-15 and 2026-12-17: observed_local_day='2026-12-16' overrides local_day and plausible_end_day
        self.assertIsNone(pipeline.find_posted_attempt_for_day(self.conn, '2026-12-15'))
        self.assertIsNotNone(pipeline.find_posted_attempt_for_day(self.conn, '2026-12-16'))
        self.assertIsNone(pipeline.find_posted_attempt_for_day(self.conn, '2026-12-17'))
        self.assertIsNone(core_queries.find_posted_for_day(self.conn, '2026-12-15'))
        self.assertIsNotNone(core_queries.find_posted_for_day(self.conn, '2026-12-16'))
        self.assertIsNone(core_queries.find_posted_for_day(self.conn, '2026-12-17'))


if __name__ == '__main__':
    unittest.main()
