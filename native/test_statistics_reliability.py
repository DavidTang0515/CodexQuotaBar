import datetime as dt
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import codex_usage as usage


def event(total, stamp="2026-10-15T02:00:00Z"):
    return json.dumps({"type": "event_msg", "timestamp": stamp, "payload": {
        "type": "token_count", "info": {"total_token_usage": {
            "input_tokens": total, "total_tokens": total,
        }}}}) + "\n"


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="cqb-statistics-"))
        self.path = self.root / "rollout-one.jsonl"
        self.db = usage.open_database(self.root / "usage.sqlite")

    def tearDown(self):
        self.db.close()  # Fixtures retained under the project's recovery policy.

    def scan(self):
        return usage.refresh_index(self.db, [self.path])

    def total(self):
        return self.db.execute("SELECT COALESCE(SUM(total_tokens),0) FROM usage_events").fetchone()[0]

    def append(self, text):
        with self.path.open("a") as stream:
            stream.write(text)

    def test_large_message_does_not_freeze_known_file(self):
        self.path.write_text(event(10))
        self.scan()
        self.append(json.dumps({"type": "response_item", "payload": "x" * 4096}) + "\n" + event(25))
        with patch.object(usage, "MAX_LINE_BYTES", 512):
            self.assertEqual(self.scan()["status"], "complete")
        self.assertEqual(self.total(), 25)
        self.assertEqual(self.scan()["changedFiles"], 0)
        self.assertEqual(self.total(), 25)

    def test_incremental_read_and_atomic_cursor(self):
        self.path.write_text(event(10))
        self.scan()
        self.append(event(20))
        original = usage.scan_session
        with patch.object(usage, "scan_session", wraps=original) as scan:
            self.scan()
            saved = scan.call_args.args[2]
            self.assertGreater(saved["offset"], 0)
        self.assertEqual(self.total(), 20)

    def test_partial_tail_then_completion_exactly_once(self):
        self.path.write_text(event(10))
        self.scan()
        second = event(30)
        self.append(second[:40])
        self.assertEqual(self.scan()["pendingFiles"], 1)
        self.assertEqual(self.total(), 10)
        self.append(second[40:])
        self.scan(); self.scan()
        self.assertEqual(self.total(), 30)

    def test_append_during_scan_commits_stable_prefix(self):
        self.path.write_text(event(10))
        original = usage.scan_session
        def growing(*args, **kwargs):
            result = original(*args, **kwargs)
            self.append(event(30))
            return result
        with patch.object(usage, "scan_session", side_effect=growing):
            self.assertEqual(self.scan()["pendingFiles"], 1)
        self.assertEqual(self.total(), 10)
        self.scan()
        self.assertEqual(self.total(), 30)

    def test_bad_record_preserves_old_and_accepts_later_confirmed_delta(self):
        self.path.write_text(event(10))
        self.scan()
        self.append("bad json\n" + event(20) + event(30))
        self.assertEqual(self.scan()["status"], "partial")
        self.assertEqual(self.total(), 20)  # Gap 10->20 is not assigned to today.
        self.scan()
        self.assertEqual(self.total(), 20)

    def test_replacement_does_not_add_generations(self):
        self.path.write_text(event(100))
        self.scan()
        self.path.write_text(event(20))
        self.scan()
        self.assertEqual(self.total(), 20)

    def test_incomplete_replacement_retains_good_history(self):
        self.path.write_text(event(100))
        self.scan()
        self.path.write_text("invalid\n" + event(20))
        self.assertEqual(self.scan()["status"], "partial")
        self.assertEqual(self.total(), 100)

    def test_cursor_upgrade_keeps_old_history_until_success(self):
        self.path.write_text(event(100))
        self.scan()
        self.db.execute("UPDATE usage_cursors SET scanner_version=0")
        self.db.commit()
        self.path.write_text("invalid\n")
        self.scan()
        self.assertEqual(self.total(), 100)

    def test_copy_is_reported_without_double_counting(self):
        meta = json.dumps({"type": "session_meta", "payload": {"id": "same"}}) + "\n"
        self.path.write_text(meta + event(10))
        self.scan()
        copy = self.root / "rollout-copy.jsonl"
        copy.write_text(self.path.read_text())
        result = usage.refresh_index(self.db, [self.path, copy])
        self.assertIn("duplicate_session", result["errors"])
        self.assertEqual(self.total(), 10)

    def test_existing_legacy_fragment_updates_despite_missing_older_fragment(self):
        meta = json.dumps({"type": "session_meta", "payload": {"id": "same"}}) + "\n"
        self.path.write_text(meta + event(10))
        self.scan()
        self.db.execute("INSERT INTO usage_files VALUES (?,?,?,?,?)",
                        (str(self.root / "missing-old.jsonl"), 100, 0, "same", "2026-01-01T00:00:00Z"))
        self.db.execute("DELETE FROM usage_cursors")  # Existing v2 index has no cursors.
        self.db.commit()
        self.append(event(20))
        self.scan()
        self.assertEqual(self.total(), 20)

    def test_local_midnight_and_counter_reset(self):
        self.path.write_text(event(100, "2026-10-14T15:59:00Z") + event(120, "2026-10-14T16:01:00Z")
                             + event(5, "2026-10-14T16:02:00Z"))
        self.scan()
        now = dt.datetime(2026, 10, 15, 12, tzinfo=dt.timezone(dt.timedelta(hours=8)))
        self.assertEqual(usage.build_summary(self.db, now)["today"]["totalTokens"], 25)


if __name__ == "__main__":
    unittest.main()
