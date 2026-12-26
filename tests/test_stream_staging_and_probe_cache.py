import io
import os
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
from stories_app import framing
from stories_app.core import media as core_media
from stories_app.core import publish as core_publish
from stories_app.core import queries as core_queries
from stories_app.core.config import build_runtime_config
from stories_app.core.media import (
    clear_media_inspect_cache,
    inspect_media_file,
    media_probe_and_validate,
)
from stories_app.core.publish import execute_staged_publish
from stories_app.core.queries import copy_and_sha256, database, sha256_file
from stories_app.core.sync import sync_files
from stories_app.engine import Clock, get_dashboard_snapshot, publish_confirmed
from stories_app.engine import operations as engine_operations
from stories_app.ui.demo import make_synthetic_mp4

TZ = ZoneInfo("America/Sao_Paulo")


def _probe_ok() -> dict:
    return {
        "format": {"duration": "10.0", "size": "1024"},
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "h264",
                "width": 1080,
                "height": 1920,
            },
            {"codec_type": "audio", "codec_name": "aac"},
        ],
    }


class StreamStagingAndProbeCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_media_inspect_cache()
        self.addCleanup(clear_media_inspect_cache)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vdir = self.root / "cache"
        self.wdir = self.root / "work"
        self.fdir = self.root / "framed"
        self.tdir = self.root / "thumbs"
        self.vdir.mkdir()
        self.wdir.mkdir()
        self.fdir.mkdir()
        self.tdir.mkdir()
        self.db_path = self.root / "stories.sqlite3"
        self.session_path = self.root / "session.json"
        self.session_path.write_text('{"ok": true}', encoding="utf-8")
        self.lock_path = self.root / "process.lock"
        self.conn = stories.database(self.db_path)
        self.addCleanup(self.conn.close)

    def test_copy_and_sha256_matches_sha256_file_preserves_stat_and_cleans_up_on_error(
        self,
    ) -> None:
        src = self.root / "multi_chunk.bin"
        dst = self.root / "multi_chunk_copy.bin"
        payload = b"A" * (1024 * 1024) + b"B" * (512 * 1024) + b"C" * 123
        src.write_bytes(payload)
        os.utime(src, (1_700_000_000, 1_700_000_000))

        digest = copy_and_sha256(src, dst)
        self.assertEqual(digest, sha256_file(src))
        self.assertEqual(dst.read_bytes(), payload)
        self.assertEqual(int(dst.stat().st_mtime), int(src.stat().st_mtime))

        # Error during copy removes partial destination file
        bad_dst = self.root / "partial.bin"
        with (
            patch.object(
                core_queries.shutil, "copystat", side_effect=OSError("copystat failed")
            ),
            self.assertRaises(OSError),
        ):
            copy_and_sha256(src, bad_dst)
        self.assertFalse(bad_dst.exists())

    def test_unframed_manual_publish_uses_single_pass_staging_and_cleans_temp_files(
        self,
    ) -> None:
        clip = make_synthetic_mp4(
            self.vdir / "vertical.mp4",
            1080,
            1920,
            duration=2.0,
            fps=24,
            preset="ultrafast",
            faststart=True,
            strict=True,
        )
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            stories.ensure_cycle(self.conn)

        snap = get_dashboard_snapshot(
            self.conn,
            video_dir=self.vdir,
            probe_media=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            session_path=self.session_path,
        )
        identity = dict(snap["next_candidate"]["identity"])

        uploaded_paths: list[Path] = []
        with (
            patch.object(
                engine_operations, "sha256_file", wraps=sha256_file
            ) as spy_eng_sha,
            patch.object(core_publish, "sha256_file", wraps=sha256_file) as spy_pub_sha,
            patch.object(
                engine_operations, "copy_and_sha256", wraps=copy_and_sha256
            ) as spy_eng_copy,
            patch.object(
                core_publish, "copy_and_sha256", wraps=copy_and_sha256
            ) as spy_pub_copy,
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            res = publish_confirmed(
                self.conn,
                identity,
                uploader=lambda s, t, m: (
                    uploaded_paths.append(s) or SimpleNamespace(pk="pk-unframed")
                ),
                clock=Clock(lambda: datetime(2026, 12, 1, 10, 0, tzinfo=TZ)),
                video_dir=self.vdir,
                work_dir=self.wdir,
                thumb_dir=self.tdir,
                lock_path=self.lock_path,
            )

        self.assertTrue(res["ok"], res)
        self.assertEqual(spy_eng_sha.call_count, 0)
        self.assertEqual(spy_pub_sha.call_count, 0)
        self.assertEqual(spy_eng_copy.call_count, 1)
        self.assertEqual(spy_pub_copy.call_count, 0)
        self.assertEqual(len(uploaded_paths), 1)
        self.assertEqual(uploaded_paths[0].parent, self.wdir)
        self.assertNotEqual(uploaded_paths[0].resolve(), clip.resolve())
        self.assertEqual(list(self.wdir.iterdir()), [])

    def test_unframed_pre_claim_failures_and_claim_errors_cleanup_temp_staging(
        self,
    ) -> None:
        clip = self.vdir / "v_err.mp4"
        clip.write_bytes(b"original-video-bytes")
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            stories.ensure_cycle(self.conn)

        snap = get_dashboard_snapshot(
            self.conn,
            video_dir=self.vdir,
            probe_media=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            session_path=self.session_path,
        )
        identity = dict(snap["next_candidate"]["identity"])

        # 1. Claim rejection (claim_one returns None) cleans up temp staging file
        with patch.object(engine_operations, "claim_one", return_value=None):
            res_none = publish_confirmed(
                self.conn,
                identity,
                uploader=lambda s, t, m: SimpleNamespace(pk="never"),
                clock=Clock(lambda: datetime(2026, 12, 1, 10, 0, tzinfo=TZ)),
                video_dir=self.vdir,
                work_dir=self.wdir,
                thumb_dir=self.tdir,
                lock_path=self.lock_path,
            )
        self.assertFalse(res_none["ok"])
        self.assertEqual(res_none["code"], "not_eligible")
        self.assertEqual(list(self.wdir.iterdir()), [])

        # 2. Claim exception cleans up temp staging file
        with (
            patch.object(
                engine_operations, "claim_one", side_effect=RuntimeError("db busy")
            ),
            self.assertRaises(RuntimeError),
        ):
            publish_confirmed(
                self.conn,
                identity,
                uploader=lambda s, t, m: SimpleNamespace(pk="never"),
                clock=Clock(lambda: datetime(2026, 12, 1, 10, 0, tzinfo=TZ)),
                video_dir=self.vdir,
                work_dir=self.wdir,
                thumb_dir=self.tdir,
                lock_path=self.lock_path,
            )
        self.assertEqual(list(self.wdir.iterdir()), [])

        # 3. Source modified cleans up temp staging file and inserts 0 attempts
        clip.write_bytes(b"tampered-video-bytes")
        res_mod = publish_confirmed(
            self.conn,
            identity,
            uploader=lambda s, t, m: SimpleNamespace(pk="never"),
            clock=Clock(lambda: datetime(2026, 12, 1, 10, 0, tzinfo=TZ)),
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
        )
        self.assertFalse(res_mod["ok"])
        self.assertEqual(res_mod["code"], "source_modified")
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0
        )
        self.assertEqual(list(self.wdir.iterdir()), [])

    def test_framed_manual_publish_probes_framed_copy_once_and_skips_unchanged_source_rehash(
        self,
    ) -> None:
        horiz = make_synthetic_mp4(
            self.vdir / "horiz.mp4",
            640,
            360,
            duration=2.0,
            fps=24,
            preset="ultrafast",
            faststart=True,
            strict=True,
        )
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            stories.ensure_cycle(self.conn)

        snap = get_dashboard_snapshot(
            self.conn,
            video_dir=self.vdir,
            probe_media=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            session_path=self.session_path,
        )
        identity = dict(snap["next_candidate"]["identity"])

        orig_subproc_run = core_media.subprocess.run
        ffprobe_targets: list[str] = []

        def tracking_run(cmd, *args, **kwargs):
            if cmd and str(cmd[0]) == "ffprobe":
                ffprobe_targets.append(Path(cmd[-1]).name)
            return orig_subproc_run(cmd, *args, **kwargs)

        with (
            patch.object(core_media.subprocess, "run", side_effect=tracking_run),
            patch.object(framing, "sha256_file", wraps=sha256_file) as spy_framing_sha,
            patch.object(
                engine_operations, "sha256_file", wraps=sha256_file
            ) as spy_eng_sha,
            patch.object(core_publish, "sha256_file", wraps=sha256_file) as spy_pub_sha,
            patch.object(
                engine_operations, "copy_and_sha256", wraps=copy_and_sha256
            ) as spy_eng_copy,
            patch.object(
                core_publish, "copy_and_sha256", wraps=copy_and_sha256
            ) as spy_pub_copy,
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            framed = framing.render_framed_copy(
                horiz,
                "fit",
                out_dir=self.fdir,
                original_sha256=identity["original_sha256"],
            )
            # Only 1 sha256_file call inside render_framed_copy (for out_path); source re-hash skipped!
            self.assertEqual(spy_framing_sha.call_count, 1)
            self.assertEqual(spy_framing_sha.call_args.args[0], framed.copy_path)

            identity["framed_copy_path"] = str(framed.copy_path)
            identity["framed_copy_sha256"] = framed.copy_sha256
            identity["framing_mode"] = framed.mode

            res = publish_confirmed(
                self.conn,
                identity,
                uploader=lambda s, t, m: SimpleNamespace(pk="pk-framed"),
                clock=Clock(lambda: datetime(2026, 12, 2, 10, 0, tzinfo=TZ)),
                video_dir=self.vdir,
                work_dir=self.wdir,
                thumb_dir=self.tdir,
                lock_path=self.lock_path,
            )

        self.assertTrue(res["ok"], res)
        # Source stat matched DB -> 0 sha256_file calls in engine or publish
        self.assertEqual(spy_eng_sha.call_count, 0)
        self.assertEqual(spy_pub_sha.call_count, 0)
        # Single-pass copy_and_sha256 called once (pre-claim staging in engine), 0 times in publish
        self.assertEqual(spy_eng_copy.call_count, 1)
        self.assertEqual(spy_pub_copy.call_count, 0)
        # ffprobe executed ONCE on source + ONCE on framed copy (cache hit in publish_confirmed!)
        framed_probes = [
            name for name in ffprobe_targets if name == framed.copy_path.name
        ]
        self.assertEqual(
            len(framed_probes),
            1,
            f"Expected 1 ffprobe on framed copy, got {ffprobe_targets}",
        )
        self.assertEqual(list(self.wdir.iterdir()), [])

    def test_framed_source_rehashes_when_stat_missing_or_changed_and_render_detects_source_mutation(
        self,
    ) -> None:
        horiz = make_synthetic_mp4(
            self.vdir / "horiz_stat.mp4",
            640,
            360,
            duration=2.0,
            fps=24,
            preset="ultrafast",
            faststart=True,
            strict=True,
        )
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            stories.ensure_cycle(self.conn)

        snap = get_dashboard_snapshot(
            self.conn,
            video_dir=self.vdir,
            probe_media=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            session_path=self.session_path,
        )
        identity = dict(snap["next_candidate"]["identity"])
        framed = framing.render_framed_copy(
            horiz,
            "fit",
            out_dir=self.fdir,
            original_sha256=identity["original_sha256"],
        )
        identity["framed_copy_path"] = str(framed.copy_path)
        identity["framed_copy_sha256"] = framed.copy_sha256
        identity["framing_mode"] = framed.mode

        # 1. Missing DB stat metadata triggers fallback sha256_file(source) and still succeeds if unchanged
        with self.conn:
            self.conn.execute("UPDATE videos SET file_size=NULL, mtime_ns=NULL")
        with (
            patch.object(
                engine_operations, "sha256_file", wraps=sha256_file
            ) as spy_eng_sha,
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            res_ok = publish_confirmed(
                self.conn,
                identity,
                uploader=lambda s, t, m: SimpleNamespace(pk="pk-stat-null"),
                clock=Clock(lambda: datetime(2026, 12, 3, 10, 0, tzinfo=TZ)),
                video_dir=self.vdir,
                work_dir=self.wdir,
                thumb_dir=self.tdir,
                lock_path=self.lock_path,
            )
        self.assertTrue(res_ok["ok"], res_ok)
        self.assertEqual(spy_eng_sha.call_count, 1)

        # 2. render_framed_copy detects source mutation during FFmpeg and discards output
        horiz2 = make_synthetic_mp4(
            self.vdir / "horiz_mutate.mp4",
            640,
            360,
            duration=2.0,
            fps=24,
            preset="ultrafast",
            faststart=True,
            strict=True,
        )
        orig_sha2 = sha256_file(horiz2)
        orig_popen = subprocess.Popen

        class MutatingPopen:
            def __init__(self, cmd, **kwargs):
                out_p = Path(cmd[-1])
                out_p.write_bytes(b"fake-output")
                # Mutate source while FFmpeg is "running"
                horiz2.write_bytes(b"mutated-source-during-ffmpeg")
                self.stdout = io.StringIO("out_time_us=1000000\n")
                self.stderr = io.StringIO("")

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        def selective_popen(cmd, *args, **kwargs):
            if cmd and str(cmd[0]) == "ffmpeg":
                return MutatingPopen(cmd, **kwargs)
            return orig_popen(cmd, *args, **kwargs)

        with (
            patch.object(framing.subprocess, "Popen", side_effect=selective_popen),
            self.assertRaisesRegex(RuntimeError, "arquivo original mudou"),
        ):
            framing.render_framed_copy(
                horiz2, "fit", out_dir=self.fdir, original_sha256=orig_sha2
            )

    def test_scheduled_cli_publish_single_pass_and_custom_sha256_override(self) -> None:
        clip = make_synthetic_mp4(
            self.vdir / "sched.mp4",
            1080,
            1920,
            duration=2.0,
            fps=24,
            preset="ultrafast",
            faststart=True,
            strict=True,
        )
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            stories.ensure_cycle(self.conn)

        uploads: list[Path] = []
        fake_cl = SimpleNamespace(
            video_upload_to_story=lambda p, thumbnail=None, resize_mode=None: (
                uploads.append(p) or SimpleNamespace(pk="pk-sched")
            )
        )

        with (
            patch.object(stories, "VIDEO_DIR", self.vdir),
            patch.object(stories, "WORK_DIR", self.wdir),
            patch.object(stories, "DRIVE_ENABLED", False),
            patch.object(stories, "POST_TIME", "09:00"),
            patch.object(
                stories,
                "local_now",
                return_value=datetime(2026, 12, 4, 10, 0, tzinfo=TZ),
            ),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(
                core_publish, "copy_and_sha256", wraps=copy_and_sha256
            ) as spy_copy,
            patch.object(core_publish, "sha256_file", wraps=sha256_file) as spy_sha,
            patch.object(
                stories, "_core_sha256_file", wraps=sha256_file
            ) as spy_stories_sha,
        ):
            stories.publish(self.conn, scheduled=True, cl_factory=lambda: fake_cl)

        self.assertEqual(len(uploads), 1)
        self.assertEqual(spy_copy.call_count, 1)
        self.assertEqual(spy_sha.call_count, 0)
        self.assertEqual(spy_stories_sha.call_count, 0)
        self.assertEqual(list(self.wdir.iterdir()), [])

        # Custom sha256_fn passed directly to execute_staged_publish falls back to copy2 + sha256_fn
        cfg = build_runtime_config(root=self.root, load_dotenv_file=False)
        cfg.video_dir.mkdir(parents=True, exist_ok=True)
        clip2 = cfg.video_dir / "direct.mp4"
        clip2.write_bytes(clip.read_bytes())
        conn2 = database(config=cfg)
        self.addCleanup(conn2.close)
        sync_files(conn2, config=cfg)
        att_id, item = core_queries.claim_one(conn2, "2026-12-05")
        custom_calls: list[Path] = []

        def custom_hash(p: Path) -> str:
            custom_calls.append(p)
            return "f" * 64

        with patch.object(
            core_publish, "copy_and_sha256", wraps=copy_and_sha256
        ) as spy_copy2:
            res = execute_staged_publish(
                conn2,
                attempt_id=att_id,
                upload_source=clip2,
                expected_sha256=item["sha256"],
                start_local_day="2026-12-05",
                filename=item["filename"],
                cycle_id=item["cycle_id"],
                config=cfg,
                probe_fn=lambda _p: _probe_ok(),
                thumbnail_fn=lambda p, output_path=None: p,
                sha256_fn=custom_hash,
                uploader=lambda s, t, m: SimpleNamespace(pk="never"),
            )
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "failed")
        self.assertEqual(len(custom_calls), 1)
        self.assertEqual(spy_copy2.call_count, 0)
        self.assertFalse((cfg.work_dir / f"{att_id}.mp4").exists())

    def test_shared_raw_probe_cache_reuse_invalidation_defensive_copy_and_custom_bypass(
        self,
    ) -> None:
        clip = make_synthetic_mp4(
            self.vdir / "probe_cache.mp4",
            1080,
            1920,
            duration=2.0,
            fps=24,
            preset="ultrafast",
            faststart=True,
            strict=True,
        )
        orig_subproc_run = core_media.subprocess.run
        ffprobe_count = 0

        def counting_run(cmd, *args, **kwargs):
            nonlocal ffprobe_count
            if cmd and str(cmd[0]) == "ffprobe":
                ffprobe_count += 1
            return orig_subproc_run(cmd, *args, **kwargs)

        with patch.object(core_media.subprocess, "run", side_effect=counting_run):
            # 1. inspect_media_file populates both inspect and raw probe caches
            info = inspect_media_file(clip)
            self.assertTrue(info["ok"])
            self.assertEqual(ffprobe_count, 1)

            # 2. media_probe_and_validate reuses cached raw probe dict (0 new ffprobe calls)
            raw1, issues1 = media_probe_and_validate(clip)
            self.assertEqual(issues1, [])
            self.assertIsNotNone(raw1)
            self.assertEqual(ffprobe_count, 1)

            # 3. Mutating returned dict does not corrupt cache
            assert raw1 is not None
            raw1["streams"].clear()
            raw2, issues2 = media_probe_and_validate(clip)
            self.assertEqual(issues2, [])
            assert raw2 is not None
            self.assertTrue(len(raw2["streams"]) >= 1)
            self.assertEqual(ffprobe_count, 1)

            # 4. Custom probe_fn bypasses raw probe cache
            custom_probe_calls = 0

            def custom_probe(_p: Path) -> dict:
                nonlocal custom_probe_calls
                custom_probe_calls += 1
                return _probe_ok()

            _, issues_custom = media_probe_and_validate(clip, probe_fn=custom_probe)
            self.assertEqual(issues_custom, [])
            self.assertEqual(custom_probe_calls, 1)
            self.assertEqual(ffprobe_count, 1)

            # 5. clear_media_inspect_cache clears raw probe cache too
            clear_media_inspect_cache()
            _, issues3 = media_probe_and_validate(clip)
            self.assertEqual(issues3, [])
            self.assertEqual(ffprobe_count, 2)

            # 6. Modifying file mtime/size invalidates raw probe cache
            st = clip.stat()
            os.utime(clip, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
            _, issues4 = media_probe_and_validate(clip)
            self.assertEqual(issues4, [])
            self.assertEqual(ffprobe_count, 3)


if __name__ == "__main__":
    unittest.main()
