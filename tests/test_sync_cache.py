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


if __name__ == "__main__":
    unittest.main()
