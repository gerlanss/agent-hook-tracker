"""Local, read-only agent-hook-tracker dashboard. Python 3.10+ standard library."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import re


ASSETS = Path(__file__).resolve().parent
CASES = [f"{i:02d}" for i in range(1, 31)]
MODES = ("real", "synthetic")
SOURCES = {"codex"}
EVENTS = {"PostToolUse", "PostModelRequest", "SessionStart", "SessionEnd", "Stop"}
MAX_LOG_BYTES = 8 * 1024 * 1024
# Collector's write limit; keep the larger read cap so a final line can exceed it.
COLLECTOR_LOG_LIMIT = 2_000_000
MAX_RECORD_BYTES = 2048
MAX_TASKS = 100
MAX_RECENT = 20
OPAQUE_ID = re.compile(r"[A-Fa-f0-9]{8,64}\Z")
TASK_ID = re.compile(r"[a-f0-9]{24}\Z")
TOOL_CATEGORIES = ("shell", "patch", "mcp", "agent", "other")
OUTCOMES = ("success", "error", "unknown")
DURATION_SOURCES = ("reported", "hook_interval")
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)\Z")


def validated(value):
    """Project explicit metadata only; never serve the raw record."""
    if not isinstance(value, dict) or type(value.get("schema")) is not int or value["schema"] != 1:
        return None
    timestamp = value.get("timestamp")
    if not isinstance(timestamp, str) or not TIMESTAMP.fullmatch(timestamp):
        return None
    try:
        when = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if when.utcoffset() != timedelta(0):
            return None
    except (ValueError, OverflowError):
        return None
    source, event, mode, case_id, event_id, status = (
        value.get("source"), value.get("event"), value.get("mode"), value.get("case_id"),
        value.get("event_id"), value.get("status", "accepted")
    )
    if (not isinstance(source, str) or source not in SOURCES
            or not isinstance(event, str) or event not in EVENTS
            or mode not in MODES or (case_id is not None and case_id not in CASES)
            or status not in ("ignored", "accepted")):
        return None
    if event_id is not None and (not isinstance(event_id, str) or not OPAQUE_ID.fullmatch(event_id)):
        return None
    # Case ID is synthetic and phase-specific. Delivery ID only serves in-memory dedupe.
    result = {
        "timestamp": when.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "source": source, "event": event, "mode": mode, "case_id": case_id, "status": status,
        "_delivery_id": event_id,
    }
    if event == "PostToolUse":
        task_id, category, outcome, duration = (value.get("task_id"), value.get("tool_category"),
                                                 value.get("outcome"), value.get("duration_ms"))
        result["task_id"] = task_id if isinstance(task_id, str) and TASK_ID.fullmatch(task_id) else None
        result["tool_category"] = category if category in TOOL_CATEGORIES else None
        result["outcome"] = outcome if outcome in OUTCOMES else "unknown"
        result["duration_ms"] = (duration if type(duration) in (int, float)
                                 and 0 <= duration <= 86400000 and math.isfinite(duration) else None)
        duration_source = value.get("duration_source")
        result["duration_source"] = (duration_source if result["duration_ms"] is not None
                                     and duration_source in DURATION_SOURCES else None)
    return result


def counters():
    return {"events": 0, "successes": 0, "failures": 0, "unknown_outcomes": 0,
            "duration_count": 0, "duration_ms_total": 0, "last_at": None,
            "duration_sources": {"reported": 0, "hook_interval": 0, "unavailable": 0}}


def count_operation(bucket, row):
    bucket["events"] += 1
    field = {"success": "successes", "error": "failures", "unknown": "unknown_outcomes"}
    bucket[field[row["outcome"]]] += 1
    if row["duration_ms"] is not None:
        bucket["duration_count"] += 1
        bucket["duration_ms_total"] += row["duration_ms"]
        bucket["duration_sources"][row["duration_source"] or "unavailable"] += 1
    if bucket["last_at"] is None or row["timestamp"] > bucket["last_at"]:
        bucket["last_at"] = row["timestamp"]


def finish_operations(ops):
    ops.pop("_seen_deliveries")
    all_tasks = list(ops["tasks"].values())
    all_tasks.sort(key=lambda x: (x["last_at"], x["task_id"] or ""), reverse=True)
    ops["task_count"] = len(all_tasks)
    ops["tasks"] = all_tasks[:MAX_TASKS]
    ops["categories"] = [dict(bucket, tool_category=category)
                         for category, bucket in ops["categories"].items()]
    ops["recent"].reverse()  # newest receipt wins equal timestamps
    ops["recent"].sort(key=lambda x: x["timestamp"], reverse=True)
    return ops


def observe_operation(ops, row):
    count_operation(ops["summary"], row)
    category = row["tool_category"]
    count_operation(ops["categories"][category], row)
    key = row["task_id"]
    if key not in ops["tasks"]:
        ops["tasks"][key] = dict(counters(), task_id=key,
                                 categories={k or "unavailable": 0 for k in (*TOOL_CATEGORIES, None)})
    task = ops["tasks"][key]
    count_operation(task, row)
    task["categories"][category or "unavailable"] += 1
    # Controlled test fixtures are validation evidence, not actual tasks.
    ops["recent"].append(row)
    if len(ops["recent"]) > MAX_RECENT:
        oldest = min(range(len(ops["recent"])), key=lambda i: ops["recent"][i]["timestamp"])
        ops["recent"].pop(oldest)


def status_for(log_path: Path, synthetic_path: Path | None = None, session_path: Path | None = None) -> dict:
    states = {}
    for mode in MODES:
        states[mode] = {"total": 0, "post_tool_use": 0, "session_starts": 0,
                        "ignored": 0, "last": None, "case_counts": {n: 0 for n in CASES}}
    operations = {"summary": counters(), "tasks": {}, "recent": [], "duplicate_deliveries": 0,
                  "_seen_deliveries": set(),
                  "validation_events": 0, "categories": {k: counters() for k in (*TOOL_CATEGORIES, None)}}
    payload = {"format": 1, "log_state": "ready", "integrity_issues": 0, "pending_line": False,
               "log_at_limit": False,
               "modes": states, "session": session_status(session_path)}
    inputs = [(log_path, frozenset(MODES), "log_state")]
    if synthetic_path is not None:
        inputs = [(log_path, {"real"}, "log_state"), (synthetic_path, {"synthetic"}, "synthetic_log_state")]
    for path, modes, source_state in inputs:
        source_log, integrity, pending, at_limit = read_records(path, modes, states, operations)
        payload[source_state] = source_log
        if source_state == "log_state":
            payload["log_at_limit"] = at_limit
        payload["integrity_issues"] += integrity
        payload["pending_line"] |= pending
        for mode in modes:
            states[mode].update(log_state=source_log, integrity_issues=integrity, pending_line=pending)
    for s in states.values():
        s["missing"] = [n for n, count in s["case_counts"].items() if count == 0]
        s["duplicate_cases"] = [n for n, count in s["case_counts"].items() if count > 1]
        s["duplicates"] = sum(max(0, count - 1) for count in s["case_counts"].values())
        s["unique"] = len(CASES) - len(s["missing"])
        s["complete"] = (s["log_state"] == "ready" and not s["pending_line"]
                         and s["integrity_issues"] == 0
                         and s["unique"] == len(CASES) and s["duplicates"] == 0)
    payload["operations"] = finish_operations(operations)
    return payload


def read_records(path, modes, states, operations):
    if path.is_symlink():
        return "unavailable", 0, False, False
    try:
        if not path.exists():
            return "missing", 0, False, False
        if not path.is_file():
            return "unavailable", 0, False, False
        with path.open("rb") as handle:
            data = handle.read(MAX_LOG_BYTES + 1)
    except OSError:
        return "unavailable", 0, False, False
    at_limit = len(data) >= COLLECTOR_LOG_LIMIT
    if len(data) > MAX_LOG_BYTES:
        return "too_large", 0, False, at_limit
    pending = bool(data and not data.endswith(b"\n"))
    if pending:
        data = data.rpartition(b"\n")[0]
    integrity = 0
    for line in data.split(b"\n"):
        if not line.strip():
            continue
        row = None
        if len(line) <= MAX_RECORD_BYTES:
            try:
                row = validated(json.loads(line))
            except (ValueError, RecursionError):
                pass
        if row is None or row["mode"] not in modes:
            integrity += 1
            continue
        delivery_id = row.pop("_delivery_id")
        s = states[row["mode"]]
        if row["status"] == "ignored":
            s["ignored"] += 1
            continue
        s["total"] += 1
        s["session_starts"] += row["event"] == "SessionStart"
        s["post_tool_use"] += row["event"] == "PostToolUse"
        if row["event"] == "PostToolUse" and row["case_id"] is not None:
            s["case_counts"][row["case_id"]] += 1
        if row["mode"] == "real" and row["event"] == "PostToolUse":
            if row["case_id"] is None:
                seen = operations["_seen_deliveries"]
                if delivery_id is not None and delivery_id in seen:
                    operations["duplicate_deliveries"] += 1
                else:
                    if delivery_id is not None:
                        seen.add(delivery_id)
                    observe_operation(operations, row)
            else:
                operations["validation_events"] += 1
        if s["last"] is None or row["timestamp"] >= s["last"]["timestamp"]:
            s["last"] = row
    return "ready", integrity, pending, at_limit


def session_status(path):
    if path is None:
        return {"state": "unknown"}
    try:
        if path.is_symlink() or not path.is_file():
            return {"state": "off"}
        with path.open("rb") as stream:
            raw = json.loads(stream.read(4097))
        expires = raw["expires_at"]
        profile = raw["profile"]
        if (not isinstance(expires, str) or not TIMESTAMP.fullmatch(expires)
                or profile not in ("fixture", "metadata")):
            return {"state": "unknown"}
        active = datetime.fromisoformat(expires.replace("Z", "+00:00")) > datetime.now(timezone.utc)
        return {"state": "armed" if active else "expired", "expires_at": expires, "profile": profile}
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return {"state": "unknown"}


def make_server(log_path: Path, port: int, synthetic_path: Path | None = None,
                session_path: Path | None = None) -> ThreadingHTTPServer:
    files = {
        "/": ("index.html", "text/html; charset=UTF-8"),
        "/i18n.js": ("i18n.js", "application/javascript; charset=UTF-8"),
        "/ui.js": ("ui.js", "application/javascript; charset=UTF-8"),
        "/style.css": ("style.css", "text/css; charset=UTF-8"),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass  # local read-only panel needs no access log
        def send_bytes(self, status, mime, body):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                             "style-src 'self'; connect-src 'self'; base-uri 'none'; "
                             "frame-ancestors 'none'; form-action 'none'")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
        def do_GET(self):
            expected = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            if self.server.server_port == 80:
                expected |= {"127.0.0.1", "localhost"}
            if self.headers.get_all("Host") not in [[host] for host in expected]:
                self.send_bytes(403, "text/plain; charset=UTF-8", b"A loopback Host header is required.")
                return
            if self.path == "/api/status":
                body = json.dumps(status_for(log_path, synthetic_path, session_path), separators=(",", ":")).encode("utf-8")
                self.send_bytes(200, "application/json; charset=UTF-8", body)
            elif self.path in files:
                fn, mime = files[self.path]
                self.send_bytes(200, mime, (ASSETS / fn).read_bytes())
            else:
                self.send_bytes(404, "text/plain; charset=UTF-8", b"Route not found.")

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path.cwd(),
                        help="Local project containing .hook-tracker (default: current directory).")
    parser.add_argument("--log", type=Path, help="Override the local metadata JSONL file.")
    parser.add_argument("--synthetic-log", type=Path, help="Separate synthetic event file.")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    state = args.project.resolve() / ".hook-tracker"
    if args.log is None and (state.is_symlink() or state.resolve().parent != args.project.resolve()):
        parser.error("the metadata directory points outside the project")
    log = args.log or state / "events.jsonl"
    sibling = log.with_name("synthetic.jsonl")
    synthetic = args.synthetic_log or (sibling if args.log is None or (log.name == "events.jsonl" and sibling.is_file()) else None)
    session = state / "session.json" if args.log is None else None
    with make_server(log, args.port, synthetic, session) as server:
        print(f"Local dashboard: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
