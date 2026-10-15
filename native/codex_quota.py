#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import pathlib
import selectors
import math
import threading
import shutil
import signal
import subprocess
import sys
import time


TIMEOUT_SECONDS = 10
VERSION = json.loads(pathlib.Path(__file__).with_name("version.json").read_text())["version"]
CLIENT_INFO = {"name": "codex-quota-bar", "title": "CodexQuotaBar", "version": VERSION}
MAX_LINE_BYTES = 256 * 1024
MAX_OUTPUT_BYTES = 2 * 1024 * 1024


class QuotaError(Exception):
    def __init__(self, message: str, code: str = "unavailable"):
        super().__init__(message)
        self.code = code


def find_codex() -> str | None:
    override = os.environ.get("CODEX_CLI_PATH")
    if override:
        candidate = pathlib.Path(override).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)

    for candidate in (
        pathlib.Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"),
        pathlib.Path.home() / "Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
        pathlib.Path("/Applications/ChatGPT.app/Contents/Resources/codex"),
        pathlib.Path.home() / "Applications/ChatGPT.app/Contents/Resources/codex",
        pathlib.Path("/Applications/Codex.app/Contents/Resources/codex"),
        pathlib.Path.home() / "Applications/Codex.app/Contents/Resources/codex",
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)

    return shutil.which("codex")


def codex_env() -> dict[str, str]:
    home = str(pathlib.Path.home())
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    return {
        "CODEX_CI": "1",
        "CODEX_HOME": os.environ.get("CODEX_HOME") or str(pathlib.Path(home) / ".codex"),
        "CODEX_SHELL": "1",
        "HOME": os.environ.get("HOME") or home,
        "LOGNAME": os.environ.get("LOGNAME") or user,
        "PATH": os.environ.get("PATH")
        or "/Applications/ChatGPT.app/Contents/Resources:/Applications/Codex.app/Contents/Resources:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "SHELL": os.environ.get("SHELL") or "/bin/zsh",
        "TMPDIR": os.environ.get("TMPDIR") or "/tmp",
        "USER": user,
    }


def stop_process(proc: subprocess.Popen) -> None:
    # The group belongs to this helper; terminate descendants even if the leader exited.
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        proc.wait()
        return
    try:
        proc.wait(timeout=0.3)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait(timeout=0.5)



def pick(data: dict, *keys: str):
    for key in keys:
        value = data.get(key)
        if value is not None:
            return value
    return None


def select_codex_bucket(result: dict) -> dict:
    if not isinstance(result, dict):
        return {}
    by_id = result.get("rateLimitsByLimitId")
    if isinstance(by_id, dict):
        for key, bucket in by_id.items():
            if isinstance(bucket, dict) and str(key).lower() == "codex":
                return bucket
        for key, bucket in by_id.items():
            if not isinstance(bucket, dict):
                continue
            limit_id = str(pick(bucket, "limitId", "limit_id") or "").lower()
            limit_name = str(pick(bucket, "limitName", "limit_name") or "").lower()
            if limit_id.startswith("codex") or "codex" in limit_name:
                return bucket

    rate_limits = result.get("rateLimits")
    if isinstance(rate_limits, dict):
        return rate_limits

    return {}


def normalize_window(window: dict | None) -> dict | None:
    if not isinstance(window, dict):
        return None
    used = pick(window, "usedPercent", "used_percent")
    if used is None:
        return None
    try:
        used_float = float(used)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(used_float) or isinstance(used, bool):
        return None
    left = max(0, min(100, round(100 - used_float)))
    return {
        "usedPercent": used_float,
        "leftPercent": left,
        "resetsAt": normalize_time(pick(window, "resetsAt", "resets_at")),
        "windowMinutes": pick(window, "windowDurationMins", "window_minutes"),
    }


def normalize_time(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(value)))
        except (OverflowError, OSError, ValueError):
            return str(value)
    return str(value)


def normalize(bucket: dict) -> dict:
    primary = normalize_window(bucket.get("primary"))
    secondary = normalize_window(bucket.get("secondary"))
    return {
        "ok": bool(primary or secondary),
        "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "codex_app_server",
        "plan": pick(bucket, "planType", "plan_type", "plan"),
        "currentQuotaLeft": primary.get("leftPercent") if primary else None,
        "currentQuotaReset": primary.get("resetsAt") if primary else None,
        "fiveHourLeft": primary.get("leftPercent") if primary else None,
        "sevenDayLeft": secondary.get("leftPercent") if secondary else None,
        "fiveHourReset": primary.get("resetsAt") if primary else None,
        "sevenDayReset": secondary.get("resetsAt") if secondary else None,
    }


def read_quota() -> dict:
    codex = find_codex()
    if not codex:
        raise QuotaError("Codex CLI not found. Install or open ChatGPT, or install the Codex CLI.")

    try:
        proc = subprocess.Popen(
            [codex, "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            env=codex_env(),
            start_new_session=True,
        )
    except OSError as exc:
        raise QuotaError("Could not start Codex CLI.") from exc

    previous_handler = None
    if threading.current_thread() is threading.main_thread():
        previous_handler = signal.getsignal(signal.SIGTERM)
        def cancel(_signum, _frame):
            raise QuotaError("Quota query cancelled.", "cancelled")
        signal.signal(signal.SIGTERM, cancel)
    try:
        if proc.stdin is None or proc.stdout is None:
            raise QuotaError("Codex app-server pipes unavailable.")

        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "clientInfo": CLIENT_INFO,
                    "capabilities": {"experimentalApi": True, "requestAttestation": False},
                },
            },
            {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": None},
        ]

        for message in messages:
            proc.stdin.write((json.dumps(message, separators=(",", ":")) + "\n").encode())
            proc.stdin.flush()

        deadline = time.monotonic() + TIMEOUT_SECONDS
        pending = bytearray()
        total = 0
        os.set_blocking(proc.stdout.fileno(), False)
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while time.monotonic() < deadline:
                if not selector.select(max(0, deadline - time.monotonic())):
                    break
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    raise QuotaError("Quota service closed the connection.")
                total += len(chunk)
                if total > MAX_OUTPUT_BYTES:
                    raise QuotaError("Quota response exceeded the size limit.", "invalid_response")
                pending.extend(chunk)
                while b"\n" in pending:
                    raw, _, rest = pending.partition(b"\n")
                    pending = bytearray(rest)
                    if len(raw) > MAX_LINE_BYTES:
                        raise QuotaError("Quota response line too large.", "invalid_response")
                    try:
                        message = json.loads(raw)
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if not isinstance(message, dict) or message.get("id") != 2:
                        continue
                    if "error" in message:
                        # Classify locally; never return raw RPC errors or log tails.
                        reason = str(message["error"]).lower()
                        code = "authentication" if any(word in reason for word in ("auth", "login", "unauthorized", "401")) else "unavailable"
                        raise QuotaError("Quota query requires authentication." if code == "authentication" else "Quota service unavailable.", code)
                    snapshot = normalize(select_codex_bucket(message.get("result")))
                    if not snapshot["ok"]:
                        raise QuotaError("Quota response contains no valid windows.", "invalid_response")
                    return snapshot
                if len(pending) > MAX_LINE_BYTES:
                    raise QuotaError("Quota response line too large.", "invalid_response")
        raise QuotaError("Codex quota request timed out.", "timeout")
    finally:
        try:
            stop_process(proc)
        finally:
            if previous_handler is not None:
                signal.signal(signal.SIGTERM, previous_handler)
            for pipe in (proc.stdin, proc.stdout):
                if pipe:
                    pipe.close()


def main() -> int:
    try:
        payload = read_quota()
    except Exception as exc:
        payload = {
            "ok": False,
            "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "source": "unavailable",
            "error": str(exc) if isinstance(exc, QuotaError) else "Quota query failed.",
            "errorCode": getattr(exc, "code", "unavailable"),
            "currentQuotaLeft": None,
            "currentQuotaReset": None,
            "fiveHourLeft": None,
            "sevenDayLeft": None,
            "fiveHourReset": None,
            "sevenDayReset": None,
        }

    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
