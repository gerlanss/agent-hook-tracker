from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import collector
import project_install as install


class ProjectInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.project = self.base / "outro projeto"
        self.project.mkdir()
        self.config = self.project / ".codex" / "hooks.json"

    def write(self, obj):
        self.config.parent.mkdir(exist_ok=True)
        self.config.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    def read(self):
        return json.loads(self.config.read_text(encoding="utf-8"))

    def test_dry_run_status_and_uninstall_absent_leave_project_unchanged(self):
        p = install.run("install", self.project, True)
        self.assertTrue(p["simulacao"])
        self.assertFalse(p["alterado"])
        self.assertEqual({a["acao"] for a in p["plano"]}, {"adicionar"})
        self.assertEqual({a["evento"] for a in p["plano"]}, set(collector.config_for(self.project)["hooks"]))
        for action in ("status", "uninstall"):
            self.assertFalse(install.run(action, self.project)["alterado"])
        self.assertEqual(list(self.project.iterdir()), [])

    def test_cli_install_and_status_native(self):
        command = [sys.executable, str(Path(install.__file__).resolve()),
                   "install", "--project", str(self.project), "--json"]
        p = subprocess.run(command, cwd=self.base, check=True, capture_output=True, text=True,
                           encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertTrue(json.loads(p.stdout)["alterado"])
        self.assertEqual(self.read(), collector.config_for(self.project))
        command[2] = "status"
        p = subprocess.run(command, cwd=self.base, check=True, capture_output=True, text=True,
                           encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual({x["estado"] for x in json.loads(p.stdout)["plano"]}, {"presente"})
        self.assertFalse((self.project / ".hook-tracker").exists())

    def test_preserves_existing_fields_and_groups_idempotently(self):
        other = {"matcher": "Read|Bash", "hooks":[{"type":"command","command":"example unrelated",
                                                   "timeout":5}]}
        original = {"description":"Projeto já configurado", "x-extra":{"a":[1, "á"]},
                    "hooks":{"PostToolUse":[other], "Stop":[other]}}
        self.write(original)
        expected = copy.deepcopy(original)
        desired = collector.config_for(self.project)["hooks"]
        for e, groups in desired.items():
            expected["hooks"].setdefault(e, []).extend(groups)
        self.assertTrue(install.run("install", self.project)["alterado"])
        self.assertEqual(self.read(), expected)
        installed = self.config.read_bytes()
        self.assertFalse(install.run("install", self.project)["alterado"])
        self.assertEqual(self.config.read_bytes(), installed)
        self.assertTrue(install.run("uninstall", self.project)["alterado"])
        for e in desired.keys() - original["hooks"].keys():
            original["hooks"][e] = []
        self.assertEqual(self.read(), original)
        self.assertFalse(install.run("uninstall", self.project)["alterado"])

    def test_unicode_and_spaces_in_absolute_paths(self):
        project = self.base / "Pasta com espaço d'água"
        project.mkdir()
        self.assertTrue(install.run("install", project)["alterado"])
        info = collector.config_for(project)
        for groups in info["hooks"].values():
            command = groups[0]["hooks"][0]["command"]
            self.assertTrue(install.managed_command(command, project))

    def test_replace_only_confirmed_old_managed_blocks(self):
        desired = collector.config_for(self.project)["hooks"]
        old = copy.deepcopy(desired)
        old_command = collector.pc_command(self.project, self.base / "checkout antigo" / "collector.py")
        old["SessionStart"][0]["hooks"][0]["command"] = old_command
        self.write({"hooks": {"SessionStart": old["SessionStart"], "PostToolUse": old["PostToolUse"],
                              "Stop": [{"hooks":[{"command":old_command,"type":"command"}]}]}})
        plan = install.run("install", self.project, dry_run=True)
        states = {s["evento"]: s["acao"] for s in plan["plano"]}
        self.assertEqual(states["SessionStart"], "atualizar")
        if "PreToolUse" in desired:
            self.assertEqual(states["PreToolUse"], "adicionar")
        self.assertTrue(install.run("install", self.project)["alterado"])
        result = self.read()["hooks"]
        for event, groups in desired.items():
            self.assertEqual(result[event], groups)
        self.assertEqual(result["Stop"][0]["hooks"][0]["command"], old_command)

    def test_uninstall_also_recognizes_intact_old_managed_block(self):
        desired = collector.config_for(self.project)["hooks"]
        old_hook = copy.deepcopy(desired["SessionStart"])
        old_hook[0]["hooks"][0]["command"] = collector.pc_command(
            self.project, self.base / "outro checkout" / "collector.py")
        self.write({"hooks": {"SessionStart": old_hook}})
        self.assertTrue(install.run("uninstall", self.project)["alterado"])
        self.assertEqual(self.read(), {"hooks":{"SessionStart":[]}})

    def test_refuses_modified_managed_handler_and_preserves_everything(self):
        desired = collector.config_for(self.project)["hooks"]
        modified = copy.deepcopy(desired["PostToolUse"])
        modified[0]["hooks"][0]["timeout"] = 99
        self.write({"hooks":{"PostToolUse":modified}})
        old = self.config.read_bytes()
        for action in ("install", "status", "uninstall"):
            result = install.run(action, self.project)
            self.assertTrue(result["conflito"])
            self.assertFalse(result["alterado"])
            self.assertEqual(self.config.read_bytes(), old)

    def test_refuses_duplicate_managed_blocks(self):
        wanted = collector.config_for(self.project)["hooks"]["SessionStart"]
        self.write({"hooks":{"SessionStart":wanted + wanted}})
        old = self.config.read_bytes()
        self.assertTrue(install.run("install", self.project)["conflito"])
        self.assertEqual(self.config.read_bytes(), old)

    def test_preserves_malformed_and_duplicate_key_json(self):
        self.config.parent.mkdir()
        for raw in (b'{damaged', b'{"hooks":{},"hooks":{}}', b'{"hooks":[]}', b'{"hooks":{"PostToolUse":1}}'):
            with self.subTest(raw=raw):
                self.config.write_bytes(raw)
                with self.assertRaises(ValueError):
                    install.run("install", self.project)
                self.assertEqual(self.config.read_bytes(), raw)

    def test_failed_replace_keeps_old_bytes_and_cleans_stage(self):
        self.write({"hooks":{"Stop":[]}})
        old = self.config.read_bytes()
        with patch.object(install.os, "replace", side_effect=OSError("test interruption")):
            with self.assertRaises(OSError):
                install.run("install", self.project)
        self.assertEqual(self.config.read_bytes(), old)
        self.assertEqual(list(self.config.parent.iterdir()), [self.config])

    def test_concurrent_external_edit_is_not_overwritten(self):
        self.write({"hooks":{"Stop":[]}})
        other = {"description": "Config changed externally", "hooks": {"Stop": []}}
        original_read = install.read_config
        count = 0
        def interleave(directory, dirfd):
            nonlocal count
            count += 1
            if count == 2:
                self.write(other)
            return original_read(directory, dirfd)
        with patch.object(install, "read_config", side_effect=interleave):
            with self.assertRaisesRegex(ValueError, "mudou"):
                install.run("install", self.project)
        self.assertEqual(self.read(), other)
        self.assertEqual(list(self.config.parent.iterdir()), [self.config])

    def test_rejects_linked_config_and_linked_dot_codex(self):
        outside = self.base / "outside"
        outside.mkdir()
        protected = outside / "hooks.json"
        protected.write_bytes(b'{"hooks":{}}')
        try:
            self.config.parent.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Host não permite symlinks: {exc}")
        with self.assertRaises(ValueError):
            install.run("install", self.project)
        self.config.parent.unlink()
        self.config.parent.mkdir()
        self.config.symlink_to(protected)
        with self.assertRaises(ValueError):
            install.run("install", self.project)
        self.assertEqual(protected.read_bytes(), b'{"hooks":{}}')

    def test_exact_windows_launcher_grammar(self):
        actual = r"& 'C:\Program Files\Python\python.exe' 'C:\Repos d''agua\collector.py' 'hook' '--project' 'C:\Project folder'"
        self.assertEqual(install.generated_parts(actual, windows=True), [
            r"C:\Program Files\Python\python.exe", r"C:\Repos d'agua\collector.py",
            "hook", "--project", r"C:\Project folder"])
        self.assertFalse(install.generated_parts(actual + "; Get-Date", windows=True))
        simple = r"C:\Python\python.exe C:\Repo\collector.py hook --project C:\Project"
        self.assertEqual(install.generated_parts(simple, windows=True)[-1], r"C:\Project")


if __name__ == "__main__":
    unittest.main()
