[![Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20on%20Ko--fi-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/otimitare)

# Agent Hook Tracker

Observe what Codex did on a task, on your own machine. The default workflow is **per-project and opt-in**. It records categories, reported outcomes and timing when available, without saving prompts, commands, tool inputs or outputs.

The live panel shows work by task and by tool category. The validation fixture is available only through development tools, not in the panel. This helps answer: *Which tasks ran lots of shell calls? Did a tool report a failure? Where did tool time accumulate?* A completed tool call is not evidence that the task succeeded or that the model's final answer is correct.

## Install in a project

Requirements: **Python 3.10+**, Git for cloning, and a trusted local project in Codex with support for [project hooks](https://learn.chatgpt.com/docs/hooks). No pip dependencies. Keep the tracker checkout in a stable path, alongside rather than inside the project where possible.

From a terminal in the **tracker checkout**:

```sh
git clone https://github.com/gerlanss/agent-hook-tracker.git
cd agent-hook-tracker

# Set the absolute path to the project you want to monitor.
python project_install.py install --project "/path/to/your/project" --dry-run
python project_install.py install --project "/path/to/your/project"
```

On Windows PowerShell, use a normal path, for example:

```powershell
python .\project_install.py install --project 'C:\Projects\my-project' --dry-run
python .\project_install.py install --project 'C:\Projects\my-project'
```

Use `python3` instead of `python` if that is your interpreter. The installer adds only the tracker handlers in the selected project's `.codex/hooks.json`. Existing unrelated entries are preserved. It does not change a global config, install a background service, enable recording, or trust a hook for you; the command paths are machine-specific. Do not commit them or `.hook-tracker/` to a project repository. Add a local ignore if needed.

1. In Codex, open the target project locally and start a fresh conversation. Review its tracker hooks in **Settings → Hooks** (desktop) or **`/hooks`** (CLI). Approve only this project's three tracker handlers. If your build does not load them, use the [official trust and scope guide](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks) rather than changing global settings.
2. Open a capture window for work you actually want to measure:

   ```sh
   python collector.py enable --project "/path/to/your/project" --minutes 60
   python panel/dashboard.py --project "/path/to/your/project"
   ```

3. Open **http://127.0.0.1:8765/** on the same machine. English is the default; the language selector offers Brazilian Portuguese and Spanish and remembers the choice in your browser. Run a small legitimate tool action in Codex and confirm a fresh event in the panel. Then continue normal work. Do not assume that enabling a window granted trust or that a Codex summary is a hook receipt.

## What the panel means

- **Tasks** are opaque IDs grouped by Codex turn within a capture window. No task titles are collected. Tool names are reduced to broad categories (shell, patch, MCP, agent, or other).
- **Outcome** is based only on explicit status or an exit code carried by the tool event. If the event doesn't say, it is **unknown**. The tracker does not parse stdout to guess.
- **Time** uses reported duration when available; otherwise the paired pre/post interval when Codex supplies matching IDs. The interval can include waiting and approval. It is not CPU time, and the sum is not wall-clock time if calls overlap. Unpaired events without duration stay unmeasured.
- The panel only listens on loopback and does not make network requests or start the agent. It reads the current local metadata. The controlled Windows fixture is a development check, not a panel mode and not part of operations metrics.

Pause, inspect or remove:

```sh
python collector.py status --project "/path/to/your/project" --json
python collector.py disable --project "/path/to/your/project"
python collector.py archive --project "/path/to/your/project"
python project_install.py uninstall --project "/path/to/your/project" --dry-run
python project_install.py uninstall --project "/path/to/your/project"
```

The window expires automatically. The log is capped at about 2 MB; archive it locally when capture is off to start a clean log. Local archives aren't deleted automatically or removed on uninstall. Stop the panel with Ctrl+C. The skill at `skills/agent-hook-tracker/SKILL.md` explains the verification flow; it is not globally installed or a replacement for human approval.

## Compatibility and evidence

The privacy-preserving collector's fixture path recorded **30/30 real PostToolUse events on Codex desktop for Windows** in a disposable project, with no missing or duplicate fixture cases. That validates the fixture path, not every Codex tool. A separate live check of the installer and normal metadata mode recorded three real shell calls across two turns, all with measured pre/post intervals, no duplicate deliveries and no reported outcomes. The two checks are separate; neither proves support for every Codex tool. The current panel's local dashboard and fixture flow do not replace the original text and HTML reporter.

The original `hook.py` / `tracker.py` [legacy workflow](README.legacy.md) is retained for compatibility, but **is not installed by this project installer**. The legacy collector can retain raw payloads, including sensitive content. Its Harness/OpenCode examples are not claimed to have been validated against live installs. The dashboard described above supports the Codex project configuration, not legacy raw data.

**Upgrading from the legacy Codex hook?** A legacy global hook and the new project hooks can run at the same time. The new collector's opt-in and metadata-only rules do not stop the old hook from writing raw content. Before enabling the new collector, open Codex **Settings → Hooks** (desktop) or **`/hooks`** (CLI). Look for a global entry whose command invokes the old `hook.py`, typically defined in `~/.codex/hooks.json` (`%USERPROFILE%\.codex\hooks.json` on a default Windows install). Also check the target project's hook entries if you installed the legacy version there. Disable only the entries invoking the legacy tracker if you no longer want raw capture, then confirm they are off. The new installer does not disable existing hooks or remove old logs.

## Development tests

```sh
python -m unittest -v test_collector test_project_install
python -m unittest discover -s tests -v
python -m unittest discover -s panel -v
node --test panel/test_i18n.cjs
```
