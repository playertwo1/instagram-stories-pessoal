import json
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stories
from stories_app.engine import (
    Clock,
    IncidentTracker,
    get_dashboard_snapshot,
    publish_confirmed,
    resolve_attempt,
    sync_queue,
)

TZ = ZoneInfo("America/Sao_Paulo")
FIXTURES_PATH = Path(__file__).resolve().parent / "fixtures" / "cenarios.json"


def _make_fake_mp4(path: Path, content: bytes = b"mp4-bytes") -> Path:
    path.write_bytes(content)
    return path


class V1ContractTests(unittest.TestCase):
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
        self.addCleanup(lambda: self.conn.close())
        self.scenarios = {
            s["id"]: s
            for s in json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))["scenarios"]
        }

    def _mock_probe_ok(self):
        return {
            "format": {"duration": "12.0", "size": "2097152"},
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

    def test_readonly_dashboard_never_creates_cycle_or_syncs(self) -> None:
        _make_fake_mp4(self.vdir / "a.mp4", b"video-a")
        stories.sync_files(self.conn, self.vdir)
        for _ in range(3):
            snap = get_dashboard_snapshot(
                self.conn,
                video_dir=self.vdir,
                probe_media=False,
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": False,
                    "enabled": False,
                    "task_name": "InstagramStoriesPessoal",
                },
                session_path=self.session_path,
            )
            self.assertIsNone(snap["cycle"])
            self.assertIsNone(snap["next_candidate"])
            self.assertEqual(
                snap["queue"]["empty_message"],
                "Ordem da próxima rodada ainda não definida",
            )
            self.assertEqual(len(snap["queue"]["pending_next_cycle"]), 1)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM cycles").fetchone()[0], 0
        )

    def test_previa_trocada_blocks_wrong_video_and_bytes_swap(self) -> None:
        scen = self.scenarios["PREVIA_TROCADA"]
        _make_fake_mp4(self.vdir / f"{scen['headAfterSync']}.mp4", b"bytes-a")
        _make_fake_mp4(self.vdir / f"{scen['previewCandidate']}.mp4", b"bytes-b")
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            cid = stories.ensure_cycle(self.conn)
        # Força B na posição 1 e A na posição 2
        vid_a = self.conn.execute(
            "SELECT id FROM videos WHERE filename LIKE '%video-a%'"
        ).fetchone()["id"]
        vid_b = self.conn.execute(
            "SELECT id FROM videos WHERE filename LIKE '%video-b%'"
        ).fetchone()["id"]
        with self.conn:
            self.conn.execute(
                "UPDATE cycle_items SET position=99 WHERE cycle_id=?", (cid,)
            )
            self.conn.execute(
                "UPDATE cycle_items SET position=1 WHERE cycle_id=? AND video_id=?",
                (cid, vid_b),
            )
            self.conn.execute(
                "UPDATE cycle_items SET position=2 WHERE cycle_id=? AND video_id=?",
                (cid, vid_a),
            )

        with patch.object(stories, "media_probe", return_value=self._mock_probe_ok()):
            snap = get_dashboard_snapshot(
                self.conn,
                video_dir=self.vdir,
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": False,
                    "enabled": False,
                    "task_name": "T",
                },
                session_path=self.session_path,
            )
        identity_b = snap["next_candidate"]["identity"]
        self.assertEqual(
            snap["next_candidate"]["filename"], f"{scen['previewCandidate']}.mp4"
        )

        # Simula rclone removendo B do cache -> cabeça muda para A
        (self.vdir / f"{scen['previewCandidate']}.mp4").unlink()
        stories.sync_files(self.conn, self.vdir)

        upload_calls = []
        res = publish_confirmed(
            self.conn,
            identity_b,
            uploader=lambda s, t, m: (
                upload_calls.append(s) or type("S", (), {"pk": "1"})()
            ),
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "candidate_changed")
        self.assertEqual(len(upload_calls), scen["expectedUploadCalls"])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0
        )

        # Mesmo nome com bytes diferentes também invalida confirmação
        with patch.object(stories, "media_probe", return_value=self._mock_probe_ok()):
            snap2 = get_dashboard_snapshot(
                self.conn,
                video_dir=self.vdir,
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": False,
                    "enabled": False,
                    "task_name": "T",
                },
                session_path=self.session_path,
            )
        identity_a = snap2["next_candidate"]["identity"]
        _make_fake_mp4(self.vdir / f"{scen['headAfterSync']}.mp4", b"bytes-a-MODIFIED")
        res2 = publish_confirmed(
            self.conn,
            identity_a,
            uploader=lambda s, t, m: (
                upload_calls.append(s) or type("S", (), {"pk": "1"})()
            ),
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
        )
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["code"], "source_modified")
        self.assertEqual(len(upload_calls), 0)

    def test_meia_noite_regression_fixed(self) -> None:
        scen = self.scenarios["MEIA_NOITE"]
        _make_fake_mp4(self.vdir / "m1.mp4", b"midnight-1")
        _make_fake_mp4(self.vdir / "m2.mp4", b"midnight-2")
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            stories.ensure_cycle(self.conn)

        t_start = datetime.fromisoformat(scen["attemptLocal"])
        t_obs = datetime.fromisoformat(scen["observedPublicationLocal"])
        t_job = datetime.fromisoformat(scen["nextJobLocal"])

        # Simula relógio avançando entre o início (23:59) e a observação da publicação (00:01)
        current_time = [t_start]
        fake_uploads = []

        class FakeClient:
            def video_upload_to_story(self, staged, thumbnail=None, resize_mode=None):
                fake_uploads.append(staged.name)
                current_time[0] = t_obs
                return type("Story", (), {"pk": "pk-midnight"})()

        with (
            patch.object(stories, "VIDEO_DIR", self.vdir),
            patch.object(stories, "WORK_DIR", self.wdir),
            patch.object(stories, "DRIVE_ENABLED", False),
            patch.object(stories, "POST_TIME", "09:00"),
            patch.object(stories, "local_now", side_effect=lambda: current_time[0]),
            patch.object(stories, "media_probe", return_value=self._mock_probe_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            stories.publish(self.conn, scheduled=True, cl_factory=lambda: FakeClient())
            self.assertEqual(len(fake_uploads), 1)
            row = self.conn.execute(
                "SELECT local_day, observed_local_day, status FROM attempts ORDER BY id DESC LIMIT 1"
            ).fetchone()
            self.assertEqual(row["status"], "posted")
            self.assertEqual(row["observed_local_day"], scen["expectedPublicationDate"])

            # Disparo agendado às 09:00 do dia seguinte NÃO pode publicar segunda vez no mesmo dia
            current_time[0] = t_job
            stories.publish(self.conn, scheduled=True, cl_factory=lambda: FakeClient())
            self.assertEqual(len(fake_uploads), 1 + scen["expectedJobUploadCalls"])

    def test_incerto_blocks_until_explicit_resolution_and_survives_reopen(self) -> None:
        scen = self.scenarios["INCERTO"]
        _make_fake_mp4(self.vdir / "inc.mp4", b"uncertain-1")
        _make_fake_mp4(self.vdir / "inc2.mp4", b"uncertain-2")
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            stories.ensure_cycle(self.conn)

        with patch.object(stories, "media_probe", return_value=self._mock_probe_ok()):
            snap = get_dashboard_snapshot(
                self.conn,
                video_dir=self.vdir,
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": False,
                    "enabled": False,
                    "task_name": "T",
                },
                session_path=self.session_path,
            )
        identity = snap["next_candidate"]["identity"]

        def timeout_uploader(staged, thumb, mode):
            raise TimeoutError(scen["adapterResponse"])

        with (
            patch.object(stories, "media_probe", return_value=self._mock_probe_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            res = publish_confirmed(
                self.conn,
                identity,
                uploader=timeout_uploader,
                video_dir=self.vdir,
                work_dir=self.wdir,
                thumb_dir=self.tdir,
                lock_path=self.lock_path,
            )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], scen["expectedState"])

        # Reabre o SQLite em outro dia — bloqueio deve persistir sem retry automático
        self.conn.close()
        self.conn = stories.database(self.db_path)
        next_day_clock = Clock(lambda: datetime(2026, 12, 3, 9, 0, tzinfo=TZ))
        extra_calls = []
        res2 = publish_confirmed(
            self.conn,
            identity,
            uploader=lambda s, t, m: (
                extra_calls.append(s) or type("S", (), {"pk": "2"})()
            ),
            clock=next_day_clock,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
        )
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["code"], "uncertain_attempt")
        self.assertEqual(len(extra_calls), scen["expectedSubsequentUploadCalls"])

        # Resolução explícita como não publicado devolve vídeo à fila
        resolved = resolve_attempt(
            self.conn,
            res["attempt_id"],
            "not-posted",
            work_dir=self.wdir,
            clock=next_day_clock,
        )
        self.assertTrue(resolved["ok"])
        self.assertEqual(resolved["status"], "failed")

    def test_concurrent_manual_and_scheduled_at_most_one_upload(self) -> None:
        _make_fake_mp4(self.vdir / "c1.mp4", b"conc-1")
        _make_fake_mp4(self.vdir / "c2.mp4", b"conc-2")
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            stories.ensure_cycle(self.conn)
        with patch.object(stories, "media_probe", return_value=self._mock_probe_ok()):
            snap = get_dashboard_snapshot(
                self.conn,
                video_dir=self.vdir,
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": False,
                    "enabled": False,
                    "task_name": "T",
                },
                session_path=self.session_path,
            )
        identity = snap["next_candidate"]["identity"]

        uploads = []
        lock = threading.Lock()
        barrier = threading.Barrier(2)
        fixed_now = datetime(2026, 12, 2, 10, 0, tzinfo=TZ)

        def upload_slow(staged, thumb, mode):
            with lock:
                uploads.append(staged.name)
            return type("S", (), {"pk": f"pk-{len(uploads)}"})()

        class FakeCl:
            def video_upload_to_story(self, staged, thumbnail=None, resize_mode=None):
                return upload_slow(staged, thumbnail, resize_mode)

        errors = []

        def run_manual():
            conn_m = stories.database(self.db_path)
            try:
                barrier.wait(timeout=5)
                publish_confirmed(
                    conn_m,
                    identity,
                    uploader=upload_slow,
                    clock=Clock(lambda: fixed_now),
                    video_dir=self.vdir,
                    work_dir=self.wdir,
                    thumb_dir=self.tdir,
                    lock_path=self.lock_path,
                )
            except Exception as exc:  # noqa: BLE001  # test thread captures any error for assertion
                errors.append(exc)
            finally:
                conn_m.close()

        def run_scheduled():
            conn_s = stories.database(self.db_path)
            try:
                barrier.wait(timeout=5)
                from filelock import FileLock

                with FileLock(str(self.lock_path), timeout=5):
                    stories.publish(conn_s, scheduled=True, cl_factory=lambda: FakeCl())
            except Exception as exc:  # noqa: BLE001  # test thread captures any error for assertion
                errors.append(exc)
            finally:
                conn_s.close()

        with (
            patch.object(stories, "VIDEO_DIR", self.vdir),
            patch.object(stories, "WORK_DIR", self.wdir),
            patch.object(stories, "DRIVE_ENABLED", False),
            patch.object(stories, "POST_TIME", "09:00"),
            patch.object(stories, "local_now", return_value=fixed_now),
            patch.object(stories, "media_probe", return_value=self._mock_probe_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            t1 = threading.Thread(target=run_manual)
            t2 = threading.Thread(target=run_scheduled)
            t1.start()
            t2.start()
            t1.join(timeout=10)
            t2.join(timeout=10)

        self.assertLessEqual(len(uploads), 1)
        self.assertEqual(len(uploads), 1)

    def test_history_pagination_sanitization_and_single_incident_notification(
        self,
    ) -> None:
        _make_fake_mp4(self.vdir / "h1.mp4", b"hist-1")
        stories.sync_files(self.conn, self.vdir)
        vid = self.conn.execute("SELECT id FROM videos").fetchone()["id"]
        with self.conn:
            cid = stories.ensure_cycle(self.conn)
            for i in range(7):
                self.conn.execute(
                    """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, error, origin)
                       VALUES(?,?,?,?,?,?,?)""",
                    (
                        f"2026-11-0{i + 1}",
                        cid,
                        vid,
                        "failed",
                        "2026-11-01T12:00:00+00:00",
                        'Traceback (most recent call last):\n  File "x"\nsessionid=secret12345 token=abc',
                        "manual" if i % 2 == 0 else "legacy",
                    ),
                )
            # Adiciona um unknown para disparar notificação
            self.conn.execute(
                """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, origin)
                   VALUES('2026-12-01', ?, ?, 'unknown', '2026-12-01T12:00:00+00:00', 'scheduled')""",
                (cid, vid),
            )

        with patch.object(stories, "media_probe", return_value=self._mock_probe_ok()):
            snap_p1 = get_dashboard_snapshot(
                self.conn,
                page=1,
                page_size=5,
                video_dir=self.vdir,
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": False,
                    "enabled": False,
                    "task_name": "T",
                },
                session_path=self.session_path,
            )
            snap_p2 = get_dashboard_snapshot(
                self.conn,
                page=2,
                page_size=5,
                video_dir=self.vdir,
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": False,
                    "enabled": False,
                    "task_name": "T",
                },
                session_path=self.session_path,
            )
        self.assertEqual(snap_p1["history"]["total"], 8)
        self.assertEqual(len(snap_p1["history"]["items"]), 5)
        self.assertEqual(len(snap_p2["history"]["items"]), 3)
        for item in snap_p1["history"]["items"]:
            self.assertNotIn("secret12345", item["error_message"])
            self.assertNotIn("Traceback", item["error_message"])

        # Notificação dispara uma única vez mesmo entre reinícios, sem expor nome do vídeo ou conta
        tracker = IncidentTracker(self.conn)
        n1 = tracker.pending_notification(snap_p1)
        self.assertIsNotNone(n1)
        self.assertNotIn("h1.mp4", n1["body"])
        n2 = IncidentTracker(self.conn).pending_notification(snap_p1)
        self.assertIsNone(n2)

    def test_sync_offline_preserves_cache_and_cli_dashboard_without_qt(self) -> None:
        _make_fake_mp4(self.vdir / "off.mp4", b"offline-1")
        stories.sync_files(self.conn, self.vdir)
        res = sync_queue(
            self.conn,
            video_dir=self.vdir,
            lock_path=self.lock_path,
            drive_sync_fn=lambda: (_ for _ in ()).throw(
                RuntimeError("Falha no rclone; connection timed out")
            ),
        )
        self.assertFalse(res["ok"])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM videos WHERE active=1").fetchone()[
                0
            ],
            1,
        )

        # Verifica CLI dashboard --json sem importar PySide6
        proc = subprocess.run(
            [sys.executable, "stories.py", "dashboard", "--json"],
            check=False,
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["version"], 1)

    def _snapshot_with_filters(self, clock: Clock, **kwargs) -> dict:
        with patch.object(stories, "media_probe", return_value=self._mock_probe_ok()):
            return get_dashboard_snapshot(
                self.conn,
                video_dir=self.vdir,
                clock=clock,
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": False,
                    "enabled": False,
                    "task_name": "T",
                },
                session_path=self.session_path,
                **kwargs,
            )

    def test_unfiltered_scheduled_posted_notifies_under_filters_and_pagination(
        self,
    ) -> None:
        _make_fake_mp4(self.vdir / "segredo_hoje.mp4", b"posted-today")
        stories.sync_files(self.conn, self.vdir)
        vid = self.conn.execute("SELECT id FROM videos").fetchone()["id"]
        today_clock = Clock(
            now_fn=lambda: datetime(
                2026, 12, 6, 10, 35, tzinfo=ZoneInfo("America/Sao_Paulo")
            )
        )
        with self.conn:
            cid = stories.ensure_cycle(self.conn)
            for i in range(5):
                self.conn.execute(
                    """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, origin)
                       VALUES(?,?,?,?,?,?)""",
                    (
                        f"2026-11-0{i + 1}",
                        cid,
                        vid,
                        "failed",
                        "2026-11-01T12:00:00+00:00",
                        "manual",
                    ),
                )
            self.conn.execute(
                """INSERT INTO attempts(
                       local_day, observed_local_day, cycle_id, video_id, status,
                       started_at, observed_at, origin
                   ) VALUES(?,?,?,?,?,?,?,?)""",
                (
                    "2026-12-06",
                    "2026-12-06",
                    cid,
                    vid,
                    "posted",
                    "2026-12-06T13:30:00+00:00",
                    "2026-12-06T13:31:00+00:00",
                    "scheduled",
                ),
            )

        expected_keys = {
            "id",
            "status",
            "origin",
            "effective_day",
            "local_day",
            "observed_hhmm",
            "started_hhmm",
            "error_code",
        }
        filter_cases = [
            {"status_filter": "failed"},
            {"date_filter": "2026-11-01"},
            {"page": 2, "page_size": 3},
        ]
        for kwargs in filter_cases:
            snap = self._snapshot_with_filters(today_clock, **kwargs)
            self.assertEqual(snap["version"], 1)
            self.assertEqual(
                set(snap["attempt_summary"]["latest"].keys()), expected_keys
            )
            self.assertEqual(
                set(snap["attempt_summary"]["today_scheduled"].keys()), expected_keys
            )
            self.assertNotIn("filename", snap["attempt_summary"]["today_scheduled"])
            self.assertNotIn("segredo_hoje", json.dumps(snap["attempt_summary"]))
            # Confirma que o item de hoje não está na página/filtro atual
            self.assertFalse(
                any(
                    it["effective_day"] == "2026-12-06"
                    for it in snap["history"]["items"]
                )
            )

            with self.conn:
                self.conn.execute("DELETE FROM ui_incidents")
            tracker = IncidentTracker(self.conn, clock=today_clock)
            notif = tracker.pending_notification(snap)
            self.assertIsNotNone(notif, f"Falhou para filtros {kwargs}")
            self.assertEqual(notif["kind"], "scheduled_posted")
            self.assertIn("10:31", notif["body"])
            self.assertNotIn("segredo_hoje", notif["body"])
            self.assertNotIn("segredo_hoje", notif["title"])
            # Deduplicação em ui_incidents mesmo recriando tracker
            self.assertIsNone(
                IncidentTracker(self.conn, clock=today_clock).pending_notification(snap)
            )

    def test_unfiltered_scheduled_failed_notifies_under_filters_and_pagination(
        self,
    ) -> None:
        _make_fake_mp4(self.vdir / "privado_falha.mp4", b"failed-today")
        stories.sync_files(self.conn, self.vdir)
        vid = self.conn.execute("SELECT id FROM videos").fetchone()["id"]
        today_clock = Clock(
            now_fn=lambda: datetime(
                2026, 12, 6, 10, 35, tzinfo=ZoneInfo("America/Sao_Paulo")
            )
        )
        with self.conn:
            cid = stories.ensure_cycle(self.conn)
            for i in range(4):
                self.conn.execute(
                    """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, origin)
                       VALUES(?,?,?,?,?,?)""",
                    (
                        f"2026-11-0{i + 1}",
                        cid,
                        vid,
                        "posted",
                        "2026-11-01T12:00:00+00:00",
                        "manual",
                    ),
                )
            self.conn.execute(
                """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, error, origin)
                   VALUES(?,?,?,?,?,?,?)""",
                (
                    "2026-12-06",
                    cid,
                    vid,
                    "failed",
                    "2026-12-06T13:30:00+00:00",
                    "Traceback (most recent call last):\nRuntimeError: connection timed out",
                    "scheduled",
                ),
            )

        for kwargs in (
            {"status_filter": "posted"},
            {"date_filter": "2026-11-01"},
            {"page": 2, "page_size": 2},
        ):
            snap = self._snapshot_with_filters(today_clock, **kwargs)
            self.assertFalse(
                any(
                    it["effective_day"] == "2026-12-06"
                    for it in snap["history"]["items"]
                )
            )
            with self.conn:
                self.conn.execute("DELETE FROM ui_incidents")
            notif = IncidentTracker(self.conn, clock=today_clock).pending_notification(
                snap
            )
            self.assertIsNotNone(notif, f"Falhou para filtros {kwargs}")
            self.assertEqual(notif["kind"], "scheduled_failed")
            self.assertIn("10:30", notif["body"])
            self.assertNotIn("privado_falha", notif["body"])
            self.assertNotIn("Traceback", notif["body"])
            self.assertIsNone(
                IncidentTracker(self.conn, clock=today_clock).pending_notification(snap)
            )

    def test_unfiltered_session_errors_notify_when_filtered_out(self) -> None:
        _make_fake_mp4(self.vdir / "sessao_video.mp4", b"sess-err")
        stories.sync_files(self.conn, self.vdir)
        vid = self.conn.execute("SELECT id FROM videos").fetchone()["id"]
        today_clock = Clock(
            now_fn=lambda: datetime(
                2026, 12, 6, 11, 0, tzinfo=ZoneInfo("America/Sao_Paulo")
            )
        )
        with self.conn:
            cid = stories.ensure_cycle(self.conn)
            self.conn.execute(
                """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, origin)
                   VALUES('2026-11-01', ?, ?, 'posted', '2026-11-01T12:00:00+00:00', 'manual')""",
                (cid, vid),
            )

        error_cases = [
            ("login_required: session expired", "session_expired"),
            ("TwoFactorRequired: código 2FA exigido", "two_factor_required"),
            ("ChallengeRequired: checkpoint", "challenge_required"),
        ]
        for raw_err, expected_code in error_cases:
            with self.conn:
                self.conn.execute(
                    """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, error, origin)
                       VALUES('2026-12-06', ?, ?, 'failed', '2026-12-06T14:00:00+00:00', ?, 'manual')""",
                    (cid, vid, raw_err),
                )
            for kwargs in (
                {"status_filter": "posted"},
                {"date_filter": "2026-11-01"},
                {"page": 2, "page_size": 1},
            ):
                snap = self._snapshot_with_filters(today_clock, **kwargs)
                self.assertEqual(
                    snap["attempt_summary"]["latest"]["error_code"], expected_code
                )
                with self.conn:
                    self.conn.execute("DELETE FROM ui_incidents")
                notif = IncidentTracker(
                    self.conn, clock=today_clock
                ).pending_notification(snap)
                self.assertIsNotNone(notif, f"Falhou para {expected_code} com {kwargs}")
                self.assertEqual(notif["kind"], "session_expired")
                self.assertTrue(notif["incident_key"].endswith(f":{expected_code}"))
                self.assertNotIn("sessao_video", notif["body"])
                self.assertIsNone(
                    IncidentTracker(self.conn, clock=today_clock).pending_notification(
                        snap
                    )
                )

    def test_manual_or_prior_day_scheduled_do_not_notify_and_scheduled_then_manual_still_notifies(
        self,
    ) -> None:
        _make_fake_mp4(self.vdir / "ordem.mp4", b"order-test")
        stories.sync_files(self.conn, self.vdir)
        vid = self.conn.execute("SELECT id FROM videos").fetchone()["id"]
        today_clock = Clock(
            now_fn=lambda: datetime(
                2026, 12, 6, 12, 0, tzinfo=ZoneInfo("America/Sao_Paulo")
            )
        )
        with self.conn:
            cid = stories.ensure_cycle(self.conn)
            # Agendada de dia anterior
            self.conn.execute(
                """INSERT INTO attempts(local_day, observed_local_day, cycle_id, video_id, status, started_at, observed_at, origin)
                   VALUES('2026-12-05', '2026-12-05', ?, ?, 'posted', '2026-12-05T12:00:00+00:00', '2026-12-05T12:01:00+00:00', 'scheduled')""",
                (cid, vid),
            )
            # Manual de hoje
            self.conn.execute(
                """INSERT INTO attempts(local_day, observed_local_day, cycle_id, video_id, status, started_at, observed_at, origin)
                   VALUES('2026-12-06', '2026-12-06', ?, ?, 'failed', '2026-12-06T12:00:00+00:00', NULL, 'manual')""",
                (cid, vid),
            )

        snap_no_sched = self._snapshot_with_filters(today_clock)
        self.assertIsNone(snap_no_sched["attempt_summary"]["today_scheduled"])
        self.assertIsNone(
            IncidentTracker(self.conn, clock=today_clock).pending_notification(
                snap_no_sched
            )
        )

        # Agora registra agendada hoje seguida por manual hoje
        with self.conn:
            self.conn.execute(
                """INSERT INTO attempts(local_day, observed_local_day, cycle_id, video_id, status, started_at, observed_at, origin)
                   VALUES('2026-12-06', '2026-12-06', ?, ?, 'posted', '2026-12-06T13:00:00+00:00', '2026-12-06T13:02:00+00:00', 'scheduled')""",
                (cid, vid),
            )
            self.conn.execute(
                """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, origin)
                   VALUES('2026-12-06', ?, ?, 'failed', '2026-12-06T14:00:00+00:00', 'manual')""",
                (cid, vid),
            )

        snap_after_manual = self._snapshot_with_filters(
            today_clock, status_filter="failed"
        )
        self.assertEqual(
            snap_after_manual["attempt_summary"]["latest"]["origin"], "manual"
        )
        self.assertEqual(
            snap_after_manual["attempt_summary"]["today_scheduled"]["origin"],
            "scheduled",
        )
        self.assertEqual(
            snap_after_manual["attempt_summary"]["today_scheduled"]["status"], "posted"
        )
        notif = IncidentTracker(self.conn, clock=today_clock).pending_notification(
            snap_after_manual
        )
        self.assertIsNotNone(notif)
        self.assertEqual(notif["kind"], "scheduled_posted")
        self.assertIn("10:02", notif["body"])
        self.assertIsNone(
            IncidentTracker(self.conn, clock=today_clock).pending_notification(
                snap_after_manual
            )
        )

    def test_cli_dashboard_json_includes_attempt_summary(self) -> None:
        proc = subprocess.run(
            [sys.executable, "stories.py", "dashboard", "--json"],
            cwd=str(Path(__file__).resolve().parents[1]),
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["version"], 1)
        self.assertIn("attempt_summary", payload)
        self.assertIn("latest", payload["attempt_summary"])
        self.assertIn("today_scheduled", payload["attempt_summary"])


if __name__ == "__main__":
    unittest.main()
