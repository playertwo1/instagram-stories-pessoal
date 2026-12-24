"""Testes unitários da camada compartilhada stories_app/core/ e garantias arquiteturais."""

from __future__ import annotations

import io
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import stories
from stories_app import settings_store as ss
from stories_app.core import (
    MANUAL_POSTED_STORY_PK,
    RESOLUTION_NOTE_NOT_POSTED,
    RESOLUTION_NOTE_POSTED,
    RuntimeConfig,
    build_runtime_config,
    claim_one,
    clear_media_inspect_cache,
    database,
    ensure_cycle,
    execute_staged_publish,
    find_posted_for_day,
    format_local_dt,
    format_local_hhmm,
    has_posted_for_day,
    media_validate,
    parse_utc_iso_to_local,
    run_sync_sequence,
    sync_files,
)
from stories_app.core import (
    inspect_media_file as core_inspect_media_file,
)
from stories_app.core import (
    queries as core_queries,
)
from stories_app.engine import (
    Clock,
    get_dashboard_snapshot,
    publish_confirmed,
    resolve_attempt,
    sync_queue,
)
from stories_app.engine import (
    inspect_media_file as engine_inspect_media_file,
)

TZ = ZoneInfo("America/Sao_Paulo")


def _probe_ok() -> dict:
    return {
        "format": {"duration": "12.0", "size": "1048576"},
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


def _make_config(tmp: Path) -> RuntimeConfig:
    cfg = build_runtime_config(
        root=tmp,
        load_dotenv_file=False,
        env={
            "DRIVE_ENABLED": "false",
            "DRIVE_REMOTE": "gdrive:InstagramStories/Entrada",
            "TIMEZONE": "America/Sao_Paulo",
            "POST_TIME": "09:00",
        },
    )
    cfg.video_dir.mkdir(parents=True, exist_ok=True)
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    cfg.work_dir.mkdir(parents=True, exist_ok=True)
    return cfg


class ImportIsolationTests(unittest.TestCase):
    def test_import_order_independence_and_no_circular_or_ui_deps(self):
        repo_root = str(Path(__file__).resolve().parents[1])
        # Testa várias permutações (incluindo todas as ordens começando por cada módulo).
        orders = [
            (
                "stories_app.core",
                "stories_app.engine",
                "stories_app.settings_store",
                "stories",
            ),
            (
                "stories_app.engine",
                "stories_app.settings_store",
                "stories_app.core",
                "stories",
            ),
            (
                "stories_app.settings_store",
                "stories",
                "stories_app.engine",
                "stories_app.core",
            ),
            (
                "stories",
                "stories_app.core",
                "stories_app.settings_store",
                "stories_app.engine",
            ),
        ]
        for order in orders:
            code = "; ".join(f"import {m}" for m in order)
            res = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    f"import sys; sys.path.insert(0, {repo_root!r}); {code}",
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, f"Falha na ordem {order}: {res.stderr}")

        # Verifica que core, engine e settings_store não importam stories nem PySide6.
        check_code = (
            f"import sys; sys.path.insert(0, {repo_root!r}); "
            "import stories_app.core, stories_app.engine, stories_app.settings_store; "
            'assert "stories" not in sys.modules, "stories foi importado indevidamente"; '
            'assert "PySide6" not in sys.modules, "PySide6 foi importado indevidamente"'
        )
        res = subprocess.run(
            [sys.executable, "-c", check_code],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr)


class CoreServiceLayerTests(unittest.TestCase):
    def test_runtime_config_and_settings_store_apply(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(Path(d))
            fake_stories = SimpleNamespace(
                DRIVE_ENABLED=True,
                DRIVE_REMOTE="gdrive:old/path",
                TIMEZONE="America/Sao_Paulo",
                POST_TIME="09:00",
            )
            with patch.dict("os.environ", {}, clear=False):
                updated = ss.apply_to_runtime(
                    {
                        "IG_USERNAME": "demo_user",
                        "DRIVE_ENABLED": "false",
                        "DRIVE_REMOTE": "gdrive:Nova/Pasta",
                        "TIMEZONE": "America/Manaus",
                        "POST_TIME": "14:30",
                    },
                    fake_stories,
                    config=cfg,
                )
            self.assertIs(updated, cfg)
            self.assertFalse(cfg.drive_enabled)
            self.assertEqual(cfg.drive_remote, "gdrive:Nova/Pasta")
            self.assertEqual(cfg.timezone, "America/Manaus")
            self.assertEqual(cfg.post_time, "14:30")
            self.assertFalse(fake_stories.DRIVE_ENABLED)
            self.assertEqual(fake_stories.POST_TIME, "14:30")
            self.assertEqual(fake_stories.TIMEZONE, "America/Manaus")

    def test_core_queries_utc_parsing_and_already_posted_predicate(self):
        dt = parse_utc_iso_to_local("2026-12-01T12:30:00Z", "America/Sao_Paulo")
        self.assertIsNotNone(dt)
        self.assertEqual(
            format_local_dt("2026-12-01T12:30:00Z", "America/Sao_Paulo"),
            "01/12/2026 09:30",
        )
        self.assertEqual(
            format_local_hhmm("2026-12-01T12:30:00Z", "America/Sao_Paulo"), "09:30"
        )
        self.assertIsNone(parse_utc_iso_to_local("invalido", "America/Sao_Paulo"))

        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(Path(d))
            (cfg.video_dir / "a.mp4").write_bytes(b"video-a")
            conn = database(config=cfg)
            try:
                sync_files(conn, config=cfg)
                claim = claim_one(
                    conn, "2026-12-01", started_at="2026-12-01T12:00:00+00:00"
                )
                self.assertIsNotNone(claim)
                attempt_id, item = claim
                self.assertFalse(has_posted_for_day(conn, "2026-12-01"))

                fixed_now = datetime(2026, 12, 1, 9, 5, tzinfo=TZ)
                res = execute_staged_publish(
                    conn,
                    attempt_id=attempt_id,
                    upload_source=cfg.video_dir / item["filename"],
                    expected_sha256=item["sha256"],
                    start_local_day="2026-12-01",
                    filename=item["filename"],
                    cycle_id=item["cycle_id"],
                    config=cfg,
                    local_now_fn=lambda: fixed_now,
                    probe_fn=lambda _p: _probe_ok(),
                    thumbnail_fn=lambda p, output_path=None: p,
                    uploader=lambda _p, _t, _m: SimpleNamespace(pk="story-999"),
                )
                self.assertTrue(res.ok)
                self.assertEqual(res.story_pk, "story-999")
                self.assertTrue(has_posted_for_day(conn, "2026-12-01"))
                posted = find_posted_for_day(conn, "2026-12-01", include_video=True)
                self.assertIsNotNone(posted)
                self.assertEqual(posted["filename"], "a.mp4")
            finally:
                conn.close()

    def test_run_sync_sequence_records_success_and_sanitized_failure(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(Path(d))
            (cfg.video_dir / "v1.mp4").write_bytes(b"one")
            conn = database(config=cfg)
            try:
                ok_res = run_sync_sequence(conn, config=cfg, drive_sync_fn=lambda: None)
                self.assertTrue(ok_res.ok)
                self.assertEqual(ok_res.count, 1)
                row = conn.execute("SELECT * FROM sync_metadata WHERE id=1").fetchone()
                self.assertEqual(row["stale"], 0)
                self.assertIsNone(row["last_error"])

                def _boom():
                    raise RuntimeError(
                        "Falha no rclone; connection timed out password=segredo"
                    )

                err_res = run_sync_sequence(conn, config=cfg, drive_sync_fn=_boom)
                self.assertFalse(err_res.ok)
                self.assertEqual(err_res.error_code, "network_error")
                row2 = conn.execute("SELECT * FROM sync_metadata WHERE id=1").fetchone()
                self.assertEqual(row2["stale"], 1)
                self.assertNotIn("segredo", row2["last_error"])
            finally:
                conn.close()

    def test_single_pass_ffprobe_in_inspect_and_publish_paths(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(Path(d))
            clip = cfg.video_dir / "single.mp4"
            clip.write_bytes(b"fake-mp4-bytes")
            calls = []

            def counting_probe(path: Path) -> dict:
                calls.append(path)
                return _probe_ok()

            # 1. core.inspect_media_file -> 1 chamada
            meta = core_inspect_media_file(clip, probe_fn=counting_probe)
            self.assertTrue(meta["ok"])
            self.assertEqual(len(calls), 1)

            # 2. media_validate com probe_data pré-coletado -> 0 novas chamadas
            issues = media_validate(
                clip, probe_data=_probe_ok(), probe_fn=counting_probe
            )
            self.assertEqual(issues, [])
            self.assertEqual(len(calls), 1)

            # 3. engine.inspect_media_file (cache limpo) -> 1 chamada
            clear_media_inspect_cache()
            calls.clear()
            with patch.object(stories, "media_probe", side_effect=counting_probe):
                meta2 = engine_inspect_media_file(clip)
            self.assertTrue(meta2["ok"])
            self.assertEqual(len(calls), 1)

            # 4. stories.publish() -> 1 chamada de ffprobe
            conn = database(config=cfg)
            try:
                fixed = datetime(2026, 12, 2, 9, 10, tzinfo=TZ)
                calls.clear()
                fake_cl = SimpleNamespace(
                    video_upload_to_story=lambda *a, **k: SimpleNamespace(pk="pk-cli-1")
                )
                with (
                    patch.object(stories, "VIDEO_DIR", cfg.video_dir),
                    patch.object(stories, "WORK_DIR", cfg.work_dir),
                    patch.object(stories, "DRIVE_ENABLED", False),
                    patch.object(stories, "POST_TIME", "09:00"),
                    patch.object(stories, "local_now", return_value=fixed),
                    patch.object(stories, "media_probe", side_effect=counting_probe),
                    patch.object(
                        stories,
                        "make_thumbnail",
                        side_effect=lambda p, output_path=None: p,
                    ),
                ):
                    stories.publish(conn, scheduled=False, cl_factory=lambda: fake_cl)
                self.assertEqual(len(calls), 1)

                # 5. engine.publish_confirmed() -> 1 chamada de ffprobe
                clip2 = cfg.video_dir / "second.mp4"
                clip2.write_bytes(b"fake-mp4-bytes-2")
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
                identity = snap["next_candidate"]["identity"]
                calls.clear()
                with (
                    patch.object(stories, "media_probe", side_effect=counting_probe),
                    patch.object(
                        stories,
                        "make_thumbnail",
                        side_effect=lambda p, output_path=None: p,
                    ),
                ):
                    res = publish_confirmed(
                        conn,
                        identity,
                        uploader=lambda _p, _t, _m: SimpleNamespace(pk="pk-eng-2"),
                        clock=Clock(lambda: datetime(2026, 12, 3, 9, 10, tzinfo=TZ)),
                        video_dir=cfg.video_dir,
                        work_dir=cfg.work_dir,
                        lock_path=cfg.state_dir / "process.lock",
                        config=cfg,
                    )
                self.assertTrue(res["ok"])
                self.assertEqual(len(calls), 1)
            finally:
                conn.close()

    def test_cli_publish_verifies_staged_sha256_and_sanitizes_errors(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(Path(d))
            clip = cfg.video_dir / "clip.mp4"
            clip.write_bytes(b"original-bytes")
            conn = database(config=cfg)
            fixed = datetime(2026, 12, 4, 9, 10, tzinfo=TZ)
            try:
                # Caso 1: SHA-256 divergente no arquivo staged impede upload.
                stories.sync_files(conn, cfg.video_dir)
                uploads = []
                fake_cl = SimpleNamespace(
                    video_upload_to_story=lambda *a, **k: uploads.append(1)
                )
                with (
                    patch.object(stories, "VIDEO_DIR", cfg.video_dir),
                    patch.object(stories, "WORK_DIR", cfg.work_dir),
                    patch.object(stories, "DRIVE_ENABLED", False),
                    patch.object(stories, "POST_TIME", "09:00"),
                    patch.object(stories, "local_now", return_value=fixed),
                    patch.object(stories, "media_probe", return_value=_probe_ok()),
                    patch.object(
                        stories,
                        "make_thumbnail",
                        side_effect=lambda p, output_path=None: p,
                    ),
                    patch.object(stories, "sha256_file", return_value="0" * 64),
                ):
                    stories.publish(conn, scheduled=False, cl_factory=lambda: fake_cl)
                self.assertEqual(uploads, [])
                att = conn.execute(
                    "SELECT * FROM attempts ORDER BY id DESC LIMIT 1"
                ).fetchone()
                self.assertEqual(att["status"], "failed")
                self.assertIn("SHA-256", att["error"])
                self.assertFalse((cfg.work_dir / f"{att['id']}.mp4").exists())

                # Caso 2: Erro no upload com segredo é sanitizado via classify_error().
                def _fail_upload(*_a, **_k):
                    raise RuntimeError(
                        "login_required sessionid=super-secret-token-999"
                    )

                fail_cl = SimpleNamespace(video_upload_to_story=_fail_upload)
                with (
                    patch.object(stories, "VIDEO_DIR", cfg.video_dir),
                    patch.object(stories, "WORK_DIR", cfg.work_dir),
                    patch.object(stories, "DRIVE_ENABLED", False),
                    patch.object(stories, "POST_TIME", "09:00"),
                    patch.object(stories, "local_now", return_value=fixed),
                    patch.object(stories, "media_probe", return_value=_probe_ok()),
                    patch.object(
                        stories,
                        "make_thumbnail",
                        side_effect=lambda p, output_path=None: p,
                    ),
                ):
                    stories.publish(conn, scheduled=False, cl_factory=lambda: fail_cl)
                att2 = conn.execute(
                    "SELECT * FROM attempts ORDER BY id DESC LIMIT 1"
                ).fetchone()
                self.assertEqual(att2["status"], "unknown")
                self.assertNotIn("super-secret-token-999", att2["error"])
                self.assertIn("Sessão expirada", att2["error"])
            finally:
                conn.close()

    def test_cli_resolve_and_engine_resolve_record_finished_at_and_cleanup(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(Path(d))
            (cfg.video_dir / "r1.mp4").write_bytes(b"video-r1")
            (cfg.video_dir / "r2.mp4").write_bytes(b"video-r2")
            conn = database(config=cfg)
            try:
                sync_files(conn, config=cfg)
                # 1. stories.resolve() -> posted grava finished_at, resolved_at, nota e apaga staged.
                att1, _ = claim_one(conn, "2026-12-05")
                staged1 = cfg.work_dir / f"{att1}.mp4"
                staged1.write_bytes(b"staged-1")
                with patch.object(stories, "WORK_DIR", cfg.work_dir):
                    stories.resolve(conn, "posted", attempt_id=att1)
                row1 = conn.execute(
                    "SELECT * FROM attempts WHERE id=?", (att1,)
                ).fetchone()
                self.assertEqual(row1["status"], "posted")
                self.assertIsNotNone(row1["finished_at"])
                self.assertIsNotNone(row1["resolved_at"])
                self.assertEqual(row1["resolution_note"], RESOLUTION_NOTE_POSTED)
                self.assertFalse(staged1.exists())

                # 2. stories.resolve() -> not-posted grava finished_at, resolved_at, nota e apaga staged.
                att2, _ = claim_one(conn, "2026-12-06")
                staged2 = cfg.work_dir / f"{att2}.mp4"
                staged2.write_bytes(b"staged-2")
                with patch.object(stories, "WORK_DIR", cfg.work_dir):
                    stories.resolve(conn, "not-posted", attempt_id=att2)
                row2 = conn.execute(
                    "SELECT * FROM attempts WHERE id=?", (att2,)
                ).fetchone()
                self.assertEqual(row2["status"], "failed")
                self.assertIsNotNone(row2["finished_at"])
                self.assertIsNotNone(row2["resolved_at"])
                self.assertEqual(row2["resolution_note"], RESOLUTION_NOTE_NOT_POSTED)
                self.assertFalse(staged2.exists())

                # 3. engine.resolve_attempt() produz o mesmo estado persistido.
                att3, _ = claim_one(conn, "2026-12-07")
                staged3 = cfg.work_dir / f"{att3}.mp4"
                staged3.write_bytes(b"staged-3")
                res = resolve_attempt(
                    conn,
                    att3,
                    "posted",
                    work_dir=cfg.work_dir,
                    clock=Clock(lambda: datetime(2026, 12, 7, 10, 0, tzinfo=TZ)),
                    config=cfg,
                )
                self.assertTrue(res["ok"])
                row3 = conn.execute(
                    "SELECT * FROM attempts WHERE id=?", (att3,)
                ).fetchone()
                self.assertEqual(row3["status"], "posted")
                self.assertIsNotNone(row3["finished_at"])
                self.assertIsNotNone(row3["resolved_at"])
                self.assertEqual(row3["resolution_note"], RESOLUTION_NOTE_POSTED)
                self.assertFalse(staged3.exists())
            finally:
                conn.close()


class CoreContractsAndIndexesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vdir = self.base / "cache"
        self.wdir = self.base / "work"
        self.tdir = self.base / "thumbs"
        self.vdir.mkdir()
        self.db_path = self.base / "stories.sqlite3"
        self.lock_path = self.base / "process.lock"
        self.session_path = self.base / "session.json"
        self.session_path.write_text('{"ok": true}', encoding="utf-8")
        self.conn = stories.database(self.db_path)
        self.addCleanup(self.conn.close)

    def _add_video(self, name: str, data: bytes) -> Path:
        p = self.vdir / name
        p.write_bytes(data)
        stories.sync_files(self.conn, self.vdir)
        return p

    def test_cli_publish_and_resolve_preserve_stdout_stderr_contracts(self) -> None:
        self._add_video("cli.mp4", b"cli-video")
        with self.conn:
            stories.ensure_cycle(self.conn)

        class TimeoutClient:
            def video_upload_to_story(self, staged, thumbnail=None, resize_mode=None):
                raise TimeoutError("socket timeout")

        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(stories, "VIDEO_DIR", self.vdir),
            patch.object(stories, "WORK_DIR", self.wdir),
            patch.object(stories, "DRIVE_ENABLED", False),
            patch.object(
                stories,
                "local_now",
                return_value=datetime(2026, 12, 10, 10, 0, tzinfo=TZ),
            ),
            patch.object(stories, "media_probe", return_value=_probe_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            stories.publish(
                self.conn, scheduled=False, cl_factory=lambda: TimeoutClient()
            )

        self.assertIn("Tentativa 1:", out.getvalue())
        self.assertIn("RESULTADO INCERTO:", err.getvalue())
        self.assertIn("socket timeout", err.getvalue())
        self.assertTrue((self.wdir / "1.mp4").exists())

        # Resolve as posted via CLI
        out2 = io.StringIO()
        with patch.object(stories, "WORK_DIR", self.wdir), redirect_stdout(out2):
            stories.resolve(self.conn, "posted")
        self.assertIn("Marcado como publicado", out2.getvalue())
        self.assertFalse((self.wdir / "1.mp4").exists())
        row = self.conn.execute(
            "SELECT status, story_pk, resolution_note FROM attempts WHERE id=1"
        ).fetchone()
        self.assertEqual(row["status"], "posted")
        self.assertEqual(row["story_pk"], MANUAL_POSTED_STORY_PK)
        self.assertEqual(row["resolution_note"], RESOLUTION_NOTE_POSTED)

        # Calling resolve again prints empty message
        out3 = io.StringIO()
        with patch.object(stories, "WORK_DIR", self.wdir), redirect_stdout(out3):
            stories.resolve(self.conn, "posted")
        self.assertIn("Não há publicação incerta a resolver.", out3.getvalue())

    def test_engine_sync_publish_and_resolve_parity(self) -> None:
        self._add_video("eng.mp4", b"eng-video")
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
        self.assertTrue(sres["ok"])
        self.assertEqual(sres["count"], 1)

        with patch.object(stories, "media_probe", return_value=_probe_ok()):
            snap = get_dashboard_snapshot(
                self.conn,
                video_dir=self.vdir,
                clock=Clock(lambda: datetime(2026, 12, 11, 9, 0, tzinfo=TZ)),
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": False,
                    "enabled": False,
                    "task_name": "T",
                },
                session_path=self.session_path,
            )
        identity = snap["next_candidate"]["identity"]

        # publish_confirmed with do_sync=True failure returns sanitized error dict
        fail_sync = publish_confirmed(
            self.conn,
            identity,
            do_sync=True,
            drive_sync_fn=lambda: (_ for _ in ()).throw(
                RuntimeError("Falha no rclone; connection timed out")
            ),
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
            clock=Clock(lambda: datetime(2026, 12, 11, 9, 5, tzinfo=TZ)),
        )
        self.assertFalse(fail_sync["ok"])
        self.assertEqual(fail_sync["code"], "network_error")

        # resolve_attempt rejects invalid resolution
        with self.assertRaises(ValueError):
            resolve_attempt(self.conn, 999, "invalid")

        # resolve_attempt returns ok=False when attempt does not exist
        not_found = resolve_attempt(self.conn, 999, "posted", work_dir=self.wdir)
        self.assertFalse(not_found["ok"])

    def test_database_creates_secondary_indexes_on_fresh_and_legacy_db(self) -> None:
        expected_indexes = {
            "idx_cycles_open",
            "idx_cycle_items_cycle_pos",
            "idx_cycle_items_cycle_status_pos",
            "idx_attempts_status_id",
            "idx_attempts_eff_day_id",
            "idx_attempts_posted_local_day",
            "idx_attempts_posted_plausible_day",
        }

        def index_names(conn: sqlite3.Connection) -> set[str]:
            return {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                ).fetchall()
            }

        # Fresh database + idempotent reopen
        self.assertTrue(expected_indexes.issubset(index_names(self.conn)))
        reopened = stories.database(self.db_path)
        self.addCleanup(reopened.close)
        self.assertTrue(expected_indexes.issubset(index_names(reopened)))

        # Legacy database without migrated columns on videos or attempts
        legacy_path = self.base / "legacy.sqlite3"
        raw = sqlite3.connect(str(legacy_path))
        raw.executescript("""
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
        """)
        raw.execute(
            "INSERT INTO videos(sha256, filename, active, first_seen_at) VALUES('sha-leg', 'legacy.mp4', 1, '2026-01-01T00:00:00+00:00')"
        )
        raw.execute(
            "INSERT INTO cycles(started_at) VALUES('2026-01-01T00:00:00+00:00')"
        )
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
        found = find_posted_for_day(upgraded_again, "2026-01-02", include_video=True)
        self.assertIsNotNone(found)
        self.assertEqual(found["filename"], "legacy.mp4")

    def test_explain_query_plan_uses_indexes_and_preserves_rollover_semantics(
        self,
    ) -> None:
        self._add_video("v1.mp4", b"v1")
        self._add_video("v2.mp4", b"v2")
        with self.conn:
            cid = stories.ensure_cycle(self.conn)
        vid = self.conn.execute("SELECT id FROM videos ORDER BY id LIMIT 1").fetchone()[
            "id"
        ]

        def plan_details(sql: str, params: tuple = ()) -> list[str]:
            return [
                row["detail"]
                for row in self.conn.execute(
                    f"EXPLAIN QUERY PLAN {sql}", params
                ).fetchall()
            ]

        # 1. current_cycle
        p_cycle = plan_details(
            "SELECT id FROM cycles WHERE completed_at IS NULL ORDER BY id DESC LIMIT 1"
        )
        self.assertTrue(any("idx_cycles_open" in d for d in p_cycle), p_cycle)
        self.assertFalse(any(d == "SCAN cycles" for d in p_cycle), p_cycle)

        # 2. next_video
        p_next = plan_details(
            """SELECT ci.cycle_id, ci.video_id, v.filename, v.sha256, ci.position
               FROM cycle_items ci JOIN videos v ON v.id=ci.video_id
               WHERE ci.cycle_id=? AND ci.status='pending' AND v.active=1
               ORDER BY ci.position LIMIT 1""",
            (cid,),
        )
        self.assertTrue(
            any("idx_cycle_items_cycle_status_pos" in d for d in p_next), p_next
        )
        self.assertFalse(
            any("USE TEMP B-TREE FOR ORDER BY" in d for d in p_next), p_next
        )

        # 3. cycle_items listing
        p_items = plan_details(
            """SELECT ci.cycle_id, ci.video_id, ci.position, ci.status, ci.posted_at,
                      v.filename, v.sha256, v.active
               FROM cycle_items ci
               JOIN videos v ON v.id = ci.video_id
               WHERE ci.cycle_id=?
               ORDER BY ci.position""",
            (cid,),
        )
        self.assertTrue(any("idx_cycle_items_cycle_pos" in d for d in p_items), p_items)
        self.assertFalse(
            any("USE TEMP B-TREE FOR ORDER BY" in d for d in p_items), p_items
        )

        # 4. finish_cycle_if_done
        p_finish = plan_details(
            "SELECT count(*) AS n FROM cycle_items WHERE cycle_id=? AND status IN ('pending', 'claimed')",
            (cid,),
        )
        self.assertTrue(
            any("idx_cycle_items_cycle_status_pos" in d for d in p_finish), p_finish
        )

        # 5. stuck_row
        p_stuck = plan_details(
            """SELECT a.*, v.filename
               FROM attempts a JOIN videos v ON v.id = a.video_id
               WHERE a.status IN ('claimed', 'unknown')
               ORDER BY a.id DESC LIMIT 1"""
        )
        self.assertTrue(any("idx_attempts_status_id" in d for d in p_stuck), p_stuck)
        self.assertFalse(any(d.startswith("SCAN a") for d in p_stuck), p_stuck)

        # 6. core.queries.find_posted_for_day (both include_video False and True)
        id_sql = core_queries._POSTED_FOR_DAY_ID_SQL
        for sql in (
            f"SELECT * FROM attempts WHERE id = ({id_sql})",
            f"SELECT a.*, v.filename FROM attempts a JOIN videos v ON v.id = a.video_id WHERE a.id = ({id_sql})",
        ):
            p_posted = plan_details(sql, ("2026-12-01", "2026-12-01", "2026-12-01"))
            self.assertTrue(
                any("uq_one_posted_per_observed_day" in d for d in p_posted), p_posted
            )
            self.assertTrue(
                any("idx_attempts_posted_local_day" in d for d in p_posted), p_posted
            )
            self.assertTrue(
                any("idx_attempts_posted_plausible_day" in d for d in p_posted),
                p_posted,
            )
            self.assertFalse(
                any(d.startswith(("SCAN attempts", "SCAN a")) for d in p_posted),
                p_posted,
            )

        # 7. today_scheduled_row
        p_sched = plan_details(
            """SELECT a.*
               FROM attempts a
               WHERE LOWER(COALESCE(a.origin, '')) = 'scheduled'
                 AND COALESCE(a.observed_local_day, a.local_day) = ?
               ORDER BY a.id DESC LIMIT 1""",
            ("2026-12-01",),
        )
        self.assertTrue(any("idx_attempts_eff_day_id" in d for d in p_sched), p_sched)
        self.assertFalse(any(d.startswith("SCAN a") for d in p_sched), p_sched)

        # 8. Filtered get_history_page queries (status and effective date)
        for sql, params, expected_idx in (
            (
                "SELECT COUNT(*) AS n FROM attempts a WHERE a.status = ?",
                ("failed",),
                "idx_attempts_status_id",
            ),
            (
                "SELECT a.*, v.filename, v.sha256 FROM attempts a JOIN videos v ON v.id = a.video_id WHERE a.status = ? ORDER BY a.id DESC LIMIT ? OFFSET ?",
                ("failed", 20, 0),
                "idx_attempts_status_id",
            ),
            (
                "SELECT COUNT(*) AS n FROM attempts a WHERE COALESCE(a.observed_local_day, a.local_day) = ?",
                ("2026-12-01",),
                "idx_attempts_eff_day_id",
            ),
            (
                "SELECT a.*, v.filename, v.sha256 FROM attempts a JOIN videos v ON v.id = a.video_id WHERE COALESCE(a.observed_local_day, a.local_day) = ? ORDER BY a.id DESC LIMIT ? OFFSET ?",
                ("2026-12-01", 20, 0),
                "idx_attempts_eff_day_id",
            ),
        ):
            p_hist = plan_details(sql, params)
            self.assertTrue(any(expected_idx in d for d in p_hist), p_hist)
            self.assertFalse(any(d.startswith("SCAN a") for d in p_hist), p_hist)

        # Verify UNION ALL rollover semantics across all three branches & highest-id precedence
        with self.conn:
            c1 = self.conn.execute(
                """INSERT INTO attempts(local_day, observed_local_day, plausible_end_day, cycle_id, video_id, status, started_at)
                   VALUES('2026-12-10', NULL, '2026-12-11', ?, ?, 'posted', '2026-12-11T02:59:00+00:00')""",
                (cid, vid),
            ).lastrowid
            c2 = self.conn.execute(
                """INSERT INTO attempts(local_day, observed_local_day, plausible_end_day, cycle_id, video_id, status, started_at)
                   VALUES('2026-12-11', '2026-12-11', NULL, ?, ?, 'posted', '2026-12-11T12:00:00+00:00')""",
                (cid, vid),
            ).lastrowid
            # Row with observed_local_day set must NOT match its local_day or plausible_end_day
            self.conn.execute(
                """INSERT INTO attempts(local_day, observed_local_day, plausible_end_day, cycle_id, video_id, status, started_at)
                   VALUES('2026-12-15', '2026-12-16', '2026-12-17', ?, ?, 'posted', '2026-12-16T03:00:00+00:00')""",
                (cid, vid),
            )
        # On 2026-12-10: only c1 (branch 2: local_day)
        r_10 = find_posted_for_day(self.conn, "2026-12-10")
        self.assertIsNotNone(r_10)
        self.assertEqual(r_10["id"], c1)
        # On 2026-12-11: both c1 (branch 3: plausible_end_day) and c2 (branch 1: observed_local_day) match -> highest id (c2) wins
        r_11 = find_posted_for_day(self.conn, "2026-12-11", include_video=True)
        self.assertIsNotNone(r_11)
        self.assertEqual(r_11["id"], c2)
        self.assertIn("filename", r_11.keys())
        # On 2026-12-15 and 2026-12-17: observed_local_day='2026-12-16' overrides local_day and plausible_end_day
        self.assertIsNone(find_posted_for_day(self.conn, "2026-12-15"))
        self.assertIsNotNone(find_posted_for_day(self.conn, "2026-12-16"))
        self.assertIsNone(find_posted_for_day(self.conn, "2026-12-17"))


if __name__ == "__main__":
    unittest.main()
