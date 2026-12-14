// OpenCode plugin -> agent-hook-tracker (example; not validated against a
// real OpenCode installation).
//
// Install: copy to `.opencode/plugins/hook-tracker.ts` in a project or
// `~/.config/opencode/plugins/hook-tracker.ts` globally, then restart
// OpenCode. Set HOOK_TRACKER_PATH to the absolute path of hook.py, or edit
// the fallback below.
//
// The plugin observes `tool.execute.after` and forwards each call to
// hook.py as JSON on stdin. OpenCode has no shell-command hook, so this
// TypeScript plugin runs inside the OpenCode server process. It uses a
// short spawnSync timeout and swallows errors so tracking cannot break a
// session.
//
// Limitations: `tool.execute.after` does not provide call arguments or a
// structured error, so arguments are captured in `tool.execute.before` and
// errors are not recorded. Tool events have no real token count; the
// tracker estimates tokens from output text (~4 characters/token). Local
// plugins may import Node/Bun builtins and `@opencode-ai/plugin`; this file
// uses only `node:child_process`.
import type { Plugin } from "@opencode-ai/plugin"
import { spawnSync } from "node:child_process"

const HOOK_PY =
  process.env.HOOK_TRACKER_PATH ??
  "/absolute/path/to/agent-hook-tracker/hook.py"
const TIMEOUT_MS = 5000

// Args da chamada, guardados no `before` (o `after` não os recebe).
const pendingArgs = new Map<string, unknown>()

function filesFromArgs(args: unknown): string[] {
  if (!args || typeof args !== "object") return []
  const a = args as Record<string, unknown>
  const out: string[] = []
  for (const key of ["filePath", "file_path", "path"]) {
    if (typeof a[key] === "string" && a[key]) out.push(a[key] as string)
  }
  if (Array.isArray(a.files)) {
    out.push(...a.files.filter((f): f is string => typeof f === "string"))
  }
  return [...new Set(out)]
}

export const HookTrackerPlugin: Plugin = async () => {
  return {
    "tool.execute.before": async (input, output) => {
      pendingArgs.set(input.callID, (output as { args?: unknown }).args ?? null)
    },
    "tool.execute.after": async (input, output) => {
      const args = pendingArgs.get(input.callID) as
        | Record<string, unknown>
        | null
        | undefined
      pendingArgs.delete(input.callID)
      const payload = {
        source: "opencode",
        agent: "opencode",
        event_type: "tool_call",
        tool: input.tool,
        session_id: input.sessionID,
        call_id: input.callID,
        files: filesFromArgs(args),
        input_text:
          typeof args?.command === "string" ? (args.command as string) : "",
        output_text:
          typeof (output as { output?: unknown }).output === "string"
            ? ((output as { output: string }).output as string)
            : "",
        error: null,
      }
      try {
        spawnSync("python3", [HOOK_PY], {
          input: JSON.stringify(payload),
          timeout: TIMEOUT_MS,
          encoding: "utf-8",
        })
      } catch {
        // The tracker must never break the OpenCode session.
      }
    },
  }
}
