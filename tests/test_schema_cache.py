"""Testes de regressão para o cache de esquema SQLite baseado em PRAGMA user_version e stat."""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stories
from stories_app.core.queries import SCHEMA_VERSION, clear_schema_cache
from stories_app.engine import Clock
from stories_app.ui.backend import AppBackend


@contextmanager
def trace_sqlite_statements():
    """Captura todas as instruções SQL executadas em conexões abertas via stories_app.core.queries."""
    statements: list[str] = []
    orig_connect = sqlite3.connect

    def traced_connect(*args, **kwargs):
        conn = orig_connect(*args, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    with mock.patch(
        "stories_app.core.queries.sqlite3.connect", side_effect=traced_connect
    ):
        yield statements


def _ddl_or_migration_statements(statements: list[str]) -> list[str]:
    result: list[str] = []
    for sql in statements:
        upper = sql.strip().upper()
        if upper.startswith(
            (
                "CREATE TABLE",
                "CREATE INDEX",
                "CREATE UNIQUE INDEX",
                "ALTER TABLE",
                "PRAGMA TABLE_INFO",
            )
        ):
            result.append(sql)
    return result


class SchemaCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_schema_cache()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(clear_schema_cache)
        self.base = Path(self.tmp.name)
        self.db_path = self.base / "state.sqlite3"

    def test_cache_hit_skips_ddl_table_info_user_version_and_commit(self) -> None:
        init_conn = stories.database(self.db_path)
        self.assertEqual(
            init_conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION
        )
        init_conn.close()

        with trace_sqlite_statements() as statements:
            conn = stories.database(self.db_path)
            try:
                self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertEqual(
                    conn.execute("PRAGMA busy_timeout").fetchone()[0], 30000
                )
            finally:
                conn.close()

        # Apenas os dois PRAGMAs por conexão + os dois PRAGMAs de verificação explícita do teste.
        open_statements = statements[:-2]
        self.assertEqual(
            [s.strip().upper() for s in open_statements],
            ["PRAGMA FOREIGN_KEYS = ON", "PRAGMA BUSY_TIMEOUT = 30000"],
        )
        self.assertEqual(_ddl_or_migration_statements(open_statements), [])
        self.assertFalse(
            any(s.strip().upper().startswith("COMMIT") for s in open_statements)
        )
        self.assertFalse(any("USER_VERSION" in s.upper() for s in open_statements))

    def test_post_write_reopen_checks_only_user_version_without_ddl(self) -> None:
        conn = stories.database(self.db_path)
        try:
            conn.execute(
                "INSERT INTO videos(sha256, filename, active, first_seen_at) VALUES('sha-1', 'v1.mp4', 1, '2026-01-01T00:00:00+00:00')"
            )
            conn.commit()
        finally:
            conn.close()

        # Garante alteração determinística de st_mtime_ns mesmo dentro do mesmo tick do SO.
        st = os.stat(self.db_path)
        os.utime(self.db_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

        with trace_sqlite_statements() as statements:
            reopened = stories.database(self.db_path)
            reopened.close()

        self.assertEqual(
            [s.strip().upper() for s in statements],
            [
                "PRAGMA FOREIGN_KEYS = ON",
                "PRAGMA BUSY_TIMEOUT = 30000",
                "PRAGMA USER_VERSION",
            ],
        )
        self.assertEqual(_ddl_or_migration_statements(statements), [])
        self.assertFalse(
            any(s.strip().upper().startswith("COMMIT") for s in statements)
        )

        # Próxima abertura sem alterações volta a acertar o cache (sem PRAGMA user_version).
        with trace_sqlite_statements() as cached_statements:
            reopened_again = stories.database(self.db_path)
            reopened_again.close()

        self.assertEqual(
            [s.strip().upper() for s in cached_statements],
            ["PRAGMA FOREIGN_KEYS = ON", "PRAGMA BUSY_TIMEOUT = 30000"],
        )

    def test_cold_cache_checks_user_version_once_and_skips_ddl(self) -> None:
        init_conn = stories.database(self.db_path)
        init_conn.close()
        clear_schema_cache()

        with trace_sqlite_statements() as statements:
            conn = stories.database(self.db_path)
            conn.close()

        self.assertEqual(
            [s.strip().upper() for s in statements],
            [
                "PRAGMA FOREIGN_KEYS = ON",
                "PRAGMA BUSY_TIMEOUT = 30000",
                "PRAGMA USER_VERSION",
            ],
        )

    def test_replacing_initialized_db_with_legacy_db_triggers_migration(self) -> None:
        # 1. Inicializa e popula cache para self.db_path.
        init_conn = stories.database(self.db_path)
        init_conn.close()

        # 2. Cria um banco legado sem videos.file_size nem attempts.origin.
        legacy_tmp = self.base / "legacy_source.sqlite3"
        raw = sqlite3.connect(str(legacy_tmp))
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
            "INSERT INTO videos(sha256, filename, active, first_seen_at) VALUES('sha-legacy', 'old.mp4', 1, '2026-01-01T00:00:00+00:00')"
        )
        raw.commit()
        raw.close()

        # 3. Substitui o arquivo no mesmo caminho sem limpar o cache manualmente.
        os.replace(legacy_tmp, self.db_path)

        migrated = stories.database(self.db_path)
        try:
            self.assertEqual(
                migrated.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION
            )
            video_cols = {
                row["name"]
                for row in migrated.execute("PRAGMA table_info(videos)").fetchall()
            }
            attempt_cols = {
                row["name"]
                for row in migrated.execute("PRAGMA table_info(attempts)").fetchall()
            }
            self.assertIn("file_size", video_cols)
            self.assertIn("mtime_ns", video_cols)
            self.assertIn("origin", attempt_cols)
            self.assertIn("observed_local_day", attempt_cols)
            preserved = migrated.execute(
                "SELECT filename FROM videos WHERE sha256 = ?", ("sha-legacy",)
            ).fetchone()
            self.assertIsNotNone(preserved)
            self.assertEqual(preserved["filename"], "old.mp4")
        finally:
            migrated.close()

    def test_memory_database_falls_back_to_user_version_cleanly(self) -> None:
        conn = stories.database(Path(":memory:"))
        try:
            self.assertEqual(
                conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION
            )
            tables = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            self.assertTrue(
                {"videos", "cycles", "cycle_items", "attempts"}.issubset(tables)
            )
        finally:
            conn.close()

    def test_concurrent_database_opens_are_thread_safe(self) -> None:
        init_conn = stories.database(self.db_path)
        init_conn.close()

        barrier = threading.Barrier(8)

        def worker() -> int:
            barrier.wait()
            count = 0
            for _ in range(25):
                conn = stories.database(self.db_path)
                try:
                    count += int(conn.execute("SELECT 1").fetchone()[0])
                finally:
                    conn.close()
            return count

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(worker) for _ in range(8)]
            results = [future.result() for future in futures]

        self.assertEqual(results, [25] * 8)

    def test_app_backend_repeated_tray_and_history_calls_execute_zero_ddl(self) -> None:
        video_dir = self.base / "videos"
        work_dir = self.base / "work"
        thumb_dir = self.base / "thumbs"
        video_dir.mkdir()
        work_dir.mkdir()
        thumb_dir.mkdir()

        # Inicializa o banco com uma tentativa para exercitar consultas de histórico e bandeja.
        conn = stories.database(self.db_path)
        try:
            conn.execute(
                "INSERT INTO videos(sha256, filename, active, first_seen_at) VALUES('sha-a', 'a.mp4', 1, '2026-01-01T00:00:00+00:00')"
            )
            conn.execute(
                "INSERT INTO cycles(started_at) VALUES('2026-01-01T00:00:00+00:00')"
            )
            conn.execute(
                "INSERT INTO cycle_items(cycle_id, video_id, position, status) VALUES(1, 1, 1, 'posted')"
            )
            conn.execute(
                "INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, finished_at, origin, observed_local_day) "
                "VALUES('2026-01-02', 1, 1, 'posted', '2026-01-02T12:00:00+00:00', '2026-01-02T12:01:00+00:00', 'manual', '2026-01-02')"
            )
            conn.commit()
        finally:
            conn.close()

        fixed_clock = Clock(
            now_fn=lambda: datetime(
                2026, 1, 2, 13, 0, 0, tzinfo=ZoneInfo("America/Sao_Paulo")
            )
        )
        backend = AppBackend(
            db_path=self.db_path,
            video_dir=video_dir,
            work_dir=work_dir,
            thumb_dir=thumb_dir,
            lock_path=self.base / "process.lock",
            session_path=self.base / "session.json",
            clock=fixed_clock,
            is_demo=True,
        )

        # Aquece o cache após a escrita inicial.
        backend.load_tray_status()
        backend.load_history_page(page=1, page_size=10)

        with trace_sqlite_statements() as tray_statements:
            for _ in range(3):
                status, _, _ = backend.load_tray_status()
                self.assertIn("today_status", status)

        self.assertEqual(_ddl_or_migration_statements(tray_statements), [])
        self.assertFalse(any("USER_VERSION" in s.upper() for s in tray_statements))

        with trace_sqlite_statements() as history_statements:
            for _ in range(3):
                page_data = backend.load_history_page(page=1, page_size=10)
                self.assertEqual(page_data["total"], 1)

        self.assertEqual(_ddl_or_migration_statements(history_statements), [])
        self.assertFalse(any("USER_VERSION" in s.upper() for s in history_statements))
        self.assertFalse(
            any(s.strip().upper().startswith("COMMIT") for s in history_statements)
        )

    def test_user_version_1_database_migrates_to_v2_and_creates_videos_active_index(
        self,
    ) -> None:
        # Cria banco já inicializado e simula estado da versão 1 (sem idx_videos_active_id).
        init_conn = stories.database(self.db_path)
        try:
            init_conn.execute("DROP INDEX IF EXISTS idx_videos_active_id")
            init_conn.execute("PRAGMA user_version = 1")
            init_conn.commit()
        finally:
            init_conn.close()
        clear_schema_cache()

        migrated = stories.database(self.db_path)
        try:
            self.assertEqual(SCHEMA_VERSION, 2)
            self.assertEqual(
                migrated.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION
            )
            indexes = {
                row["name"]
                for row in migrated.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'videos'"
                ).fetchall()
            }
            self.assertIn("idx_videos_active_id", indexes)
        finally:
            migrated.close()

    def test_explain_query_plan_uses_covering_index_idx_videos_active_id(self) -> None:
        conn = stories.database(self.db_path)
        try:
            queries = {
                "sync_skip_subquery": (
                    "UPDATE cycle_items SET status='skipped' "
                    "WHERE cycle_id=1 AND status='pending' AND video_id IN "
                    "(SELECT id FROM videos WHERE active=0)"
                ),
                "ensure_cycle_active_videos": (
                    "SELECT id FROM videos WHERE active=1 ORDER BY id"
                ),
                "dashboard_fingerprint_active_videos": (
                    "SELECT "
                    "(SELECT COUNT(*) FROM videos WHERE active = 1) AS active_video_count, "
                    "(SELECT MAX(id) FROM videos WHERE active = 1) AS max_active_video_id, "
                    "(SELECT SUM(id) FROM videos WHERE active = 1) AS sum_active_video_id"
                ),
            }
            for label, sql in queries.items():
                details = [
                    str(row["detail"])
                    for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
                ]
                self.assertTrue(
                    any("COVERING INDEX idx_videos_active_id" in d for d in details),
                    f"{label} did not use COVERING INDEX idx_videos_active_id: {details}",
                )
                self.assertFalse(
                    any("SCAN videos" in d for d in details),
                    f"{label} performed a full table scan on videos: {details}",
                )
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
