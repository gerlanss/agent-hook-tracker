# Local tracker dashboard

The dashboard shows tool calls **recorded by the collector**, grouped by
anonymous task ID and tool category. It distinguishes reported failures from
unknown outcomes and displays measured durations when available. Totals include
only calls with a measurement. The interval between hooks can include waiting or
approval time; it is not CPU time, and overlapping calls make its sum different
from task wall-clock time.

A completed command reported by Codex is not proof the hook recorded the call.
Old records are not proof the hook is still active.

## Start the dashboard

From the tracker checkout, with Python 3.10 or later and no extra dependencies:

```sh
python panel/dashboard.py --project "/path/to/your/project"
```

Open **http://127.0.0.1:8765/**. The dashboard defaults to English. Use
the language menu to switch to Brazilian Portuguese or Spanish; your choice
is saved in the current browser for that local dashboard address. Use `--log` to point to another sanitized file,
`--synthetic-log` for a separate demo file if needed, and `--port` to select a
different local port. Stop the server with Ctrl+C. The dashboard listens only
on loopback and neither records nor sends events. Point it at sanitized capture
data, not Codex history or a log containing prompts or tool output.

With `--project`, it reads `.hook-tracker/events.jsonl` for real events,
`.hook-tracker/synthetic.jsonl` for demos and the local capture window. That
window does not indicate whether Codex has approved the hooks. If
`SessionStart` was recorded but `PostToolUse` was not, the dashboard
distinguishes those cases.

## Verify capture

Enable a local capture window, review the hooks in Codex, and run a tool call
that is part of the work. Check that the latest call timestamp and count update.
The dashboard does not run commands.

The separate 30-case fixture is for development only and does not appear in the
dashboard. Run `python collector.py status --project "/path/to/test-project" --json`
against the disposable project to check recorded, missing, and duplicate cases.
