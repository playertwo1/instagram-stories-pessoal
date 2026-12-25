import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stories


class SyncFilesStatCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / "cache"
        self.folder.mkdir()
        self.db_path = Path(self.tmp.name) / "state.sqlite3"
        self.conn = stories.database(self.db_path)
        self.addCleanup(self.conn.close)

    def test_legacy_database_migration_preserves_rows_and_backfills_stat_metadata(self):
        legacy_db = Path(self.tmp.name) / "legacy.sqlite3"
        raw = sqlite3.connect(str(legacy_db))
        raw.executescript("""
            CREATE TABLE videos (
                id INTEGER PRIMARY KEY,
                sha256 TEXT NOT NULL UNIQUE,
                filename TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                first_seen_at TEXT NOT NULL
            );
        """)
        video_path = self.folder / "clip.mp4"
        video_path.write_bytes(b"legacy-video-bytes")
        expected_sha = stories.sha256_file(video_path)
        raw.execute(
            "INSERT INTO videos(sha256, filename, active, first_seen_at) VALUES(?,?,1,'2026-01-01T00:00:00+00:00')",
            (expected_sha, "clip.mp4"),
        )
        raw.commit()
        raw.close()

        conn = stories.database(legacy_db)
        self.addCleanup(conn.close)

        cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(videos)").fetchall()
        }
        self.assertIn("file_size", cols)
        self.assertIn("mtime_ns", cols)

        row_before = conn.execute(
            "SELECT sha256, filename, file_size, mtime_ns, first_seen_at FROM videos"
        ).fetchone()
        self.assertEqual(row_before["sha256"], expected_sha)
        self.assertEqual(row_before["filename"], "clip.mp4")
        self.assertEqual(row_before["first_seen_at"], "2026-01-01T00:00:00+00:00")
        self.assertIsNone(row_before["file_size"])
        self.assertIsNone(row_before["mtime_ns"])

        # First sync backfills NULL stat metadata by hashing once.
        with mock.patch("stories.sha256_file", wraps=stories.sha256_file) as spy:
            self.assertEqual(stories.sync_files(conn, self.folder), 1)
            self.assertEqual(spy.call_count, 1)

        st = os.stat(video_path)
        row_after = conn.execute(
            "SELECT sha256, filename, file_size, mtime_ns, first_seen_at FROM videos"
        ).fetchone()
        self.assertEqual(row_after["sha256"], expected_sha)
        self.assertEqual(row_after["file_size"], st.st_size)
        self.assertEqual(row_after["mtime_ns"], st.st_mtime_ns)
        self.assertEqual(row_after["first_seen_at"], "2026-01-01T00:00:00+00:00")

        # Second sync on unchanged file makes zero sha256_file calls.
        with mock.patch("stories.sha256_file", wraps=stories.sha256_file) as spy:
            self.assertEqual(stories.sync_files(conn, self.folder), 1)
            self.assertEqual(spy.call_count, 0)

    def test_unchanged_folder_skips_hashing_on_repeat_sync(self):
        (self.folder / "a.mp4").write_bytes(b"video-a")
        (self.folder / "b.mp4").write_bytes(b"video-b")

        with mock.patch("stories.sha256_file", wraps=stories.sha256_file) as spy:
            self.assertEqual(stories.sync_files(self.conn, self.folder), 2)
            self.assertEqual(spy.call_count, 2)

        with mock.patch("stories.sha256_file", wraps=stories.sha256_file) as spy:
            self.assertEqual(stories.sync_files(self.conn, self.folder), 2)
            self.assertEqual(spy.call_count, 0)

    def test_modified_file_rehashes_only_changed_file(self):
        path_a = self.folder / "a.mp4"
        path_b = self.folder / "b.mp4"
        path_a.write_bytes(b"aaaa")
        path_b.write_bytes(b"bbbb")
        stories.sync_files(self.conn, self.folder)

        # Change size of a.mp4 only.
        path_a.write_bytes(b"aaaa-modified")
        expected_new_a = stories.sha256_file(path_a)
        with mock.patch("stories.sha256_file", wraps=stories.sha256_file) as spy:
            self.assertEqual(stories.sync_files(self.conn, self.folder), 2)
            self.assertEqual(spy.call_count, 1)
            self.assertEqual(spy.call_args.args[0], path_a)

        active_a = self.conn.execute(
            "SELECT sha256, file_size, mtime_ns FROM videos WHERE filename='a.mp4' AND active=1"
        ).fetchone()
        self.assertEqual(active_a["sha256"], expected_new_a)
        self.assertEqual(active_a["file_size"], os.stat(path_a).st_size)

        # Change b.mp4 with same byte length but bumped mtime_ns.
        old_mtime_ns = os.stat(path_b).st_mtime_ns
        path_b.write_bytes(b"BBBB")
        os.utime(path_b, ns=(old_mtime_ns + 5_000_000, old_mtime_ns + 5_000_000))
        expected_new_b = stories.sha256_file(path_b)
        with mock.patch("stories.sha256_file", wraps=stories.sha256_file) as spy:
            self.assertEqual(stories.sync_files(self.conn, self.folder), 2)
            self.assertEqual(spy.call_count, 1)
            self.assertEqual(spy.call_args.args[0], path_b)

        active_b = self.conn.execute(
            "SELECT sha256, file_size, mtime_ns FROM videos WHERE filename='b.mp4' AND active=1"
        ).fetchone()
        self.assertEqual(active_b["sha256"], expected_new_b)
        self.assertEqual(active_b["mtime_ns"], os.stat(path_b).st_mtime_ns)

    def test_sha256_file_never_runs_inside_sqlite_transaction(self):
        (self.folder / "one.mp4").write_bytes(b"payload-1")
        (self.folder / "two.mp4").write_bytes(b"payload-2")

        orig_sha256 = stories.sha256_file
        observed_in_tx: list[bool] = []

        def checked_sha256(path: Path) -> str:
            observed_in_tx.append(self.conn.in_transaction)
            self.assertFalse(
                self.conn.in_transaction,
                f"sha256_file({path.name}) was called while conn.in_transaction is True",
            )
            return orig_sha256(path)

        with mock.patch("stories.sha256_file", side_effect=checked_sha256):
            stories.sync_files(self.conn, self.folder)
            self.assertEqual(observed_in_tx, [False, False])

            # Modify one file and ensure rehash also runs outside transaction.
            (self.folder / "one.mp4").write_bytes(b"payload-1-updated")
            stories.sync_files(self.conn, self.folder)
            self.assertEqual(observed_in_tx, [False, False, False])

    def test_rename_and_deduplication_preserve_single_video_row(self):
        path_a = self.folder / "a.mp4"
        path_a.write_bytes(b"same-content")
        stories.sync_files(self.conn, self.folder)
        original_id = self.conn.execute(
            "SELECT id FROM videos WHERE active=1"
        ).fetchone()["id"]

        # Rename a.mp4 -> renamed.mp4: same sha256 updates filename on existing row.
        path_renamed = self.folder / "renamed.mp4"
        path_a.rename(path_renamed)
        with mock.patch("stories.sha256_file", wraps=stories.sha256_file) as spy:
            self.assertEqual(stories.sync_files(self.conn, self.folder), 1)
            self.assertEqual(spy.call_count, 1)

        row = self.conn.execute(
            "SELECT id, filename, active FROM videos WHERE active=1"
        ).fetchone()
        self.assertEqual(row["id"], original_id)
        self.assertEqual(row["filename"], "renamed.mp4")

        # Duplicate bytes in another file still produce 1 active videos row.
        (self.folder / "copy.mp4").write_bytes(b"same-content")
        self.assertEqual(stories.sync_files(self.conn, self.folder), 2)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM videos WHERE active=1").fetchone()[
                0
            ],
            1,
        )

    def test_noop_sync_executes_zero_writes_and_opens_no_transaction(self):
        for idx in range(5):
            (self.folder / f"clip_{idx}.mp4").write_bytes(f"payload-{idx}".encode())
        stories.sync_files(self.conn, self.folder)
        # Deactivate one video so both active and inactive rows exist.
        (self.folder / "clip_4.mp4").unlink()
        stories.sync_files(self.conn, self.folder)
        stories.ensure_cycle(self.conn)
        self.conn.commit()

        executed: list[str] = []
        self.conn.set_trace_callback(executed.append)
        changes_before = self.conn.total_changes
        try:
            count = stories.sync_files(self.conn, self.folder)
        finally:
            self.conn.set_trace_callback(None)

        self.assertEqual(count, 4)
        self.assertEqual(self.conn.total_changes - changes_before, 0)
        write_ops = [
            sql
            for sql in executed
            if sql.strip()
            .upper()
            .startswith(("INSERT", "UPDATE", "DELETE", "BEGIN", "COMMIT"))
        ]
        self.assertEqual(write_ops, [])

    def test_targeted_delta_writes_for_add_rename_modify_delete_and_reactivation(self):
        (self.folder / "a.mp4").write_bytes(b"content-a")
        (self.folder / "b.mp4").write_bytes(b"content-b")
        (self.folder / "c.mp4").write_bytes(b"content-c")
        stories.sync_files(self.conn, self.folder)

        # Add 1 file -> exactly 1 row written.
        before = self.conn.total_changes
        (self.folder / "d.mp4").write_bytes(b"content-d")
        self.assertEqual(stories.sync_files(self.conn, self.folder), 4)
        self.assertEqual(self.conn.total_changes - before, 1)

        # Rename 1 file -> exactly 1 row written, id and first_seen_at preserved.
        row_a = self.conn.execute(
            "SELECT id, first_seen_at FROM videos WHERE filename='a.mp4'"
        ).fetchone()
        before = self.conn.total_changes
        (self.folder / "a.mp4").rename(self.folder / "a_renamed.mp4")
        self.assertEqual(stories.sync_files(self.conn, self.folder), 4)
        self.assertEqual(self.conn.total_changes - before, 1)
        row_a_after = self.conn.execute(
            "SELECT id, filename, first_seen_at FROM videos WHERE id=?",
            (row_a["id"],),
        ).fetchone()
        self.assertEqual(row_a_after["filename"], "a_renamed.mp4")
        self.assertEqual(row_a_after["first_seen_at"], row_a["first_seen_at"])

        # Modify 1 file's bytes -> exactly 2 rows written (1 deactivate + 1 insert).
        before = self.conn.total_changes
        (self.folder / "b.mp4").write_bytes(b"content-b-modified")
        self.assertEqual(stories.sync_files(self.conn, self.folder), 4)
        self.assertEqual(self.conn.total_changes - before, 2)

        # Delete 1 file -> exactly 1 row written (1 deactivate).
        row_c = self.conn.execute(
            "SELECT id, first_seen_at FROM videos WHERE filename='c.mp4' AND active=1"
        ).fetchone()
        before = self.conn.total_changes
        (self.folder / "c.mp4").unlink()
        self.assertEqual(stories.sync_files(self.conn, self.folder), 3)
        self.assertEqual(self.conn.total_changes - before, 1)

        # Reactivate deleted file with identical bytes -> exactly 1 row written, id & first_seen_at preserved.
        before = self.conn.total_changes
        (self.folder / "c_restored.mp4").write_bytes(b"content-c")
        self.assertEqual(stories.sync_files(self.conn, self.folder), 4)
        self.assertEqual(self.conn.total_changes - before, 1)
        row_c_after = self.conn.execute(
            "SELECT id, filename, active, first_seen_at FROM videos WHERE id=?",
            (row_c["id"],),
        ).fetchone()
        self.assertEqual(row_c_after["active"], 1)
        self.assertEqual(row_c_after["filename"], "c_restored.mp4")
        self.assertEqual(row_c_after["first_seen_at"], row_c["first_seen_at"])

    def test_legacy_null_stat_backfill_writes_once_then_noop(self):
        video_path = self.folder / "legacy.mp4"
        video_path.write_bytes(b"legacy-bytes")
        digest = stories.sha256_file(video_path)
        self.conn.execute(
            "INSERT INTO videos(sha256, filename, active, first_seen_at, file_size, mtime_ns) "
            "VALUES(?, 'legacy.mp4', 1, '2026-01-01T00:00:00+00:00', NULL, NULL)",
            (digest,),
        )
        self.conn.commit()

        before = self.conn.total_changes
        self.assertEqual(stories.sync_files(self.conn, self.folder), 1)
        self.assertEqual(self.conn.total_changes - before, 1)

        row = self.conn.execute(
            "SELECT file_size, mtime_ns, first_seen_at FROM videos WHERE sha256=?",
            (digest,),
        ).fetchone()
        st = os.stat(video_path)
        self.assertEqual(row["file_size"], st.st_size)
        self.assertEqual(row["mtime_ns"], st.st_mtime_ns)
        self.assertEqual(row["first_seen_at"], "2026-01-01T00:00:00+00:00")

        before_noop = self.conn.total_changes
        self.assertEqual(stories.sync_files(self.conn, self.folder), 1)
        self.assertEqual(self.conn.total_changes - before_noop, 0)

    def test_out_of_band_deactivation_skips_pending_item_and_finishes_cycle(self):
        video_path = self.folder / "only.mp4"
        video_path.write_bytes(b"only-video")
        stories.sync_files(self.conn, self.folder)
        cycle_id = stories.ensure_cycle(self.conn)
        self.conn.commit()
        self.assertIsNotNone(cycle_id)

        # Simulate out-of-band deactivation and matching file removal without calling sync_files.
        self.conn.execute("UPDATE videos SET active=0")
        self.conn.commit()
        video_path.unlink()

        # No-op delta on videos table, yet stale pending cycle item must still be skipped and cycle completed.
        self.assertEqual(stories.sync_files(self.conn, self.folder), 0)

        item = self.conn.execute(
            "SELECT status FROM cycle_items WHERE cycle_id=?", (cycle_id,)
        ).fetchone()
        self.assertEqual(item["status"], "skipped")
        cycle = self.conn.execute(
            "SELECT completed_at FROM cycles WHERE id=?", (cycle_id,)
        ).fetchone()
        self.assertIsNotNone(cycle["completed_at"])


if __name__ == "__main__":
    unittest.main()
