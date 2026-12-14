from datetime import datetime, timezone
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import dashboard


def row(case, mode="real", timestamp="2026-12-14T15:01:05Z", **extra):
    return {"schema": 1, "timestamp": timestamp, "source": "codex", "event": "PostToolUse",
            "mode": mode, "case_id": case, **extra}


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "proof.jsonl"

    def add(self, *rows):
        with self.path.open("ab") as f:
            for r in rows:
                f.write(json.dumps(r).encode() + b"\n")

    def test_missing_is_not_inactive(self):
        s = dashboard.status_for(self.path)
        self.assertEqual(s["log_state"], "missing")
        self.assertFalse(s["modes"]["real"]["complete"])
        self.assertEqual(s["modes"]["real"]["missing"], dashboard.CASES)

    def test_real_vs_synthetic_and_missing_duplicates(self):
        self.add(row("01"), row("01"), row("02", "synthetic"),
                 row("03", status="ignored"), row("04", mode="real", event="Stop"))
        s = dashboard.status_for(self.path)["modes"]
        self.assertEqual(s["real"]["total"], 3)
        self.assertEqual(s["real"]["ignored"], 1)
        self.assertEqual(s["real"]["unique"], 1)
        self.assertEqual(s["real"]["duplicates"], 1)
        self.assertEqual(s["real"]["duplicate_cases"], ["01"])
        self.assertIn("02", s["real"]["missing"])
        self.assertNotIn("02", s["synthetic"]["missing"])

    def test_bad_or_partial_rows_never_count(self):
        self.add(row("31"), row("08", timestamp="2026-13-30T14:01:05Z"))
        with self.path.open("ab") as f:
            f.write(b'{"schema":1,"unclosed":')
        s = dashboard.status_for(self.path)
        self.assertEqual(s["integrity_issues"], 2)
        self.assertTrue(s["pending_line"])
        self.assertEqual(s["modes"]["real"]["total"], 0)

    def test_30_complete_until_duplicate(self):
        self.add(*[row(c) for c in dashboard.CASES])
        real = dashboard.status_for(self.path)["modes"]["real"]
        self.assertTrue(real["complete"])
        self.assertEqual(real["unique"], 30)
        self.add(row("30"))
        self.assertFalse(dashboard.status_for(self.path)["modes"]["real"]["complete"])

    def test_last_datetime_and_whitelist(self):
        self.add(row("07", prompt="SECRET-RAW-PROMPT", tool_response="SECRET-RAW-OUTPUT",
                     event_id="acefb00c", timestamp="2026-12-14T15:02:11.251+00:00"),
                 row("04", timestamp="2026-12-14T15:01:59Z"))
        s = dashboard.status_for(self.path)
        self.assertNotIn("SECRET", json.dumps(s))
        self.assertNotIn("acefb00c", json.dumps(s))
        self.assertEqual(s["modes"]["real"]["last"]["case_id"], "07")
        self.assertEqual(s["modes"]["real"]["last"]["timestamp"], "2026-12-14T15:02:11.251000Z")

    def test_large_log_fails_without_false_counts(self):
        self.add(row("01"))
        with patch.object(dashboard, "MAX_LOG_BYTES", 4):
            s = dashboard.status_for(self.path)
        self.assertEqual(s["log_state"], "too_large")
        self.assertEqual(s["modes"]["real"]["total"], 0)

    def test_unavailable_read(self):
        self.path.mkdir()
        self.assertEqual(dashboard.status_for(self.path)["log_state"], "unavailable")

    def test_split_logs_and_session_start(self):
        other = Path(self.tmp.name) / "synthetic.jsonl"
        session = Path(self.tmp.name) / "session.json"
        session.write_text('{"expires_at":"2099-12-14T15:01:05Z","profile":"fixture","private":"DO NOT SHARE"}')
        self.add(row(None, event="SessionStart"))
        other.write_text("".join(json.dumps(row(c, mode="synthetic")) + "\n" for c in dashboard.CASES))
        s = dashboard.status_for(self.path, other, session)
        self.assertEqual(s["session"]["state"], "armed")
        self.assertNotIn("DO NOT SHARE", json.dumps(s))
        self.assertEqual(s["modes"]["real"]["session_starts"], 1)
        self.assertEqual(s["modes"]["real"]["post_tool_use"], 0)
        self.assertTrue(s["modes"]["synthetic"]["complete"])
        self.assertFalse(s["modes"]["real"]["complete"])

    def test_operational_totals_use_only_explicit_outcomes_and_durations(self):
        task = "a" * 24
        self.add(row(None, task_id=task, tool_category="shell", outcome="error", duration_ms=806, duration_source="hook_interval"),
                 row(None, task_id=task, tool_category="patch", outcome="success", duration_ms=0, duration_source="reported"),
                 row(None, task_id=task, tool_category="patch"),
                 row(None, duration_ms=1750.5),
                 row("01", task_id=task, tool_category="shell", outcome="success", duration_ms=20),
                 row(None, mode="synthetic", outcome="success", duration_ms=20),
                 row(None, status="ignored", outcome="error", duration_ms=20))
        ops = dashboard.status_for(self.path)["operations"]
        s = ops["summary"]
        self.assertEqual((s["events"], s["successes"], s["failures"], s["unknown_outcomes"]), (4, 1, 1, 2))
        self.assertEqual((s["duration_count"], s["duration_ms_total"]), (3, 2556.5))
        self.assertEqual(s["duration_sources"], {"reported": 1, "hook_interval": 1, "unavailable": 1})
        self.assertEqual(ops["validation_events"], 1)
        tasks = {group["task_id"]: group for group in ops["tasks"]}
        self.assertEqual(tasks[task]["events"], 3)
        self.assertEqual(tasks[task]["categories"]["patch"], 2)
        self.assertEqual(tasks[None]["events"], 1)
        groups = {group["tool_category"]: group for group in ops["categories"]}
        self.assertEqual(groups["shell"]["failures"], 1)
        self.assertEqual((groups[None]["duration_count"], groups[None]["duration_ms_total"]), (1, 1750.5))

    def test_untrusted_operational_fields_do_not_leave_log_reader(self):
        self.add(row(None, task_id="<script>private-id</script>", tool_category="private-category",
                     outcome="private-outcome", duration_ms=True),
                 row(None, duration_ms=86400001, duration_source="reported"),
                 row(None, duration_ms=-1),
                 row(None, duration_ms=float("nan")))
        s = dashboard.status_for(self.path)
        ops = s["operations"]
        self.assertEqual(ops["summary"]["unknown_outcomes"], 4)
        self.assertEqual(ops["summary"]["duration_count"], 0)
        self.assertEqual(ops["tasks"][0]["task_id"], None)
        self.assertNotIn("private-", json.dumps(s))

    def test_collector_limit_does_not_prevent_reading_existing_events(self):
        self.add(row(None, outcome="error"))
        with patch.object(dashboard, "COLLECTOR_LOG_LIMIT", 20):
            s = dashboard.status_for(self.path)
        self.assertTrue(s["log_at_limit"])
        self.assertEqual(s["log_state"], "ready")
        self.assertEqual(s["operations"]["summary"]["failures"], 1)

    def test_dedupes_only_identified_operational_deliveries(self):
        same = "ab12" * 6
        task = "a" * 24
        item = row(None, event_id=same, task_id=task, tool_category="patch",
                   outcome="error", duration_ms=80)
        self.add(item, item, row("03", event_id=same), row("03", event_id=same),
                 row(None, task_id=task, tool_category="patch"),
                 row(None, task_id=task, tool_category="patch"))
        s = dashboard.status_for(self.path)
        ops = s["operations"]
        self.assertEqual(ops["duplicate_deliveries"], 1)
        self.assertEqual(ops["summary"]["events"], 3)
        self.assertEqual(ops["summary"]["failures"], 1)
        self.assertEqual(ops["summary"]["duration_ms_total"], 80)
        self.assertEqual(s["modes"]["real"]["duplicates"], 1)
        self.assertEqual(ops["validation_events"], 2)
        self.assertNotIn(same, json.dumps(s))

    def test_recent_and_task_limits_do_not_truncate_global_totals(self):
        n = 101
        self.add(*[row(None, task_id=f"{i:024x}", tool_category="agent") for i in range(n)])
        s = dashboard.status_for(self.path)["operations"]
        self.assertEqual(s["summary"]["events"], n)
        self.assertEqual(s["task_count"], n)
        self.assertEqual(len(s["tasks"]), dashboard.MAX_TASKS)
        self.assertEqual(len(s["recent"]), dashboard.MAX_RECENT)


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = Path(self.tmp.name) / "proof.jsonl"
        path.write_text(json.dumps(row("01", tool_response="<script>do-not-serve</script>")) + "\n")
        self.server = dashboard.make_server(path, 0)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, url, *, method="GET", host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=2)
        try:
            conn.request(method, url, headers={} if host is None else {"Host": host})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def test_local_only_and_assets(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        code, headers, body = self.request("/")
        self.assertEqual(code, 200)
        page = body.decode()
        self.assertIn("Chamadas de ferramenta", page)
        self.assertNotIn("30 casos", page)
        self.assertNotIn("Eventos sintéticos", page)
        self.assertNotIn("Testar agora", page)
        self.assertIn("Chamadas de ferramenta", body.decode())
        self.assertIn("Chamadas por tarefa", body.decode())
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        for asset in ("/ui.js", "/style.css"):
            self.assertEqual(self.request(asset)[0], 200)

    def test_json_no_raw_and_no_writes(self):
        code, headers, body = self.request("/api/status")
        self.assertEqual(code, 200)
        self.assertNotIn(b"do-not-serve", body)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(json.loads(body)["modes"]["real"]["unique"], 1)
        self.assertEqual(self.request("/api/status", method="POST")[0], 501)

    def test_rejects_untrusted_host_and_paths(self):
        self.assertEqual(self.request("/api/status", host="evil.test")[0], 403)
        self.assertEqual(self.request("/api/status?log=/etc/passwd")[0], 404)
        self.assertEqual(self.request("/../proof.jsonl")[0], 404)


if __name__ == "__main__":
    unittest.main()
