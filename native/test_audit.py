import datetime as dt
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import codex_quota as quota
import codex_usage as usage


class QuotaTransportTests(unittest.TestCase):
    def test_helper_sigterm_reaps_owned_app_server(self):
        folder = pathlib.Path(tempfile.mkdtemp(prefix="cqb-cancel-test-"))
        pid_file = folder / "server.pid"
        executable = folder / "fake-codex"
        executable.write_text("#!/usr/bin/python3\nimport os,time,signal,pathlib\n"
                              "signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
                              f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
                              "time.sleep(5)\n")
        executable.chmod(0o700)
        env = os.environ.copy()
        env["CODEX_CLI_PATH"] = str(executable)
        helper = subprocess.Popen([sys.executable, str(pathlib.Path(quota.__file__))], env=env, stdout=subprocess.PIPE)
        limit = time.monotonic() + 2
        while not pid_file.exists() and time.monotonic() < limit:
            time.sleep(.01)
        self.assertTrue(pid_file.exists())
        pid = int(pid_file.read_text())
        helper.terminate()
        output = helper.communicate(timeout=2)[0]
        self.assertEqual(json.loads(output)["errorCode"], "cancelled")
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def query(self, code, timeout=0.3, **limits):
        popen = subprocess.Popen
        def spawn(_args, **kwargs):
            return popen([sys.executable, "-c", code], **kwargs)
        with patch.object(quota, "find_codex", return_value=sys.executable), \
             patch.object(quota.subprocess, "Popen", side_effect=spawn), \
             patch.object(quota, "TIMEOUT_SECONDS", timeout):
            return quota.read_quota()

    @staticmethod
    def response():
        return (json.dumps({"id": 1, "result": {}}) + "\n" + json.dumps({"id": 2, "result": {
            "rateLimits": {"primary": {"usedPercent": 20}, "secondary": {"usedPercent": 5}}
        }}) + "\n").encode()

    def test_two_responses_in_one_write(self):
        value = self.query(f"import os,time;os.write(1,{self.response()!r});time.sleep(1)")
        self.assertEqual(value["fiveHourLeft"], 80)

    def test_fragmented_response_and_immediate_eof(self):
        wire = self.response()
        value = self.query(f"import os,time;os.write(1,{wire[:15]!r});time.sleep(.02);os.write(1,{wire[15:]!r})")
        self.assertEqual(value["sevenDayLeft"], 95)

    def test_partial_line_respects_timeout(self):
        start = time.monotonic()
        with self.assertRaises(quota.QuotaError) as result:
            self.query("import os,time;os.write(1,b'{');time.sleep(5)", timeout=.1)
        self.assertEqual(result.exception.code, "timeout")
        self.assertLess(time.monotonic() - start, 1)

    def test_output_limit(self):
        with patch.object(quota, "MAX_LINE_BYTES", 32):
            with self.assertRaises(quota.QuotaError) as result:
                self.query("import os,time;os.write(1,b'x'*100);time.sleep(1)")
        self.assertEqual(result.exception.code, "invalid_response")

    def test_nonfinite_window_does_not_destroy_other_window(self):
        for invalid in ("NaN", "Infinity", True):
            result = quota.normalize({"primary": {"usedPercent": invalid}, "secondary": {"usedPercent": 10}})
            self.assertTrue(result["ok"])
            self.assertIsNone(result["fiveHourLeft"])
            self.assertEqual(result["sevenDayLeft"], 90)

    def test_rpc_error_is_redacted(self):
        raw = json.dumps({"id": 2, "error": {"message": "auth failed secret-value"}}).encode() + b"\n"
        with self.assertRaises(quota.QuotaError) as result:
            self.query(f"import os;os.write(1,{raw!r})")
        self.assertEqual(result.exception.code, "authentication")
        self.assertNotIn("secret-value", str(result.exception))


class UsageIntegrityTests(unittest.TestCase):
    def setUp(self):
        # Deliberately retained: repository policy requires approval for deletion.
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="cqb-audit-tests-"))
        self.db = usage.open_database(self.root / "usage.sqlite")
        self.path = self.root / "rollout-test.jsonl"
        self.row = {"type": "event_msg", "timestamp": "2026-09-30T01:00:00Z", "payload": {
            "type": "token_count", "info": {"total_token_usage": {"input_tokens": 10, "total_tokens": 10}}
        }}
        self.path.write_text(json.dumps(self.row) + "\n")

    def tearDown(self):
        self.db.close()

    def test_nonobject_and_bad_tokens_are_isolated(self):
        bad = json.loads(json.dumps(self.row))
        bad["payload"]["info"]["total_token_usage"]["input_tokens"] = float("inf")
        self.path.write_text("[]\n" + json.dumps(bad) + "\n" + json.dumps(self.row))
        issues = []
        _, events = usage.parse_session(self.path, issues=issues)
        self.assertEqual(len(events), 0)  # Re-anchor after an ambiguous usage gap.
        self.assertEqual(len(issues), 2)

    def test_unavailable_source_keeps_index(self):
        usage.refresh_index(self.db, [self.path])
        files, complete = usage.discover_session_files(self.root / "missing-source")
        status = usage.refresh_index(self.db, files, discovery_complete=complete)
        self.assertEqual(status["status"], "unavailable")
        self.assertEqual(status["indexedFiles"], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0], 1)

    def test_bad_update_preserves_previous_good_file(self):
        usage.refresh_index(self.db, [self.path])
        self.path.write_text("[]\n")
        status = usage.refresh_index(self.db, [self.path])
        self.assertEqual(status["status"], "partial")
        self.assertEqual(self.db.execute("SELECT SUM(total_tokens) FROM usage_events").fetchone()[0], 10)

    def test_missing_previously_indexed_archive_keeps_events(self):
        (self.root / "sessions").mkdir()
        archive = self.root / "archived_sessions"
        archive.mkdir()
        archived = archive / "old.jsonl"
        archived.write_text(json.dumps(self.row) + "\n")
        usage.refresh_index(self.db, [self.path, archived])
        original = pathlib.Path.is_dir
        with patch.object(pathlib.Path, "is_dir", lambda p: False if p == archive else original(p)):
            status = usage.refresh_index(self.db, [self.path], source_root=self.root)
        self.assertEqual(status["status"], "partial")
        self.assertEqual(status["indexedFiles"], 2)

    def test_file_changes_during_parse_keeps_previous_events(self):
        usage.refresh_index(self.db, [self.path])
        self.path.write_text(json.dumps(self.row) + "\n\n")
        original = usage.scan_session
        def changing_parse(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            with path.open("a") as stream:
                stream.write("\n")
            return result
        with patch.object(usage, "scan_session", side_effect=changing_parse):
            status = usage.refresh_index(self.db, [self.path])
        self.assertEqual(status["status"], "partial")
        self.assertEqual(self.db.execute("SELECT SUM(total_tokens) FROM usage_events").fetchone()[0], 10)

    def test_partial_discovery_does_not_prune_missing(self):
        usage.refresh_index(self.db, [self.path])
        unreadable = self.root / "not-found.jsonl"
        status = usage.refresh_index(self.db, [unreadable])
        self.assertEqual(status["status"], "partial")
        self.assertEqual(status["indexedFiles"], 1)

    def test_future_excluded_and_streaming_summary_matches_ranges(self):
        usage.refresh_index(self.db, [self.path])
        now = dt.datetime(2026, 9, 30, 12, tzinfo=dt.timezone.utc)
        future = ("2099-01-01T00:00:00Z", "gpt-test", 100, 0, 0, 0, 100)
        self.assertEqual(usage.aggregate([future], now, now)["totalTokens"], 0)
        rows = list(self.db.execute("SELECT occurred_at,model,input_tokens,cached_input_tokens,output_tokens,reasoning_output_tokens,total_tokens FROM usage_events"))
        expected = {k: usage.aggregate(rows, usage.range_start(k, now), now) for k in ("today", "7d", "30d", "month", "all")}
        self.assertEqual(usage.build_summary(self.db, now), expected)

    def test_dst_midnight_uses_local_zone_rules(self):
        now = dt.datetime(2026, 11, 1, 16, tzinfo=ZoneInfo("America/New_York"))
        midnight = usage.range_start("today", now)
        self.assertEqual(midnight.utcoffset(), dt.timedelta(hours=-4))
        self.assertEqual(now.utcoffset(), dt.timedelta(hours=-5))

    def test_generated_data_permissions(self):
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.root / "usage.sqlite").stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
