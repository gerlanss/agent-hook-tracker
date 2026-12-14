"""Testes do agent-hook-tracker com eventos sintéticos.

Roda o hook de verdade (subprocesso) sobre eventos sintéticos — edit de
arquivo, leitura, comando que falhou, chamada com tokens informados e com
texto para estimar, evento inválido — e verifica os totais do resumo.
Usa diretório temporário; não toca em data/events.jsonl.
"""

import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from tracker import read_events, summarize  # noqa: E402


def run_hook(event_text, env):
    return subprocess.run(
        [sys.executable, str(HERE / "hook.py")],
        input=event_text, capture_output=True, text=True, env=env, cwd=HERE,
    )


class TestHookTracker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "events.jsonl"
        self.env = dict(os.environ, HOOK_TRACKER_LOG=str(self.log))

    def tearDown(self):
        self.tmp.cleanup()

    def test_synthetic_events_and_summary(self):
        # 1) edit de arquivo com tokens informados (gpt-5, US$ 5 / 1M)
        r = run_hook(json.dumps({
            "event_type": "tool_call", "agent": "codex", "tool": "edit",
            "model": "gpt-5", "files": ["src/app.py"], "tokens_estimated": 1000,
        }), self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        # 2) leitura, texto de 40 chars -> ceil(40/4) = 10 tokens
        r = run_hook(json.dumps({
            "event_type": "tool_call", "agent": "codex", "tool": "read",
            "model": "gpt-5", "files": ["src/app.py"],
            "input_text": "x" * 40,
        }), self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        # 3) segundo edit no mesmo arquivo, outro agente/modelo
        r = run_hook(json.dumps({
            "event_type": "tool_call", "agent": "claude", "tool": "edit",
            "model": "claude-sonnet-4", "files": ["src/app.py", "README.md"],
            "tokens_estimated": 2000,
        }), self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        # 4) comando que falhou, sem tokens
        r = run_hook(json.dumps({
            "event_type": "command", "agent": "codex", "tool": "bash",
            "model": "gpt-5", "error": "exit code 1: pytest falhou",
        }), self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        # 5) evento inválido (JSON quebrado) -> registrado como invalid_event
        r = run_hook("{isto nao e json", self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        recorded = json.loads(r.stdout)
        self.assertEqual(recorded["event_type"], "invalid_event")
        self.assertIn("error", recorded)

        events, skipped = read_events(self.log)
        self.assertEqual(len(events), 5)
        self.assertEqual(skipped, 0)

        pricing = {"gpt-5": 5.0, "claude-sonnet-4": 3.0}
        s = summarize(events, pricing, "gpt-5")
        self.assertEqual(s["total_events"], 5)
        # 1000 + 10 + 2000 + 0 + 0 = 3010 tokens
        self.assertEqual(s["total_tokens"], 3010)
        # custo: (1010 * 5 + 2000 * 3) / 1e6 = 0.01105
        self.assertAlmostEqual(s["total_cost_usd"], 0.01105, places=6)
        self.assertEqual(s["top_files"], [("src/app.py", 3), ("README.md", 1)])
        self.assertEqual(s["by_tool"], {"edit": 2, "read": 1, "bash": 1, "hook": 1})
        self.assertEqual(s["by_agent"], {"codex": 3, "claude": 1, "unknown": 1})
        # 2 erros: o comando falho + o evento inválido
        self.assertEqual(s["error_count"], 2)

    def test_token_estimate_chars_per_token(self):
        r = run_hook(json.dumps({
            "event_type": "tool_call", "agent": "manual", "tool": "search",
            "input_text": "a" * 41,  # ceil(41/4) = 11
        }), self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        events, _ = read_events(self.log)
        self.assertEqual(events[0]["tokens_estimated"], 11)
        self.assertEqual(events[0]["model"], "gpt-5")  # default do config
        self.assertIn("timestamp", events[0])

    def test_summary_cli_json(self):
        run_hook(json.dumps({"tool": "read", "files": ["a.py"],
                             "tokens_estimated": 500}), self.env)
        r = subprocess.run(
            [sys.executable, str(HERE / "tracker.py"), "summary", "--json",
             "--log", str(self.log)],
            capture_output=True, text=True, cwd=HERE,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["total_events"], 1)
        self.assertEqual(data["total_tokens"], 500)

    def test_report_html(self):
        run_hook(json.dumps({"tool": "edit", "files": ["a.py"],
                             "tokens_estimated": 100}), self.env)
        out = Path(self.tmp.name) / "report.html"
        r = subprocess.run(
            [sys.executable, str(HERE / "tracker.py"), "report",
             "--log", str(self.log), "--out", str(out)],
            capture_output=True, text=True, cwd=HERE,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        html_text = out.read_text(encoding="utf-8")
        self.assertIn("a.py", html_text)
        self.assertIn("Tokens estimados", html_text)

    def test_empty_log_summary(self):
        events, skipped = read_events(self.log)
        s = summarize(events, {"gpt-5": 5.0}, "gpt-5")
        self.assertEqual(s["total_events"], 0)
        self.assertEqual(s["total_tokens"], 0)
        self.assertEqual(s["total_cost_usd"], 0.0)
        self.assertEqual(s["error_count"], 0)


class TestMultiToolPayloads(unittest.TestCase):
    """Um evento sintético por ferramenta: Codex, Harness e OpenCode.

    Os payloads reproduzem o formato real de cada ferramenta (ver README):
    Codex envia hook_event_name/tool_name/tool_input/tool_response (+
    token_usage no PostModelRequest); o Harness, via dsh-plugin-hooks, envia
    event/toolName/args/result/durationMs; o plugin de exemplo do OpenCode
    envia o formato interno com source=opencode.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "events.jsonl"
        self.env = dict(os.environ, HOOK_TRACKER_LOG=str(self.log))

    def tearDown(self):
        self.tmp.cleanup()

    def run_hook(self, event_text, extra_env=None):
        env = dict(self.env, **(extra_env or {}))
        return run_hook(event_text, env)

    def recorded(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_codex_post_tool_use_apply_patch(self):
        patch = ("*** Begin Patch\n*** Update File: src/app.py\n@@\n-old\n+new\n"
                 "*** End Patch\n")
        ev = self.recorded(self.run_hook(json.dumps({
            "session_id": "thr_codex_1",
            "transcript_path": "/tmp/.codex/rollout.jsonl",
            "cwd": "/tmp/proj",
            "hook_event_name": "PostToolUse",
            "model": "gpt-5",
            "turn_id": "turn_1",
            "tool_name": "apply_patch",
            "tool_use_id": "call_1",
            "tool_input": {"command": patch},
            "tool_response": "Patch aplicado com sucesso.",
        })))
        self.assertEqual(ev["source"], "codex")
        self.assertEqual(ev["agent"], "codex")
        self.assertEqual(ev["event_type"], "tool_call")
        self.assertEqual(ev["source_event"], "PostToolUse")
        self.assertEqual(ev["tool"], "edit")  # apply_patch -> edit
        self.assertEqual(ev["files"], ["src/app.py"])
        self.assertEqual(ev["input_text"], patch)
        self.assertEqual(ev["output_text"], "Patch aplicado com sucesso.")
        self.assertEqual(ev["session_id"], "thr_codex_1")
        self.assertEqual(ev["call_id"], "call_1")
        self.assertEqual(ev["model"], "gpt-5")
        self.assertEqual(
            ev["tokens_estimated"],
            math.ceil((len(patch) + len("Patch aplicado com sucesso.")) / 4))

    def test_codex_post_model_request_real_token_usage(self):
        ev = self.recorded(self.run_hook(json.dumps({
            "session_id": "thr_codex_1",
            "transcript_path": "/tmp/.codex/rollout.jsonl",
            "cwd": "/tmp/proj",
            "hook_event_name": "PostModelRequest",
            "model": "gpt-5",
            "turn_id": "turn_2",
            "status": "completed",
            "token_usage": {"input_tokens": 800, "output_tokens": 200,
                            "total_tokens": 1000},
        })))
        self.assertEqual(ev["source"], "codex")
        self.assertEqual(ev["event_type"], "model_request")
        # Contagem real do payload vence a estimativa por caracteres.
        self.assertEqual(ev["tokens_estimated"], 1000)

    def test_codex_post_model_request_chat_completions_usage(self):
        # A página oficial de hooks não fixa os nomes internos de
        # token_usage ("Token counts for the attempt"). Se o payload vier
        # no formato Chat Completions (prompt/completion, sem total), a
        # soma dos dois lados ainda é a contagem real. reasoning_tokens
        # já está dentro de completion_tokens, não soma por fora.
        ev = self.recorded(self.run_hook(json.dumps({
            "session_id": "thr_codex_1",
            "transcript_path": "/tmp/.codex/rollout.jsonl",
            "cwd": "/tmp/proj",
            "hook_event_name": "PostModelRequest",
            "model": "gpt-5",
            "turn_id": "turn_3",
            "status": "completed",
            "token_usage": {"prompt_tokens": 800, "completion_tokens": 200,
                            "reasoning_tokens": 50},
        })))
        self.assertEqual(ev["source"], "codex")
        self.assertEqual(ev["event_type"], "model_request")
        self.assertEqual(ev["tokens_estimated"], 1000)

    def test_harness_post_tool_payload(self):
        ev = self.recorded(self.run_hook(json.dumps({
            "event": "PostToolUse",
            "hookId": "tracker-post-tool",
            "toolName": "edit",
            "args": {"path": "src/app.py"},
            "sessionId": "s_harness_1",
            "cwd": "/tmp/proj",
            "result": {"isError": False, "exitCode": 0, "error": None},
            "durationMs": 123,
        })))
        self.assertEqual(ev["source"], "harness")
        self.assertEqual(ev["agent"], "harness")
        self.assertEqual(ev["event_type"], "tool_call")
        self.assertEqual(ev["tool"], "edit")
        self.assertEqual(ev["files"], ["src/app.py"])
        self.assertEqual(ev["session_id"], "s_harness_1")
        self.assertEqual(ev["duration_ms"], 123)
        self.assertIsNone(ev["error"])

    def test_harness_failed_tool_records_error(self):
        ev = self.recorded(self.run_hook(json.dumps({
            "event": "PostToolUse",
            "hookId": "tracker-post-tool",
            "toolName": "bash",
            "args": {"command": "pytest -q"},
            "sessionId": "s_harness_2",
            "cwd": "/tmp/proj",
            "result": {"isError": True, "exitCode": 1,
                       "error": "exit code 1: 2 testes falharam"},
            "durationMs": 450,
        })))
        self.assertEqual(ev["source"], "harness")
        self.assertEqual(ev["tool"], "bash")
        self.assertEqual(ev["input_text"], "pytest -q")
        self.assertIn("2 testes falharam", ev["error"])

    def test_opencode_plugin_payload(self):
        ev = self.recorded(self.run_hook(json.dumps({
            "source": "opencode",
            "agent": "opencode",
            "event_type": "tool_call",
            "tool": "edit",
            "session_id": "ses_opencode_1",
            "call_id": "call_9",
            "files": ["src/app.py"],
            "input_text": "",
            "output_text": "Arquivo atualizado.",
            "error": None,
        })))
        self.assertEqual(ev["source"], "opencode")
        self.assertEqual(ev["agent"], "opencode")
        self.assertEqual(ev["event_type"], "tool_call")
        self.assertEqual(ev["tool"], "edit")
        self.assertEqual(ev["files"], ["src/app.py"])
        self.assertEqual(ev["session_id"], "ses_opencode_1")
        self.assertEqual(ev["call_id"], "call_9")
        self.assertEqual(ev["tokens_estimated"],
                         math.ceil(len("Arquivo atualizado.") / 4))

    def test_hookkit_style_payload_with_env_override(self):
        # O hookkit do Harness envia JSON estilo Claude (hook_event_name sem
        # turn_id): sem override seria atribuído a "claude"; com
        # HOOK_TRACKER_AGENT=harness, vira harness.
        ev = self.recorded(self.run_hook(json.dumps({
            "session_id": "sess_hookkit_1",
            "transcript_path": "/tmp/dsh/session.jsonl",
            "cwd": "/tmp/proj",
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "npm test"},
            "tool_response": "ok",
        }), extra_env={"HOOK_TRACKER_AGENT": "harness"}))
        self.assertEqual(ev["source"], "harness")
        self.assertEqual(ev["agent"], "harness")
        self.assertEqual(ev["tool"], "bash")

    def test_summary_by_source(self):
        self.run_hook(json.dumps({
            "hook_event_name": "PostToolUse", "turn_id": "t1",
            "tool_name": "Bash", "tool_input": {"command": "ls"},
            "tool_response": "ok", "model": "gpt-5",
        }))
        self.run_hook(json.dumps({
            "event": "PostToolUse", "toolName": "bash",
            "args": {"command": "ls"}, "sessionId": "s1",
            "result": {"isError": False, "exitCode": 0, "error": None},
        }))
        self.run_hook(json.dumps({
            "source": "opencode", "agent": "opencode",
            "event_type": "tool_call", "tool": "bash",
            "output_text": "ok",
        }))
        events, skipped = read_events(self.log)
        self.assertEqual(len(events), 3)
        self.assertEqual(skipped, 0)
        s = summarize(events, {"gpt-5": 5.0}, "gpt-5")
        self.assertEqual(s["by_source"], {"codex": 1, "harness": 1,
                                          "opencode": 1})
        self.assertEqual(s["by_agent"], {"codex": 1, "harness": 1,
                                         "opencode": 1})


if __name__ == "__main__":
    unittest.main()
