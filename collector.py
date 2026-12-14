"""Opt-in local collector for Codex project hooks. Standard library only."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import shlex
import sqlite3
import sys
import time

STATE = ".hook-tracker"
MAX_INPUT = 262144
MAX_LOG = 2_000_000
MANAGED_LABEL = "Agent Hook Tracker (projeto gerenciado v1)"
FIXTURE_IDS = {f"{i:02}" for i in range(1, 31)}
EVENTS = {"PostToolUse", "SessionStart"}
FIXTURE = re.compile(
    r"""\s*(Get-Content|Test-Path|Get-FileHash)\s+-LiteralPath\s+(?:['"])?(?:\.[\\/])?event-(\d\d)\.txt(?:['"])?\s*""", re.I
)
WRAPPED = re.compile(r"""\s*['"]?[A-Za-z]:[^"'\r\n]*[\\/]pwsh\.exe['"]?\s+(-NoProfile\s+)?-Command\s+(['"])([^\r\n]*)\2\s*""", re.I)

def now():
    return datetime.now(timezone.utc)

def iso(t=None):
    return (t or now()).isoformat(timespec="seconds").replace("+00:00", "Z")

def record_dir(root, create=False):
    dest = root / STATE
    if dest.is_symlink() or dest.resolve().parent != root:
        raise ValueError("Diretório de dados fora do projeto.")
    if create:
        dest.mkdir(mode=0o700, exist_ok=True)
    return dest

def file_in(folder, name):
    path = folder / name
    if path.is_symlink() or path.resolve().parent != folder.resolve():
        raise ValueError("Arquivo de dados fora da pasta autorizada.")
    return path

def load(path):
    try:
        with path.open("rb") as f:
            content = f.read(4097)
        if len(content) > 4096:
            return {}
        data = json.loads(content)
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}

def expires(config):
    try:
        return datetime.fromisoformat(config["expires_at"])
    except (KeyError, TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)

def active(config):
    try:
        return config.get("profile") in ("fixture", "metadata") and expires(config) > now()
    except TypeError:
        return False

def fixture_id(raw):
    args = raw.get("tool_input")
    cmd = args.get("command") if isinstance(args, dict) else None
    if not isinstance(cmd, str) or len(cmd) > 2500:
        return None
    outer = WRAPPED.fullmatch(cmd)
    cmd = outer.group(3) if outer else cmd
    match = FIXTURE.fullmatch(cmd)
    if not match or match[2] not in FIXTURE_IDS:
        return None
    i = int(match[2])
    expected = "get-content" if i <= 24 else "test-path" if i <= 27 else "get-filehash"
    return match[2] if match[1].lower() == expected else None

def opaque(key, group, *parts):
    material = json.dumps([group, *parts], ensure_ascii=True, separators=(",", ":")).encode()
    return hmac.new(key, material, hashlib.sha256).hexdigest()[:24]


def category(raw):
    tool = raw.get("tool_name")
    name = tool.lower() if isinstance(tool, str) and len(tool) <= 150 else ""
    if name in {"bash", "shell", "shell_command", "exec_command", "powershell", "pwsh"}:
        return "shell"
    if name in {"apply_patch", "edit", "write"}:
        return "patch"
    if name.startswith("mcp__"):
        return "mcp"
    if name in {"agent", "spawn_agent", "send_input", "wait_agent", "close_agent"}:
        return "agent"
    return "other"


def observed_outcome(raw):
    # Codex does not guarantee these fields; absence is not success. Never parse stdout.
    candidates = [raw]
    response = raw.get("tool_response")
    if isinstance(response, dict):
        candidates.append(response)
    evidence = set()
    for source in candidates:
        for field in ("exit_code", "exitCode"):
            value = source.get(field)
            if type(value) is int:
                evidence.add("success" if value == 0 else "error")
        if source.get("is_error") is True or source.get("isError") is True:
            evidence.add("error")
        elif source.get("is_error") is False or source.get("isError") is False:
            evidence.add("success")
        status_value = source.get("status")
        if isinstance(status_value, str) and status_value in {"error", "failed", "failure", "timed_out"}:
            evidence.add("error")
        elif status_value in ("success", "succeeded"):
            evidence.add("success")
    return next(iter(evidence)) if len(evidence) == 1 else "unknown"


def observed_duration(raw):
    for field in ("duration_ms", "durationMs"):
        value = raw.get(field)
        if type(value) in (int, float) and 0 <= value <= 86_400_000 and math.isfinite(value):
            return round(value, 2)
    return None


def timing_stamp(data, key, before):
    """Measure the pre/post interval, which may include approval and queue time."""
    if not key:
        return None
    stamp = time.monotonic_ns()
    path = file_in(data, "timing.sqlite3")
    interval_limit = 8 * 60 * 60 * 1_000_000_000
    try:
        with sqlite3.connect(path, timeout=0.4) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS pending (id TEXT PRIMARY KEY, t INTEGER NOT NULL)")
            if before:
                conn.execute("DELETE FROM pending WHERE t < ? OR t > ?", (stamp - interval_limit, stamp))
                conn.execute("INSERT OR IGNORE INTO pending SELECT ?,? WHERE (SELECT count(*) FROM pending)<2000", (key, stamp))
                return None
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT t FROM pending WHERE id=?", (key,)).fetchone()
            if row:
                conn.execute("DELETE FROM pending WHERE id=?", (key,))
    except (OSError, sqlite3.Error):
        return None
    if row and 0 <= stamp - row[0] <= interval_limit:
        return round((stamp - row[0]) / 1_000_000, 2)
    return None


def normalize(raw, mode, profile, key=None):
    if not isinstance(raw, dict) or raw.get("hook_event_name") not in EVENTS:
        return None
    event = raw["hook_event_name"]
    case = fixture_id(raw) if event == "PostToolUse" and profile == "fixture" else None
    allowed = event == "SessionStart" or profile == "metadata" or case is not None
    call = raw.get("tool_use_id")
    turn = raw.get("turn_id")
    call_known = all(isinstance(s, str) and 1 <= len(s) <= 180 for s in (call, turn))
    identity = opaque(key, "event", turn, call) if call_known and key else secrets.token_hex(12)
    row = {"schema": 1, "timestamp": iso(), "source": "codex", "event": event,
           "mode": mode, "case_id": case, "event_id": identity,
           "status": "accepted" if allowed else "ignored"}
    if event == "PostToolUse" and profile == "metadata" and allowed:
        row.update(tool_category=category(raw), outcome=observed_outcome(raw))
        if key and isinstance(turn, str) and 1 <= len(turn) <= 180:
            row["task_id"] = opaque(key, "task", turn)
        duration = observed_duration(raw)
        if duration is not None:
            row["duration_ms"] = duration
            row["duration_source"] = "reported"
    return row

def append(path, row):
    data = (json.dumps(row, ensure_ascii=True, separators=(",", ":")) + "\n").encode()
    flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if os.fstat(fd).st_size >= MAX_LOG:
            return False
        return os.write(fd, data) == len(data)
    finally:
        os.close(fd)

def inside(project, src):
    try:
        if not isinstance(src, str) or not Path(src).is_absolute():
            return False
        return Path(src).resolve().is_relative_to(project)
    except (OSError, ValueError):
        return False

def on_hook(root):
    data = record_dir(root)
    conf = load(file_in(data, "session.json"))
    if not active(conf):
        return
    content = sys.stdin.buffer.read(MAX_INPUT + 1)
    if len(content) > MAX_INPUT:
        return
    try:
        raw = json.loads(content)
        if not isinstance(raw, dict) or not inside(root, raw.get("cwd")):
            return
        seed = conf.get("seed", "")
        key = bytes.fromhex(seed) if isinstance(seed, str) and re.fullmatch(r"[0-9a-f]{64}", seed) else None
        turn, call = raw.get("turn_id"), raw.get("tool_use_id")
        usable = all(isinstance(s, str) and 1 <= len(s) <= 180 for s in (turn, call))
        timing_key = opaque(key, "event", turn, call) if key and usable else None
        if raw.get("hook_event_name") == "PreToolUse":
            if conf["profile"] == "metadata":
                timing_stamp(data, timing_key, before=True)
            return
        row = normalize(raw, "real", conf["profile"], key)
        if row:
            if conf["profile"] == "metadata" and row["event"] == "PostToolUse":
                measured = timing_stamp(data, timing_key, before=False)
                if measured is not None and "duration_ms" not in row:
                    row["duration_ms"] = measured
                    row["duration_source"] = "hook_interval"
            append(file_in(data, "events.jsonl"), row)
    except (ValueError, OSError, TypeError, RecursionError):
        pass

def pc_command(root, script):
    parts = [str(Path(sys.executable).resolve()), str(script.resolve()), "hook", "--project", str(root)]
    if os.name != "nt":
        return shlex.join(parts)
    if all(re.fullmatch(r"[A-Za-z0-9._:\\\/-]+", x) for x in parts):
        return " ".join(parts)
    # Use the PowerShell call operator for paths with spaces. Do not use cmd.exe escaping.
    def ps(x):
        return "'" + x.replace("'", "''") + "'"
    return "& " + " ".join(ps(x) for x in parts)

def config_for(root):
    command = pc_command(root, Path(__file__))
    hook = {"type": "command", "command": command, "timeout": 10, "statusMessage": MANAGED_LABEL}
    return {"description": "Agent Hook Tracker | opt-in project metadata only", "hooks": {
        "SessionStart": [{"hooks": [hook]}],
        "PreToolUse": [{"hooks": [hook]}],
        "PostToolUse": [{"hooks": [hook]}],
    }}

def init(root, fixture=False):
    codex = root / ".codex"
    if codex.is_symlink() or codex.resolve().parent != root:
        raise ValueError("Pasta de hooks fora do projeto.")
    codex.mkdir(mode=0o700, exist_ok=True)
    p = file_in(codex, "hooks.json")
    desired = config_for(root)
    if p.exists() and load(p) != desired:
        raise ValueError("Já existe outro hooks.json. Preserve-o e use um projeto de teste próprio.")
    if not p.exists():
        with p.open("x", encoding="utf-8") as f:
            json.dump(desired, f, indent=2)
            f.write("\n")
    data = record_dir(root, True)
    if fixture:
        for id in sorted(FIXTURE_IDS):
            fixture_file = file_in(root, f"event-{id}.txt")
            if not fixture_file.exists():
                with fixture_file.open("x", encoding="utf-8") as f:
                    f.write(f"Evento fictício {id}\n")
    return data

def set_session(root, profile, minutes):
    data = record_dir(root, True)
    target = file_in(data, "session.json")
    obj = {"profile": profile, "expires_at": iso(now() + timedelta(minutes=minutes)), "seed": secrets.token_hex(32)}
    tmp = file_in(data, ".session-" + secrets.token_hex(6))
    with tmp.open("x", encoding="utf-8") as f:
        json.dump(obj, f)
    os.replace(tmp, target)
    return obj

def tail(path):
    try:
        with path.open("rb") as f:
            data = f.read(MAX_LOG + 2000)
    except FileNotFoundError:
        return []
    rows = []
    for line in data.splitlines():
        try:
            v = json.loads(line)
        except ValueError:
            continue
        if isinstance(v, dict) and v.get("schema") == 1 and v.get("source") == "codex":
            rows.append(v)
    return rows

def status(root):
    data = record_dir(root)
    conf = load(file_in(data, "session.json"))
    configured = False
    codex = root / ".codex"
    if (codex.is_dir() and not codex.is_symlink()):
        path = file_in(codex, "hooks.json")
        try:
            with path.open("rb") as f:
                contents = f.read(1_048_577)
            available = json.loads(contents) if len(contents) <= 1_048_576 else {}
            have = available.get("hooks") if isinstance(available, dict) else None
        except (ValueError, OSError):
            have = None
        expected = config_for(root)["hooks"]
        configured = isinstance(have, dict) and all(isinstance(have.get(event), list) and wanted[0] in have[event]
                                                     for event, wanted in expected.items())
    real = tail(file_in(data, "events.jsonl"))
    synthetic = tail(file_in(data, "synthetic.jsonl"))
    receipt = [r for r in real if r.get("mode") == "real" and r.get("event") == "PostToolUse"]
    counts = Counter(r["case_id"] for r in receipt if isinstance(r.get("case_id"), str) and r["case_id"] in FIXTURE_IDS and r.get("status") == "accepted")
    log = file_in(data, "events.jsonl")
    return {"configured": configured, "enabled": active(conf),
            "expires_at": iso(expires(conf)) if active(conf) else None,
            "real_received": len(receipt), "real_accepted": sum(r.get("status") == "accepted" for r in receipt),
            "real_session_starts": sum(r.get("mode") == "real" and r.get("event") == "SessionStart" for r in real),
            "synthetic": sum(r.get("mode") == "synthetic" for r in synthetic), "unique_cases": len(counts),
            "log_at_limit": log.is_file() and log.stat().st_size >= MAX_LOG,
            "missing": sorted(FIXTURE_IDS - set(counts)),
            "duplicate_cases": sorted(k for k, v in counts.items() if v > 1)}

def simulate(root):
    data = record_dir(root, True)
    p = file_in(data, "synthetic.jsonl")
    for id in sorted(FIXTURE_IDS):
        i = int(id)
        cmd = "Get-Content" if i <= 24 else "Test-Path" if i <= 27 else "Get-FileHash"
        raw = {"hook_event_name": "PostToolUse", "tool_input": {"command": f"{cmd} -LiteralPath event-{id}.txt"}}
        append(p, normalize(raw, "synthetic", "fixture"))


def archive(root):
    data = record_dir(root)
    if active(load(file_in(data, "session.json"))):
        raise ValueError("Desative a captura antes de arquivar.")
    source = file_in(data, "events.jsonl")
    if not source.is_file():
        return None
    name = "events-" + now().strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(4) + ".jsonl"
    destination = file_in(data, name)
    source.rename(destination)
    return name

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "enable", "disable", "hook", "status", "demo", "archive"])
    parser.add_argument("--project", default=".")
    parser.add_argument("--fixture", action="store_true")
    parser.add_argument("--minutes", type=int, choices=range(1, 481), default=20, metavar="1-480")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    root = Path(args.project).resolve(strict=True)
    if not root.is_dir():
        parser.error("Projeto inválido.")
    try:
        if args.action == "hook":
            on_hook(root)
            return
        if args.action == "init":
            init(root, args.fixture)
        if args.action == "enable":
            if not status(root)["configured"]:
                raise ValueError("Configure este projeto primeiro; não altere hooks globais.")
            set_session(root, "fixture" if args.fixture else "metadata", args.minutes)
        if args.action == "disable":
            p = file_in(record_dir(root), "session.json")
            p.unlink(missing_ok=True)
        if args.action == "demo":
            simulate(root)
        state = status(root)
        if args.action == "archive":
            state["archived"] = archive(root)
            state.update(status(root))
        print(json.dumps(state, ensure_ascii=False, indent=None if args.json else 2))
    except (OSError, ValueError) as exc:
        if args.action != "hook":
            parser.exit(2, "Tracker: " + str(exc) + "\n")

if __name__ == "__main__":
    main()
