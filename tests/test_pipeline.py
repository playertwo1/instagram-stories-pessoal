import io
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


if __name__ == '__main__':
    unittest.main()
