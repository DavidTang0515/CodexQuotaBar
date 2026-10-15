#!/usr/bin/env python3
"""Synthetic, retained-fixture benchmark; never reads real Codex sessions."""
import datetime as dt
import json
import pathlib
import resource
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "native"))
import codex_usage as usage

folder = pathlib.Path(tempfile.mkdtemp(prefix="cqb-usage-benchmark-"))
path = folder / "rollout-fixture.jsonl"
now = dt.datetime(2026, 9, 30, 12, tzinfo=dt.timezone.utc)
def row(i):
    return {"type": "event_msg", "timestamp": (now - dt.timedelta(minutes=20000-i)).isoformat(),
            "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": i * 10, "total_tokens": i * 10}}}}
with path.open("w") as handle:
    for i in range(1, 20001):
        handle.write(json.dumps(row(i)) + "\n")
db = usage.open_database(folder / "usage.sqlite")
def measure(name, operation):
    start = time.perf_counter(); cpu = time.process_time()
    value = operation()
    print(json.dumps({"phase": name, "wall_seconds": time.perf_counter()-start, "cpu_seconds": time.process_time()-cpu}))
    return value
measure("cold_scan", lambda: usage.refresh_index(db, [path]))
unchanged = measure("unchanged_scan", lambda: usage.refresh_index(db, [path]))
assert unchanged["changedFiles"] == 0
with path.open("a") as handle: handle.write(json.dumps(row(20001)) + "\n")
measure("append_scan", lambda: usage.refresh_index(db, [path]))
rows = list(db.execute("SELECT occurred_at,model,input_tokens,cached_input_tokens,output_tokens,reasoning_output_tokens,total_tokens FROM usage_events"))
reference = measure("five_pass_reference", lambda: {k: usage.aggregate(rows, usage.range_start(k, now), now) for k in ("today", "7d", "30d", "month", "all")})
summary = measure("streaming_summary", lambda: usage.build_summary(db, now))
assert summary == reference
db.close()
print(json.dumps({"equivalent": True, "events": len(rows), "fixture_bytes": path.stat().st_size,
                  "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, "retained": str(folder)}))
