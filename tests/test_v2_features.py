import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stories
from stories_app.engine import (
    Clock,
    clear_pause,
    get_dashboard_snapshot,
    get_pause_state,
    inspect_media_file,
    publish_confirmed,
    set_pause_until,
)
from stories_app.framing import cleanup_abandoned_copies, render_framed_copy

TZ = ZoneInfo('America/Sao_Paulo')
FIXTURES_PATH = Path(__file__).resolve().parent / 'fixtures' / 'cenarios.json'


def _gen_synthetic_clip(
    dest: Path,
    width: int,
    height: int,
    *,
    duration: float = 2.0,
    with_audio: bool = True,
    rotate_meta: int | None = None,
) -> Path:
    cmd = [
        'ffmpeg',
        '-hide_banner',
        '-loglevel',
        'error',
        '-y',
        '-f',
        'lavfi',
        '-i',
        f'testsrc=size={width}x{height}:rate=30:duration={duration}',
    ]
    if with_audio:
        cmd.extend(['-f', 'lavfi', '-i', f'sine=frequency=440:sample_rate=44100:duration={duration}'])
    cmd.extend(['-c:v', 'libx264', '-pix_fmt', 'yuv420p'])
    if with_audio:
        cmd.extend(['-c:a', 'aac'])
    else:
        cmd.append('-an')
    if rotate_meta is not None:
        raw_tmp = dest.with_name(dest.stem + '_raw.mp4')
        cmd.append(str(raw_tmp))
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            raise RuntimeError(f'ffmpeg falhou ao gerar fixture: {res.stderr}')
        res2 = subprocess.run(
            ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-display_rotation', str(rotate_meta), '-i', str(raw_tmp), '-c', 'copy', str(dest)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        raw_tmp.unlink(missing_ok=True)
        if res2.returncode != 0:
            raise RuntimeError(f'ffmpeg falhou ao aplicar display_rotation: {res2.stderr}')
        return dest
    cmd.append(str(dest))
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        raise RuntimeError(f'ffmpeg falhou ao gerar fixture: {res.stderr}')
    return dest


class V2FeaturesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vdir = self.base / 'cache'
        self.wdir = self.base / 'work'
        self.fdir = self.wdir / 'framed'
        self.tdir = self.base / 'thumbs'
        self.vdir.mkdir()
        self.db_path = self.base / 'stories.sqlite3'
        self.lock_path = self.base / 'process.lock'
        self.session_path = self.base / 'session.json'
        self.session_path.write_text('{"ok": true}', encoding='utf-8')
        self.conn = stories.database(self.db_path)
        self.addCleanup(lambda: self.conn.close())
        self.scenarios = {
            s['id']: s
            for s in json.loads(FIXTURES_PATH.read_text(encoding='utf-8'))['scenarios']
        }

    def test_pausa_v2_skips_scheduled_without_consuming_or_replaying(self) -> None:
        scen = self.scenarios['PAUSA_V2']
        (self.vdir / 'v1.mp4').write_bytes(b'v1')
        (self.vdir / 'v2.mp4').write_bytes(b'v2')
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            cid = stories.ensure_cycle(self.conn)
        initial_order = [
            r['filename']
            for r in self.conn.execute(
                'SELECT v.filename FROM cycle_items ci JOIN videos v ON v.id=ci.video_id WHERE ci.cycle_id=? ORDER BY ci.position',
                (cid,),
            ).fetchall()
        ]

        clk_before = Clock(lambda: datetime(2026, 12, 2, 12, 0, tzinfo=TZ))
        p_state = set_pause_until(self.conn, scen['resumeDate'], clock=clk_before)
        self.assertTrue(p_state['active'])
        self.assertEqual(p_state['pause_until_day'], scen['resumeDate'])

        uploads = []

        class FakeCl:
            def video_upload_to_story(self, staged, thumbnail=None, resize_mode=None):
                uploads.append(staged.name)
                return type('S', (), {'pk': 'pk-v2'})()

        skipped_dt = datetime.fromisoformat(scen['skippedTriggerLocal'])
        with (
            patch.object(stories, 'VIDEO_DIR', self.vdir),
            patch.object(stories, 'WORK_DIR', self.wdir),
            patch.object(stories, 'DRIVE_ENABLED', False),
            patch.object(stories, 'POST_TIME', '09:00'),
            patch.object(stories, 'local_now', return_value=skipped_dt),
        ):
            stories.publish(self.conn, scheduled=True, cl_factory=lambda: FakeCl())

        self.assertEqual(len(uploads), scen['expectedScheduledReplayCalls'])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM attempts').fetchone()[0], 0)

        # Ordem intacta; retomar agendamento não publica por si só
        resumed = clear_pause(self.conn, clock=Clock(lambda: skipped_dt))
        self.assertFalse(resumed['active'])
        self.assertEqual(len(uploads), 0)
        after_order = [
            r['filename']
            for r in self.conn.execute(
                'SELECT v.filename FROM cycle_items ci JOIN videos v ON v.id=ci.video_id WHERE ci.cycle_id=? ORDER BY ci.position',
                (cid,),
            ).fetchall()
        ]
        self.assertEqual(initial_order, after_order)

        # Reativar pausa e testar publicação manual durante pausa (exige confirmação explícita)
        set_pause_until(self.conn, scen['resumeDate'], clock=clk_before)
        snap = get_dashboard_snapshot(
            self.conn,
            video_dir=self.vdir,
            clock=Clock(lambda: skipped_dt),
            probe_media=False,
            schedule_inspector=lambda: {'supported': True, 'exists': False, 'enabled': False, 'task_name': 'T'},
            session_path=self.session_path,
        )
        identity = snap['next_candidate']['identity']

        blocked_manual = publish_confirmed(
            self.conn,
            identity,
            allow_during_pause=False,
            uploader=lambda s, t, m: uploads.append(s) or type('S', (), {'pk': '1'})(),
            clock=Clock(lambda: skipped_dt),
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
        )
        self.assertFalse(blocked_manual['ok'])
        self.assertEqual(blocked_manual['code'], 'paused_confirmation_required')

        # Com confirmação explícita, publica e mantém pausa ativa depois
        probe_ok = {
            'format': {'duration': '10.0', 'size': '1000'},
            'streams': [{'codec_type': 'video', 'codec_name': 'h264', 'width': 1080, 'height': 1920}],
        }
        with (
            patch.object(stories, 'media_probe', return_value=probe_ok),
            patch.object(stories, 'make_thumbnail', side_effect=lambda p, output_path=None: p),
        ):
            ok_manual = publish_confirmed(
                self.conn,
                identity,
                allow_during_pause=True,
                uploader=lambda s, t, m: uploads.append(s) or type('S', (), {'pk': 'pk-manual-pause'})(),
                clock=Clock(lambda: skipped_dt),
                video_dir=self.vdir,
                work_dir=self.wdir,
                thumb_dir=self.tdir,
                lock_path=self.lock_path,
            )
        self.assertTrue(ok_manual['ok'])
        self.assertTrue(get_pause_state(self.conn, clock=Clock(lambda: skipped_dt))['active'])

    def test_real_ffmpeg_framing_horizontal_square_and_rotated_with_audio(self) -> None:
        horiz = _gen_synthetic_clip(self.vdir / 'horiz.mp4', 640, 360, duration=2.0, with_audio=True)
        square = _gen_synthetic_clip(self.vdir / 'square.mp4', 480, 480, duration=2.0, with_audio=True)
        rot90 = _gen_synthetic_clip(self.vdir / 'rot90.mp4', 640, 360, duration=2.0, with_audio=True, rotate_meta=90)

        h_meta = inspect_media_file(horiz)
        s_meta = inspect_media_file(square)
        r_meta = inspect_media_file(rot90)
        self.assertEqual(h_meta['orientation'], 'horizontal')
        self.assertEqual(s_meta['orientation'], 'quadrado')
        self.assertEqual(r_meta['orientation'], 'vertical')
        self.assertTrue(r_meta['ok'])

        orig_sha = stories.sha256_file(horiz)
        fit_res = render_framed_copy(horiz, 'fit', out_dir=self.fdir, original_sha256=orig_sha)
        self.assertEqual((fit_res.width, fit_res.height), (1080, 1920))
        self.assertTrue(fit_res.has_audio)
        self.assertEqual(stories.media_validate(fit_res.copy_path), [])
        self.assertEqual(stories.sha256_file(horiz), orig_sha)

        fill_res = render_framed_copy(square, 'fill', offset=-0.4, out_dir=self.fdir)
        self.assertEqual((fill_res.width, fill_res.height), (1080, 1920))
        self.assertTrue(fill_res.has_audio)
        self.assertEqual(stories.media_validate(fill_res.copy_path), [])

    def test_framing_cancel_disk_full_tampered_copy_and_cleanup(self) -> None:
        horiz = _gen_synthetic_clip(self.vdir / 'horiz_err.mp4', 640, 360, duration=2.0, with_audio=True)
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            stories.ensure_cycle(self.conn)

        # Disco cheio
        with self.assertRaises(RuntimeError) as ctx:
            render_framed_copy(
                horiz,
                'fit',
                out_dir=self.fdir,
                disk_usage_fn=lambda _: SimpleNamespace(free=1024),
            )
        self.assertIn('Espaço insuficiente', str(ctx.exception))

        # Cancelamento imediato
        ev = threading.Event()
        ev.set()
        with self.assertRaises(RuntimeError) as ctx_cancel:
            render_framed_copy(horiz, 'fit', out_dir=self.fdir, cancel_event=ev)
        self.assertIn('cancelada', str(ctx_cancel.exception).lower())

        # Cópia válida adulterada antes de publicar -> bloqueada sem upload
        snap = get_dashboard_snapshot(
            self.conn,
            video_dir=self.vdir,
            schedule_inspector=lambda: {'supported': True, 'exists': False, 'enabled': False, 'task_name': 'T'},
            session_path=self.session_path,
        )
        identity = dict(snap['next_candidate']['identity'])
        framed = render_framed_copy(horiz, 'fit', out_dir=self.fdir, original_sha256=identity['original_sha256'])
        identity['framed_copy_path'] = str(framed.copy_path)
        identity['framed_copy_sha256'] = framed.copy_sha256
        identity['framing_mode'] = framed.mode

        # Adultera cópia
        framed.copy_path.write_bytes(b'tampered-bytes')
        uploads = []
        res_tampered = publish_confirmed(
            self.conn,
            identity,
            uploader=lambda s, t, m: uploads.append(s) or type('S', (), {'pk': '1'})(),
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
        )
        self.assertFalse(res_tampered['ok'])
        self.assertEqual(res_tampered['code'], 'framed_copy_modified')
        self.assertEqual(len(uploads), 0)

        # Cleanup protege cópia referenciada e remove cópias antigas
        old_copy = self.fdir / 'old_unused.mp4'
        old_copy.write_bytes(b'old')
        os.utime(old_copy, (1000, 1000))
        protected_copy = self.fdir / 'in_use.mp4'
        protected_copy.write_bytes(b'keep')
        os.utime(protected_copy, (1000, 1000))

        removed = cleanup_abandoned_copies(self.fdir, protected_paths={protected_copy}, now_ts=200000.0)
        self.assertIn(old_copy, removed)
        self.assertTrue(protected_copy.exists())


if __name__ == '__main__':
    unittest.main()
