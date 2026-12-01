#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import json
import hashlib
import os
import pathlib
import sqlite3
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


SCHEMA_VERSION = 2
MAX_LINE_BYTES = 4 * 1024 * 1024
MAX_TOKEN_VALUE = 2**53 - 1
SCANNER_VERSION = 1
TOKEN_KEYS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def support_directory() -> pathlib.Path:
    override = os.environ.get("CODEX_QUOTA_BAR_SUPPORT_DIR")
    if override:
        return pathlib.Path(override).expanduser()
    return pathlib.Path.home() / "Library" / "Application Support" / "CodexQuotaBar"


def codex_home() -> pathlib.Path:
    return pathlib.Path(os.environ.get("CODEX_HOME") or pathlib.Path.home() / ".codex").expanduser()


def is_codex_usage_model(model: str | None) -> bool:
    value = (model or "unknown").strip().lower()
    return value != "codex-auto-review" and not value.startswith("deepseek")


def token_values(value: object) -> dict[str, int] | None:
    if not isinstance(value, dict):
        return None
    result: dict[str, int] = {}
    for key in TOKEN_KEYS:
        try:
            raw = value.get(key)
            if raw is None:
                raw = 0
            if isinstance(raw, bool):
                return None
            number = int(raw)
            if number < 0 or number > MAX_TOKEN_VALUE or (isinstance(raw, float) and raw != number):
                return None
            result[key] = number
        except (TypeError, ValueError, OverflowError):
            return None
    return result


def token_delta(current: dict[str, int], previous: dict[str, int] | None) -> dict[str, int]:
    if previous is None or any(current[key] < previous[key] for key in TOKEN_KEYS):
        return current.copy()
    return {key: current[key] - previous[key] for key in TOKEN_KEYS}


def parse_session(
    path: pathlib.Path, thread_models: dict[str, str] | None = None, issues: list[str] | None = None
) -> tuple[str, list[dict[str, object]]]:
    state, events, found_issues = scan_session(path, thread_models)
    if issues is not None:
        issues.extend(found_issues)
    return state["session_id"], events


def header_type(prefix: bytes) -> str | None:
    """Read only complete top-level scalar fields; never inspect nested message text."""
    decoder = json.JSONDecoder()
    text = prefix.decode("utf-8", errors="replace").lstrip()
    if not text.startswith("{"):
        return None
    pos = 1
    try:
        while pos < len(text):
            while text[pos].isspace() or text[pos] == ",": pos += 1
            key, pos = decoder.raw_decode(text, pos)
            while text[pos].isspace(): pos += 1
            if text[pos] != ":": return None
            pos += 1
            while text[pos].isspace(): pos += 1
            if text[pos] in "{[": return None
            value, pos = decoder.raw_decode(text, pos)
            if key == "type": return value if isinstance(value, str) else None
    except (ValueError, IndexError):
        pass
    return None


def scan_session(path: pathlib.Path, thread_models=None, saved=None, *, complete_lines=False, end_offset=None):
    state = dict(saved) if saved else {
        "session_id": path.stem, "model": "unknown", "previous": None,
        "offset": 0, "line": 0, "uncertain": False, "issues": [],
    }
    session_id = state["session_id"]
    current_model = state["model"]
    fallback_model = (thread_models or {}).get(session_id, "unknown")
    previous = state["previous"]
    events: list[dict[str, object]] = []
    pending_unknown: list[int] = []
    issues = list(state["issues"])
    def issue(code: str):
        if code not in issues and len(issues) < 5:
            issues.append(code)
    with path.open("rb") as handle:
        limit = os.fstat(handle.fileno()).st_size
        if end_offset is not None:
            limit = min(limit, end_offset)
        handle.seek(state["offset"])
        line_number = state["line"]
        while handle.tell() < limit:
            start = handle.tell()
            line = handle.readline(min(MAX_LINE_BYTES + 1, limit - start))
            if not line:
                break
            prefix = line[:65536]
            oversized = len(line) > MAX_LINE_BYTES
            if oversized:
                while line and not line.endswith(b"\n") and handle.tell() < limit:
                    line = handle.readline(min(MAX_LINE_BYTES + 1, limit - handle.tell()))
            if complete_lines and not line.endswith(b"\n"):
                handle.seek(start)
                break
            line_number += 1
            if oversized:
                if header_type(prefix) != "response_item":
                    issue("oversized_record")
                    state["uncertain"] = True
                continue
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                issue("invalid_record")
                state["uncertain"] = True
                continue
            if not isinstance(row, dict):
                issue("invalid_record")
                state["uncertain"] = True
                continue
            payload = row.get("payload")
            if not isinstance(payload, dict):
                continue
            row_type = row.get("type")
            if row_type == "session_meta":
                session_id = str(payload.get("id") or payload.get("session_id") or session_id)
                fallback_model = (thread_models or {}).get(session_id, fallback_model)
                continue
            if row_type == "turn_context":
                current_model = str(payload.get("model") or current_model)
                for event_index in pending_unknown:
                    events[event_index]["model"] = current_model
                pending_unknown = []
                continue
            if row_type != "event_msg" or payload.get("type") != "token_count":
                continue
            info = payload.get("info")
            if not isinstance(info, dict):
                continue
            current = token_values(info.get("total_token_usage"))
            if current is None:
                issue("invalid_tokens")
                state["uncertain"] = True
                continue
            timestamp = row.get("timestamp")
            if not isinstance(timestamp, str) or parse_timestamp(timestamp) is None:
                issue("invalid_timestamp")
                previous = current
                continue
            delta = token_delta(current, previous)
            previous = current
            if state["uncertain"]:
                # Missing usage could belong to a different day/model. Re-anchor,
                # rather than falsely attributing the whole gap to this timestamp.
                state["uncertain"] = False
                continue
            if not any(delta.values()):
                continue
            events.append(
                {
                    "eventIndex": line_number,
                    "timestamp": timestamp,
                    "model": current_model,
                    **delta,
                }
            )
            if current_model == "unknown":
                pending_unknown.append(len(events) - 1)
        state.update(offset=handle.tell(), line=line_number)
    for event_index in pending_unknown:
        events[event_index]["model"] = fallback_model
    state.update(session_id=session_id, model=current_model, previous=previous, issues=issues)
    return state, events, issues


def open_database(path: pathlib.Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    connection = sqlite3.connect(path)
    path.chmod(0o600)
    connection.executescript(
        """
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS usage_meta (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS usage_files (
          path TEXT PRIMARY KEY,
          size INTEGER NOT NULL,
          mtime_ns INTEGER NOT NULL,
          session_id TEXT NOT NULL,
          indexed_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS usage_events (
          file_path TEXT NOT NULL,
          event_index INTEGER NOT NULL,
          occurred_at TEXT NOT NULL,
          model TEXT NOT NULL,
          input_tokens INTEGER NOT NULL,
          cached_input_tokens INTEGER NOT NULL,
          output_tokens INTEGER NOT NULL,
          reasoning_output_tokens INTEGER NOT NULL,
          total_tokens INTEGER NOT NULL,
          PRIMARY KEY (file_path, event_index),
          FOREIGN KEY (file_path) REFERENCES usage_files(path) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_usage_events_occurred_at
        ON usage_events(occurred_at);
        CREATE TABLE IF NOT EXISTS usage_cursors (
          path TEXT PRIMARY KEY, scanner_version INTEGER NOT NULL,
          identity TEXT NOT NULL, fingerprint TEXT NOT NULL,
          state TEXT NOT NULL
        );
        """
    )
    connection.execute("PRAGMA foreign_keys=ON")
    stored = connection.execute("SELECT value FROM usage_meta WHERE key = 'schema_version'").fetchone()
    if stored is None or stored[0] != str(SCHEMA_VERSION):
        with connection:
            # Additive migration: leave confirmed history available for rollback.
            connection.execute(
                "INSERT OR REPLACE INTO usage_meta(key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
    return connection


def fingerprint(path: pathlib.Path, offset: int) -> str:
    with path.open("rb") as stream:
        first = stream.read(min(offset, 4096))
        stream.seek(max(0, offset - 4096))
        tail = stream.read(min(offset, 4096))
    return hashlib.sha256(first + tail).hexdigest()


def verified_replaced_prefix(connection, path, candidate, thread_models):
    """An inode change alone does not mean that already-indexed usage changed.

    Boundary fingerprints are only a fast precheck. Replay the complete committed
    prefix and compare its usage ledger and parser state before trusting a cursor.
    Historical bad records may remain partial; they must not freeze a valid suffix.
    """
    replay, events, _ = scan_session(path, thread_models, complete_lines=True,
                                   end_offset=candidate["offset"])
    fields = ("offset", "line", "session_id", "model", "previous", "uncertain")
    if any(replay.get(key) != candidate.get(key) for key in fields):
        return False
    actual = [
        (e["eventIndex"], e["timestamp"], e["model"], *(e[k] for k in TOKEN_KEYS))
        for e in events
    ]
    stored = connection.execute("""
        SELECT event_index, occurred_at, model, input_tokens, cached_input_tokens,
               output_tokens, reasoning_output_tokens, total_tokens
        FROM usage_events WHERE file_path=? AND event_index<=? ORDER BY event_index
    """, (str(path), candidate["line"])).fetchall()
    return actual == stored


def discover_session_files(root: pathlib.Path) -> tuple[list[pathlib.Path], bool]:
    files: set[pathlib.Path] = set()
    complete = True
    available = False
    def failed(_error):
        nonlocal complete
        complete = False
    for directory, recursive in ((root / "sessions", True), (root / "archived_sessions", False)):
        if not directory.exists():
            if recursive:
                complete = False
            continue
        available = True
        for current, dirs, names in os.walk(directory, onerror=failed, followlinks=False):
            if not recursive:
                dirs[:] = []
            for name in names:
                if name.endswith(".jsonl") and (not recursive or name.startswith("rollout-")):
                    path = pathlib.Path(current) / name
                    if not path.is_symlink():
                        files.add(path)
        if not directory.is_dir():
            complete = False
    return sorted(files), complete and available


def load_thread_models(root: pathlib.Path) -> dict[str, str]:
    database = root / "state_5.sqlite"
    if not database.exists():
        return {}
    try:
        connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        rows = connection.execute("SELECT id, model FROM threads WHERE model IS NOT NULL AND model != ''")
        result = {str(thread_id): str(model) for thread_id, model in rows}
        connection.close()
        return result
    except sqlite3.Error:
        return {}


def refresh_index(
    connection: sqlite3.Connection,
    files: list[pathlib.Path],
    thread_models: dict[str, str] | None = None,
    *, discovery_complete: bool = True, source_root: pathlib.Path | None = None,
) -> dict[str, object]:
    known = {
        row[0]: (int(row[1]), int(row[2]))
        for row in connection.execute("SELECT path, size, mtime_ns FROM usage_files")
    }
    if source_root is not None:
        for directory in (source_root / "sessions", source_root / "archived_sessions"):
            if not directory.is_dir() and any(path.startswith(str(directory) + os.sep) for path in known):
                discovery_complete = False
    discovered = {str(path) for path in files}
    changed = 0
    errors: list[str] = []
    pending = 0
    recovered = 0

    for path in files:
        try:
            stat = path.stat()
        except OSError as exc:
            errors.append("file_unavailable")
            continue
        key = str(path)
        signature = (stat.st_size, stat.st_mtime_ns)
        identity = f"{stat.st_dev}:{stat.st_ino}"
        cursor = connection.execute(
            "SELECT scanner_version,identity,fingerprint,state FROM usage_cursors WHERE path=?", (key,)
        ).fetchone()
        saved = None
        try:
            if cursor and cursor[0] == SCANNER_VERSION:
                candidate = json.loads(cursor[3])
                append_only = known.get(key) == signature or stat.st_size > known.get(key, (0, 0))[0]
                if stat.st_size >= candidate["offset"] and fingerprint(path, candidate["offset"]) == cursor[2]:
                    if (cursor[1] == identity and append_only) or verified_replaced_prefix(connection, path, candidate, thread_models):
                        saved = candidate
            if saved and cursor[1] == identity and known.get(key) == signature and saved["offset"] == stat.st_size:
                errors.extend(saved["issues"])
                continue
            state, events, issues = scan_session(path, thread_models, saved, complete_lines=True)
            after = path.stat()
            if ((after.st_dev, after.st_ino) != (stat.st_dev, stat.st_ino)
                    or after.st_size < stat.st_size
                    or (after.st_size == stat.st_size and after.st_mtime_ns != stat.st_mtime_ns)):
                errors.append("file_changed_during_scan")
                continue
            errors.extend(issues)
            pending += int(state["offset"] < after.st_size)
            other = connection.execute(
                "SELECT path FROM usage_files WHERE session_id=? AND path<>? LIMIT 1",
                (state["session_id"], key),
            ).fetchone()
            if other and key not in known:
                # A copied/moved rollout is not a second independent conversation.
                # Keep the confirmed canonical index and surface the ambiguity.
                errors.append("duplicate_session")
                continue
            # On replacement, ambiguous data must not be merged with another generation.
            if cursor and saved is None and issues and key in known:
                errors.append("replacement_incomplete")
                continue
            boundary = fingerprint(path, state["offset"])
        except (OSError, ValueError, KeyError):
            errors.append("file_unavailable")
            continue
        with connection:
            if saved is None and not issues:
                connection.execute("DELETE FROM usage_events WHERE file_path = ?", (key,))
            connection.execute(
                """
                INSERT INTO usage_files(path, size, mtime_ns, session_id, indexed_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                  size=excluded.size,
                  mtime_ns=excluded.mtime_ns,
                  session_id=excluded.session_id,
                  indexed_at=excluded.indexed_at
                """,
                (key, *signature, state["session_id"], utc_now()),
            )
            connection.execute(
                "INSERT OR REPLACE INTO usage_cursors VALUES (?,?,?,?,?)",
                (key, SCANNER_VERSION, identity, boundary, json.dumps(state, separators=(",", ":"))),
            )
            connection.executemany(
                """
                INSERT OR REPLACE INTO usage_events(
                  file_path, event_index, occurred_at, model, input_tokens,
                  cached_input_tokens, output_tokens, reasoning_output_tokens, total_tokens
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        key,
                        event["eventIndex"],
                        event["timestamp"],
                        event["model"],
                        event["input_tokens"],
                        event["cached_input_tokens"],
                        event["output_tokens"],
                        event["reasoning_output_tokens"],
                        event["total_tokens"],
                    )
                    for event in events
                ],
            )
        changed += 1
        recovered += int(saved is not None and cursor is not None and cursor[1] != identity)

    # Source retention and permissions can change independently of usage. Never
    # delete confirmed historical totals merely because a rollout disappeared.
    missing_count = len(set(known) - discovered)
    if missing_count:
        errors.append("saved_sources_missing")
    indexed = connection.execute("SELECT COUNT(*) FROM usage_files").fetchone()[0]
    return {
        "status": "complete" if discovery_complete and not errors and not pending else ("partial" if files else "unavailable"),
        "discoveredFiles": len(files),
        "indexedFiles": indexed,
        "changedFiles": changed,
        "errors": errors[:5],
        "pendingFiles": pending,
        "missingFiles": missing_count,
        "recoveredFiles": recovered,
        "scannedAt": utc_now(),
    }


def parse_timestamp(value: str) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def range_start(kind: str, now: dt.datetime) -> dt.datetime | None:
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if kind == "today":
        return today
    if kind == "7d":
        return today - dt.timedelta(days=6)
    if kind == "30d":
        return today - dt.timedelta(days=29)
    if kind == "month":
        return today.replace(day=1)
    return None


def aggregate(rows: list[sqlite3.Row], start: dt.datetime | None, now: dt.datetime) -> dict[str, int]:
    totals = {
        "inputTokens": 0,
        "cachedInputTokens": 0,
        "outputTokens": 0,
        "reasoningTokens": 0,
        "totalTokens": 0,
    }
    for row in rows:
        occurred = parse_timestamp(row[0])
        if occurred is None or occurred > now or (start is not None and occurred.astimezone(now.tzinfo) < start):
            continue
        if not is_codex_usage_model(str(row[1])):
            continue
        totals["inputTokens"] += int(row[2])
        totals["cachedInputTokens"] += min(int(row[2]), int(row[3]))
        totals["outputTokens"] += int(row[4])
        totals["reasoningTokens"] += int(row[5])
        totals["totalTokens"] += int(row[6])
    return totals


def local_now() -> dt.datetime:
    # astimezone() alone gives a fixed offset on macOS; retain DST rules for ranges.
    try:
        zone = pathlib.Path("/etc/localtime").resolve().as_posix().split("zoneinfo/", 1)[1]
        return dt.datetime.now(ZoneInfo(zone))
    except (OSError, IndexError, ZoneInfoNotFoundError):
        return dt.datetime.now().astimezone()


def build_summary(connection: sqlite3.Connection, now: dt.datetime | None = None) -> dict[str, dict[str, int]]:
    now = now or local_now()
    kinds = ("today", "7d", "30d", "month", "all")
    starts = {kind: range_start(kind, now) for kind in kinds}
    totals = {kind: aggregate([], None, now) for kind in kinds}
    rows = connection.execute("""
        SELECT occurred_at, model, input_tokens, cached_input_tokens,
               output_tokens, reasoning_output_tokens, total_tokens FROM usage_events
    """)
    for row in rows:
        occurred = parse_timestamp(row[0])
        if occurred is None or occurred > now or not is_codex_usage_model(str(row[1])):
            continue
        components = (int(row[2]), min(int(row[2]), int(row[3])), int(row[4]), int(row[5]), int(row[6]))
        for kind in kinds:
            if starts[kind] is None or occurred >= starts[kind]:
                for key, value in zip(totals[kind], components):
                    totals[kind][key] += value
    return totals


def main() -> int:
    support = support_directory()
    try:
        connection = open_database(support / "usage.sqlite")
        root = codex_home()
        files, complete = discover_session_files(root)
        source_status = refresh_index(connection, files, load_thread_models(root), discovery_complete=complete, source_root=root)
        result = {
            "schemaVersion": SCHEMA_VERSION,
            "ok": True,
            "updatedAt": utc_now(),
            "error": None,
            "sourceStatus": source_status,
            "ranges": build_summary(connection),
        }
        connection.close()
    except Exception as exc:
        result = {
            "schemaVersion": SCHEMA_VERSION,
            "ok": False,
            "updatedAt": utc_now(),
            "error": "Local usage scan failed.",
            "sourceStatus": None,
            "ranges": {},
        }
    json.dump(result, sys.stdout, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.write("\n")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
