import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import collector as c

SCRIPT = Path(c.__file__).resolve()

class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def payload(self, i=1, cwd=None, cmd=None, **extra):
        kind = "Get-Content" if i <= 24 else "Test-Path" if i <= 27 else "Get-FileHash"
        return dict(hook_event_name="PostToolUse", cwd=str(cwd or self.root),
                    tool_input={"command": cmd or f"{kind} -LiteralPath event-{i:02}.txt"},
                    tool_response="PRIVATE OUTPUT", transcript_path="PRIVATE PATH", **extra)

    def run_hook(self, payload):
        r = subprocess.run([sys.executable, str(SCRIPT), "hook", "--project", str(self.root)],
                           input=json.dumps(payload), text=True, capture_output=True, check=True)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "")

    def test_opt_in_then_off(self):
        c.init(self.root, True)
        self.run_hook(self.payload())
        self.assertEqual(c.status(self.root)["real_received"], 0)
        c.set_session(self.root, "fixture", 10)
        self.run_hook(self.payload())
        (self.root / c.STATE / "session.json").unlink()
        self.run_hook(self.payload(i=2))
        self.assertEqual(c.status(self.root)["unique_cases"], 1)

    def test_30_and_duplicates(self):
        c.init(self.root, True)
        c.set_session(self.root, "fixture", 10)
        for i in range(1, 31):
            self.run_hook(self.payload(i))
        state = c.status(self.root)
        self.assertEqual(state["unique_cases"], 30)
        self.assertEqual(state["missing"], [])
        self.assertEqual(state["duplicate_cases"], [])
        self.run_hook(self.payload(30))
        self.assertEqual(c.status(self.root)["duplicate_cases"], ["30"])

    def test_wrapper_and_no_raw(self):
        c.init(self.root)
        c.set_session(self.root, "fixture", 10)
        cmd = r'''"C:\Program Files\Runtime\pwsh.exe" -NoProfile -Command 'Get-Content -LiteralPath event-01.txt' '''
        self.run_hook(self.payload(cmd=cmd, turn_id="PRIVATE TURN", tool_use_id="PRIVATE ID"))
        file = self.root / c.STATE / "events.jsonl"
        data = file.read_text()
        for forbidden in ("PRIVATE", "Get-Content", "Runtime"):
            self.assertNotIn(forbidden, data)
        row = json.loads(data)
        self.assertEqual(row["case_id"], "01")
        self.assertEqual(set(row), {"schema", "timestamp", "source", "event", "mode", "case_id", "event_id", "status"})

    def test_synthetic_is_not_real(self):
        c.init(self.root)
        c.simulate(self.root)
        got = c.status(self.root)
        self.assertEqual(got["real_received"], 0)
        self.assertEqual(got["synthetic"], 30)
        self.assertEqual(len(got["missing"]), 30)

    def test_reject_wrong_command_without_storing_it(self):
        c.init(self.root)
        c.set_session(self.root, "fixture", 10)
        self.run_hook(self.payload(cmd="Get-Content -LiteralPath event-01.txt; Get-Date"))
        self.run_hook(self.payload(cmd="Test-Path -LiteralPath event-01.txt"))
        self.run_hook(self.payload(cwd=self.root.parent))
        got = c.status(self.root)
        self.assertEqual(got["real_accepted"], 0)
        self.assertEqual(got["real_received"], 2)

    def test_session_start_distinct(self):
        c.init(self.root)
        c.set_session(self.root, "fixture", 10)
        self.run_hook({"hook_event_name":"SessionStart", "cwd":str(self.root)})
        self.assertEqual(c.status(self.root)["real_session_starts"], 1)
        self.assertEqual(c.status(self.root)["real_received"], 0)

    def test_preserves_existing_hook_config(self):
        d = self.root / ".codex"
        d.mkdir()
        p = d / "hooks.json"
        p.write_text('{"hooks":{}}')
        with self.assertRaises(ValueError):
            c.init(self.root)
        self.assertEqual(p.read_text(), '{"hooks":{}}')

    def test_metadata_groups_only_current_capture_without_raw(self):
        c.init(self.root)
        c.set_session(self.root, "metadata", 10)
        first = self.payload(turn_id="PRIVATE TURN", tool_use_id="PRIVATE CALL 1", tool_name="mcp__private_finance", duration_ms=125.5)
        second = self.payload(turn_id="PRIVATE TURN", tool_use_id="PRIVATE CALL 2", tool_name="Bash")
        first["tool_response"] = {"exit_code": 0, "content": "PRIVATE OUTPUT"}
        second["tool_response"] = {"is_error": True, "content": "PRIVATE ERROR"}
        self.run_hook(first)
        self.run_hook(second)
        path = self.root / c.STATE / "events.jsonl"
        data = path.read_text()
        self.assertNotIn("PRIVATE", data)
        self.assertNotIn("finance", data)
        self.assertNotIn("Get-Content", data)
        a, b = map(json.loads, data.splitlines())
        self.assertEqual(a["task_id"], b["task_id"])
        self.assertNotEqual(a["event_id"], b["event_id"])
        self.assertEqual((a["tool_category"], b["tool_category"]), ("mcp", "shell"))
        self.assertEqual((a["outcome"], b["outcome"]), ("success", "error"))
        self.assertEqual(a["duration_ms"], 125.5)
        self.assertEqual(a["duration_source"], "reported")
        self.assertNotIn("duration_ms", b)
        self.assertEqual(c.status(self.root)["unique_cases"], 0)
        c.set_session(self.root, "metadata", 10)
        self.run_hook(first)
        self.assertNotEqual(c.tail(path)[-1]["task_id"], a["task_id"])

    def test_never_guess_timing_or_outcome(self):
        payload = self.payload(tool_name="INTERNAL TOOL NAME", duration_ms=-1)
        payload["tool_response"] = "exit code 0; do not parse stdout"
        row = c.normalize(payload, "real", "metadata", b"test")
        self.assertEqual((row["tool_category"], row["outcome"]), ("other", "unknown"))
        self.assertNotIn("duration_ms", row)
        self.assertNotIn("task_id", row)
        payload.update(exit_code=0, tool_response={"isError": True}, duration_ms=True)
        row = c.normalize(payload, "real", "metadata", b"test")
        self.assertEqual(row["outcome"], "unknown")
        self.assertNotIn("duration_ms", row)

    def test_status_under_unrelated_hooks_and_large_config(self):
        c.init(self.root)
        p = self.root / ".codex" / "hooks.json"
        data = json.loads(p.read_text())
        data["description"] = "x" * 6000
        data["hooks"]["PostToolUse"].append({"matcher":"Bash","hooks":[{"type":"command","command": "echo extra"}]})
        p.write_text(json.dumps(data))
        self.assertTrue(c.status(self.root)["configured"])

    def test_archive_never_deletes_active_capture(self):
        c.init(self.root)
        c.set_session(self.root, "metadata", 10)
        self.run_hook(self.payload(tool_name="Bash"))
        with self.assertRaises(ValueError):
            c.archive(self.root)
        (self.root / c.STATE / "session.json").unlink()
        name = c.archive(self.root)
        self.assertIsNotNone(name)
        self.assertEqual(c.status(self.root)["real_received"], 0)
        self.assertEqual(len(c.tail(self.root / c.STATE / name)), 1)

    def test_pairing_only_measures_matching_real_pre_post_ids(self):
        c.init(self.root)
        c.set_session(self.root, "metadata", 10)
        after = self.payload(turn_id="PRIVATE TURN", tool_use_id="PRIVATE CALL", tool_name="Bash")
        before = dict(after, hook_event_name="PreToolUse")
        self.run_hook(before)
        self.assertEqual(c.status(self.root)["real_received"], 0)
        self.run_hook(dict(after, tool_use_id="OTHER CALL"))
        self.run_hook(after)
        self.run_hook(after)
        first, matched, repeated = c.tail(self.root / c.STATE / "events.jsonl")
        self.assertNotIn("duration_ms", first)
        self.assertGreaterEqual(matched["duration_ms"], 0)
        self.assertEqual(matched["duration_source"], "hook_interval")
        self.assertNotIn("duration_ms", repeated)
        self.assertEqual(matched["event_id"], repeated["event_id"])
        self.assertNotIn(b"PRIVATE CALL", (self.root / c.STATE / "timing.sqlite3").read_bytes())

    def test_windows_exact_launch_form(self):
        actual = c.os.name
        class FakePath:
            def __init__(self, *a): pass
            def resolve(self): return self
            def __str__(self): return r"C:\Users\Gerlan\python.exe"
        with patch.object(c.os, "name", "nt"), patch.object(c, "Path", FakePath):
            self.assertNotIn("'", c.pc_command(FakePath(), FakePath()))
        self.assertEqual(c.os.name, actual)

if __name__ == "__main__":
    unittest.main()
