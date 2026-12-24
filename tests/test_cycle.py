import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stories import claim_one, database, mark_result, sync_files


class CycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / "cache"
        self.folder.mkdir()
        self.conn = database(Path(self.tmp.name) / "state.sqlite3")
        self.addCleanup(self.conn.close)

    def add(self, name, contents):
        (self.folder / name).write_bytes(contents)
        sync_files(self.conn, self.folder)

    def publish_fake(self, local_day):
        claim = claim_one(self.conn, local_day, scheduled=True)
        self.assertIsNotNone(claim)
        attempt_id, item = claim
        mark_result(self.conn, attempt_id, "posted", story_pk=str(attempt_id))
        return item["filename"]

    def test_random_complete_rounds_without_early_repeat(self):
        for i in range(10):
            self.add(f"{i:02d}.mp4", f"video{i}".encode())
        first = [self.publish_fake(f"2026-11-{i:02d}") for i in range(1, 11)]
        second = [self.publish_fake(f"2026-12-{i:02d}") for i in range(1, 11)]
        expected = {f"{i:02d}.mp4" for i in range(10)}
        self.assertEqual(set(first), expected)
        self.assertEqual(set(second), expected)
        self.assertEqual(len(first), len(set(first)))
        self.assertEqual(len(second), len(set(second)))

    def test_new_video_only_joins_next_round(self):
        self.add("a.mp4", b"a")
        self.add("b.mp4", b"b")
        first = self.publish_fake("2026-11-01")
        self.add("c.mp4", b"c")
        second = self.publish_fake("2026-11-02")
        self.assertEqual({first, second}, {"a.mp4", "b.mp4"})
        next_round = {self.publish_fake(f"2026-11-{i:02d}") for i in (3, 4, 5)}
        self.assertEqual(next_round, {"a.mp4", "b.mp4", "c.mp4"})

    def test_identical_bytes_not_duplicated(self):
        self.add("a.mp4", b"same")
        self.add("b.mp4", b"same")
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM videos WHERE active=1").fetchone()[
                0
            ],
            1,
        )

    def test_unknown_freezes_schedule_until_manual_reconciliation(self):
        self.add("a.mp4", b"a")
        attempt, _ = claim_one(self.conn, "2026-11-01", scheduled=True)
        mark_result(self.conn, attempt, "unknown", error="network timeout")
        with self.assertRaises(RuntimeError):
            claim_one(self.conn, "2026-11-02", scheduled=True)
        mark_result(self.conn, attempt, "posted", story_pk="verified-by-user")
        self.assertIsNone(claim_one(self.conn, "2026-11-01", scheduled=True))
        attempt2, _ = claim_one(self.conn, "2026-11-02", scheduled=True)
        mark_result(self.conn, attempt2, "posted", story_pk="second")

    def test_removed_file_excluded_from_current_cycle(self):
        self.add("a.mp4", b"a")
        self.add("b.mp4", b"b")
        # cycle created before physical deletion
        with self.conn:
            from stories import ensure_cycle

            ensure_cycle(self.conn)
        (self.folder / "a.mp4").unlink()
        sync_files(self.conn, self.folder)
        self.assertEqual(self.publish_fake("2026-11-01"), "b.mp4")

    def test_no_second_post_same_local_day(self):
        self.add("a.mp4", b"a")
        self.add("b.mp4", b"b")
        self.publish_fake("2026-11-01")
        self.assertIsNone(claim_one(self.conn, "2026-11-01", scheduled=True))


if __name__ == "__main__":
    unittest.main()
