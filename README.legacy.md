[![Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20on%20Ko--fi-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/otimitare)

# agent-hook-tracker

A small, local-first **agent hook tracker** for coding agents. It receives
hook events, normalizes them into one JSONL log, and produces a text/JSON
summary or a static HTML report with tool calls, files touched, errors,
token usage, and estimated cost.

The primary targets, in order, are **Codex**, **DeepSeek Harness**, and
**OpenCode**. Claude-style payloads are also accepted because they are
similar to Codex payloads and are used by one Harness hook plugin, but
Claude Code is not a primary target of this project.

Keywords: agent hooks, Codex hooks, coding agents, token usage, tool calls,
observability, JSONL, local-first, DeepSeek Harness, OpenCode.

## Validation status

What has actually been validated:

- **Unit tests:** 13/13 passing with synthetic generic, Codex, Harness, and
  OpenCode payloads.
- **Real Codex `PostModelRequest` events:** captured from a real Codex
  session, including real `token_usage`; the tracker recorded the reported
  total instead of estimating tokens from text.
- **One real Codex `PostToolUse` event:** on Windows with **Codex CLI
  v0.177.4**, Codex executed an authorized call in a disposable folder and
  the tracker recorded exactly one real `PostToolUse` event. That proof used
  a test adapter that accepted only the proof command and did not record the
  command output. It validates that call flow; it is **not** proof of a
  general installation or of every Codex tool/event.

What has **not** been validated against a real installation yet:

- DeepSeek Harness integration. The included examples are based on the
  documented payloads of the community `dsh-plugin-hooks` and
  `@creait/dsh-hookkit` plugins.
- OpenCode integration. The included TypeScript plugin follows the
  documented plugin interface but has not been run against a real OpenCode
  installation.

## Requirements

- Python 3.10+ (tested with Python 3.12).
- No external Python dependencies; standard library only.

Clone the repository and replace `/absolute/path/to/agent-hook-tracker` in
the examples with the clone's absolute path. Use an absolute path in hook
commands: shell variables such as `$HOME` may not expand when an agent
spawns the hook.

## How it works

`hook.py` reads one JSON event from stdin, an inline JSON argument, or a
`.json` file. It detects the source from the payload shape, preserves the
original fields, adds normalized fields, and appends one JSON line to the
local log (default: `data/events.jsonl`).

Normalized fields include:

- `source`: `codex`, `harness`, `opencode`, `claude`, or `generic`
- `source_event`: original event name, when present
- `event_type`: internal type such as `tool_call`, `model_request`,
  `session_start`, or `prompt_submit`
- `agent`, `tool`, and `model`
- `files`: file paths extracted from tool arguments or an `apply_patch`
  payload
- `input_text` and `output_text`, each truncated to 8,000 characters
- `tokens_estimated`: reported usage when available, otherwise an estimate
- `error`, `session_id`, `call_id`, and `duration_ms`, when available

Malformed input is recorded as an `invalid_event`, and the hook exits with
status 0 so tracking does not break the agent. It does not approve, deny, or
otherwise control tool execution.

### Privacy note

The log preserves original payload fields and can therefore contain
commands, file paths, prompts, tool output, session identifiers, and other
local working data. Treat `data/events.jsonl` and generated reports as
private local files. Do not commit or share them without reviewing and
sanitizing them first. The included `.gitignore` excludes the default log,
generated report, and Python caches.

## Quick start

Record a generic event:

```bash
echo '{"event_type":"tool_call","agent":"codex","tool":"edit","model":"gpt-5","files":["src/app.py"],"input_text":"edit app.py","output_text":"ok"}' \
  | python3 hook.py
```

Show the summary:

```bash
python3 tracker.py summary
python3 tracker.py summary --json
```

Generate a static HTML report:

```bash
python3 tracker.py report --out report.html
```

Use a different log file with `HOOK_TRACKER_LOG` or `--log`:

```bash
HOOK_TRACKER_LOG=/tmp/agent-events.jsonl python3 hook.py event.json
python3 tracker.py summary --log /tmp/agent-events.jsonl
```

## Codex

Copy `examples/codex-hooks.json` to `~/.codex/hooks.json` for a global hook
or `.codex/hooks.json` in a trusted project, replace the example path, then
review and trust the hooks in Codex with `/hooks`.

If you migrate to the [project installer](README.md#compatibility-and-evidence), disable any legacy global or project entries that still invoke `hook.py` to stop raw capture. The installer does not change their state.

The example records:

- `PostToolUse` for every tool (`matcher: ".*"`)
- `PostModelRequest` for real per-attempt `token_usage`

For `apply_patch`, file paths are extracted from `*** Add File:` and
`*** Update File:` lines in the patch text. A non-zero Bash exit code is not
provided as a dedicated `PostToolUse` field, so an error is recorded only
when the tool response carries an error message.

Do not add `PreToolUse` and `PostToolUse` for the same tool unless you want
two records per call.

## DeepSeek Harness

Harness has no native declarative shell-hook configuration in the setup this
project targets, so integration requires a hook plugin.

- `examples/dsh-hooks.json` is for the community `dsh-plugin-hooks` plugin.
  Copy it to `$DSH_HOME/hooks.json` (usually `~/.dsh/hooks.json`) after
  replacing the example path. Use the post-tool event only; a pre-tool hook
  would double-count calls.
- `examples/dsh-hookkit.yml` is a snippet for `@creait/dsh-hookkit`. It sets
  `HOOK_TRACKER_AGENT=harness` because hookkit sends a Claude-style payload
  that would otherwise be attributed to `claude`.

Neither Harness route has been validated against a real Harness
installation yet. Harness tool payloads do not include real token counts in
the documented formats used here, so tokens are estimated from text.

## OpenCode

OpenCode integration uses a TypeScript plugin rather than a shell hook.
Copy `examples/opencode-plugin/hook-tracker.ts` to
`.opencode/plugins/hook-tracker.ts` in a project or
`~/.config/opencode/plugins/hook-tracker.ts` globally. Set
`HOOK_TRACKER_PATH` to the absolute path of `hook.py`, or edit the fallback
path in the plugin, then restart OpenCode.

The plugin captures arguments in `tool.execute.before` and forwards the
completed call from `tool.execute.after`. It does not receive a structured
error or real token count for tool events, so errors remain `null` and
tokens are estimated from output text. This plugin has not yet been
validated against a real OpenCode installation.

## Token and cost estimates

When an event provides `tokens_estimated`, that value is used. When Codex
`PostModelRequest` provides `token_usage`, the tracker uses `total_tokens`,
or `input_tokens + output_tokens`, or the Chat Completions-style
`prompt_tokens + completion_tokens`. Reasoning tokens are not added again
because they are already included in the output/completion count.

Otherwise, tokens are estimated as:

```text
ceil((len(input_text) + len(output_text)) / 4)
```

That is roughly four characters per token. It is a heuristic, not provider
billing data.

Cost is calculated from `config.json` as:

```text
tokens / 1,000,000 × pricing_usd_per_1m_tokens[model]
```

The included prices are editable examples, not a promise that they match a
provider's current pricing. Review `config.json` before using cost figures
for financial decisions. Models missing from the table use the
`default_model` price.

## Configuration

`config.json` contains the default model, log path, and example prices:

```json
{
  "log_path": "data/events.jsonl",
  "default_model": "gpt-5",
  "pricing_usd_per_1m_tokens": {
    "gpt-5": 5.00,
    "deepseek-chat": 0.28,
    "deepseek-reasoner": 2.19,
    "claude-sonnet-4": 3.00,
    "claude-opus-4": 15.00
  }
}
```

Environment variables:

- `HOOK_TRACKER_LOG`: overrides the configured log path.
- `HOOK_TRACKER_AGENT`: forces the recorded source/agent when a payload
  cannot identify the tool by itself, for example
  `HOOK_TRACKER_AGENT=harness`.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The suite uses temporary directories and does not touch the default log. It
covers generic events, invalid JSON, summaries and HTML reports, Codex
`PostToolUse`/`PostModelRequest` payloads, Harness success/failure payloads,
the hookkit-style payload with `HOOK_TRACKER_AGENT=harness`, the OpenCode
plugin payload shape, and aggregation by source.

## Limitations

- Token estimates are heuristic except when the payload reports real usage.
- Cost uses one blended price per model and editable example prices.
- The JSONL log has no rotation, locking, or deduplication. Concurrent hook
  invocations may interleave appends.
- The HTML report is static and generated on demand; it is not a live
  dashboard.
- Harness and OpenCode examples are documentation-based and still need
  real-installation validation.
- The single real Codex `PostToolUse` proof described above used a
  restricted test adapter and did not record command output; broader Codex
  installation and tool coverage remain to be proven.
