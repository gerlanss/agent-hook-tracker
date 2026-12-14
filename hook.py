"""Hook para agentes de código (agent-hook-tracker).

Suporta, em ordem de prioridade: Codex, DeepSeek Harness e OpenCode.
Claude Code é secundário: payloads no formato estilo Claude também são
aceitos (o Harness, via hookkit, envia JSON nesse formato), mas a
documentação e os exemplos priorizam as três ferramentas do Gerlan.

Uso:
    echo '<evento JSON>' | python3 hook.py
    python3 hook.py '<evento JSON>'
    python3 hook.py evento.json

Lê um evento JSON (stdin ou argumento), detecta a origem pelo formato do
payload, normaliza para o formato interno do log, preenche timestamp e
estimativa de tokens quando ausentes, e acrescenta uma linha ao log JSONL
configurado em config.json (caminho sobrescrito por HOOK_TRACKER_LOG).

A variável de ambiente HOOK_TRACKER_AGENT força a origem/agente do evento
(ex.: HOOK_TRACKER_AGENT=harness) — útil quando o payload não distingue a
ferramenta sozinho, como no hookkit do Harness, que envia JSON no formato
estilo Claude.

Estimativa de tokens (documentada no README): ~4 caracteres por token,
aplicada a input_text + output_text quando `tokens_estimated` não é
informado. Eventos sem texto e sem tokens informados contam 0. Quando o
payload traz contagem real (ex.: `token_usage` do PostModelRequest do
Codex), ela é usada.
"""

import json
import math
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHARS_PER_TOKEN = 4
MAX_TEXT_CHARS = 8000

# hook_event_name (Codex / estilo Claude) e event (Harness) -> event_type interno.
HOOK_EVENT_MAP = {
    "PreToolUse": "tool_call",
    "PostToolUse": "tool_call",
    "SessionStart": "session_start",
    "SessionEnd": "session_end",
    "Stop": "stop",
    "UserPromptSubmit": "prompt_submit",
    "PreCompact": "compact",
    "PostCompact": "compact",
    "PermissionRequest": "permission_request",
    "SubagentStart": "subagent_start",
    "SubagentStop": "subagent_stop",
    "PreModelRequest": "model_request",
    "PostModelRequest": "model_request",
    "Interrupt": "interrupt",
}

SOURCE_AGENTS = {
    "codex": "codex",
    "harness": "harness",
    "opencode": "opencode",
    "claude": "claude",
}

# Linhas "*** Update File: <path>" / "*** Add File: <path>" do apply_patch.
PATCH_FILE_RE = re.compile(r"^\*\*\* (?:Update|Add) File: (.+?)\s*$", re.MULTILINE)


def load_config():
    """Lê config.json ao lado do script; usa padrões se ausente/inválido."""
    defaults = {"log_path": "data/events.jsonl", "default_model": "gpt-5"}
    try:
        with open(HERE / "config.json", encoding="utf-8") as f:
            cfg = json.load(f)
        if isinstance(cfg, dict):
            defaults.update(cfg)
    except (OSError, json.JSONDecodeError):
        pass
    return defaults


def log_path(config):
    """Caminho do log: env HOOK_TRACKER_LOG > config > padrão."""
    raw = os.environ.get("HOOK_TRACKER_LOG") or config.get("log_path", "data/events.jsonl")
    p = Path(raw)
    return p if p.is_absolute() else HERE / p


def estimate_tokens(event):
    """Estima tokens: valor informado vence; senão, ceil(chars / 4)."""
    given = event.get("tokens_estimated")
    if isinstance(given, (int, float)) and given >= 0:
        return int(given)
    text = (event.get("input_text") or "") + (event.get("output_text") or "")
    if not text:
        return 0
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def _as_text(value):
    """Converte string/dict/lista em texto (dict/lista via JSON compacto)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _truncate(text):
    """Limita o tamanho do texto guardado no log."""
    if len(text) > MAX_TEXT_CHARS:
        return text[:MAX_TEXT_CHARS] + "… [truncado]"
    return text


def _files_from_args(args):
    """Extrai arquivos de tool_input/args (dict ou string de comando).

    Cobre filePath/file_path/path/file, lista `files`, e os caminhos do
    patch do apply_patch (`*** Update File:` / `*** Add File:`).
    """
    files = []
    if isinstance(args, dict):
        for key in ("filePath", "file_path", "path", "file", "filename"):
            value = args.get(key)
            if isinstance(value, str) and value:
                files.append(value)
        listed = args.get("files")
        if isinstance(listed, list):
            files.extend(str(x) for x in listed if isinstance(x, str))
        cmd = args.get("command")
        if isinstance(cmd, str):
            files.extend(PATCH_FILE_RE.findall(cmd))
    elif isinstance(args, str):
        files.extend(PATCH_FILE_RE.findall(args))
    seen, out = set(), []
    for f in files:
        if f not in seen:
            seen.add(f)
            out.append(f)
    return out


def _response_text(*values):
    """Extrai o texto de saída de tool_response/result/output.

    Aceita string direta, dict com output/text/result, ou conteúdo no
    formato MCP (`content: [{type: "text", text: ...}]`). Dicts sem texto
    (ex.: o `result` do Harness, só com isError/exitCode/error) viram "".
    Testa os valores em ordem e retorna o primeiro texto não vazio.
    """
    for value in values:
        text = _single_response_text(value)
        if text:
            return text
    return ""


def _single_response_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("output", "text", "result"):
            inner = value.get(key)
            if isinstance(inner, str) and inner:
                return inner
        content = value.get("content")
        if isinstance(content, list):
            parts = [
                p.get("text") for p in content
                if isinstance(p, dict) and isinstance(p.get("text"), str)
            ]
            if parts:
                return "\n".join(parts)
        return ""
    if isinstance(value, list):
        parts = [
            p.get("text") for p in value
            if isinstance(p, dict) and isinstance(p.get("text"), str)
        ]
        return "\n".join(parts)
    return ""


def _extract_error(*values):
    """Extrai mensagem de erro de tool_response/result (dicts).

    Strings não são erro: uma `tool_response` string é texto de saída, não
    falha. Erro vem de dict com `error` (string ou {message}) ou, no
    formato do Harness, de `result` com `isError: true`.
    """
    for value in values:
        if isinstance(value, dict):
            err = value.get("error")
            if isinstance(err, str) and err:
                return err
            if isinstance(err, dict) and isinstance(err.get("message"), str):
                return err["message"]
            if value.get("isError"):
                code = value.get("exitCode")
                if isinstance(code, int):
                    return f"exit code {code}"
                return "tool error"
    return None


def _tokens_from_usage(usage):
    """Contagem real de tokens, quando o payload traz `token_usage`.

    Formato do PostModelRequest do Codex: dict com as contagens da
    tentativa. A página oficial de hooks só documenta `token_usage` como
    "Token counts for the attempt", sem fixar os nomes internos, então
    aceita os formatos conhecidos: Responses API (`total_tokens`, ou
    `input_tokens` + `output_tokens`) e Chat Completions (`prompt_tokens`
    + `completion_tokens`). `reasoning_tokens` já vem incluído em
    `output_tokens`/`completion_tokens`, nunca é somado por fora.
    Retorna None se não houver contagem aproveitável.
    """
    if not isinstance(usage, dict):
        return None
    total = usage.get("total_tokens")
    if isinstance(total, (int, float)) and total >= 0:
        return int(total)
    inp = usage.get("input_tokens")
    if inp is None:
        inp = usage.get("prompt_tokens")
    out = usage.get("output_tokens")
    if out is None:
        out = usage.get("completion_tokens")
    if isinstance(inp, (int, float)) and isinstance(out, (int, float)):
        return int(inp) + int(out)
    return None


def detect_source(raw):
    """Detecta a origem pelo formato do payload.

    - `source` explícito ("codex" | "harness" | "opencode" | "claude");
    - `hook_event_name`: Codex quando há `turn_id` (extensão documentada
      como específica do Codex); sem ele, o payload é indistinguível do
      formato estilo Claude (é o que o hookkit do Harness envia);
    - `toolName` / `sessionId` (camelCase): Harness (dsh-plugin-hooks);
    - `sessionID` / `callID`: OpenCode (formato do plugin de exemplo).
    """
    if not isinstance(raw, dict):
        return "generic"
    source = raw.get("source")
    if source in SOURCE_AGENTS:
        return source
    if "hook_event_name" in raw:
        return "codex" if "turn_id" in raw else "claude"
    if "toolName" in raw or "sessionId" in raw:
        return "harness"
    if "sessionID" in raw or "callID" in raw:
        return "opencode"
    return "generic"


def normalize_event(raw):
    """Normaliza um evento dict: detecta origem, preenche padrões, timestamp e tokens.

    Os campos originais do payload são preservados no evento registrado;
    os campos normalizados (event_type, agent, tool, model, files,
    input_text, output_text, tokens_estimated, error, session_id, source)
    passam por cima quando o payload traz o equivalente em outro formato.
    """
    event = dict(raw) if isinstance(raw, dict) else {}
    source = detect_source(event)
    env_agent = os.environ.get("HOOK_TRACKER_AGENT", "").strip().lower()
    if env_agent:
        # Declaração explícita do operador vence a detecção automática.
        source = env_agent
    event["source"] = source

    hook_event = event.get("hook_event_name") or event.get("event")
    if isinstance(hook_event, str):
        event["source_event"] = hook_event
        event["event_type"] = HOOK_EVENT_MAP.get(
            hook_event, event.get("event_type", "tool_call"))
    event.setdefault("event_type", "tool_call")

    event["agent"] = (
        event.get("agent") or env_agent or SOURCE_AGENTS.get(source, "unknown")
    )

    tool = event.get("tool")
    if not tool:
        raw_tool = event.get("tool_name") or event.get("toolName")
        if isinstance(raw_tool, str) and raw_tool:
            tool = "edit" if raw_tool == "apply_patch" else raw_tool.lower()
    event["tool"] = tool or "unknown"

    if not event.get("model"):
        event["model"] = None

    files = event.get("files")
    if isinstance(files, list):
        event["files"] = [str(f) for f in files]
    else:
        found = []
        for key in ("tool_input", "args"):
            found.extend(_files_from_args(event.get(key)))
        event["files"] = found

    if not event.get("input_text"):
        tool_input = event.get("tool_input")
        args = event.get("args")
        if isinstance(tool_input, str):
            event["input_text"] = tool_input
        elif isinstance(tool_input, dict):
            cmd = tool_input.get("command")
            event["input_text"] = cmd if isinstance(cmd, str) else _as_text(tool_input)
        elif isinstance(args, dict):
            cmd = args.get("command")
            event["input_text"] = cmd if isinstance(cmd, str) else _as_text(args)
        elif isinstance(args, str):
            event["input_text"] = args
        else:
            event["input_text"] = ""
    if not event.get("output_text"):
        event["output_text"] = _response_text(
            event.get("tool_response"), event.get("result"), event.get("output"))
    event["input_text"] = _truncate(event.get("input_text") or "")
    event["output_text"] = _truncate(event.get("output_text") or "")

    if not event.get("error"):
        event["error"] = _extract_error(event.get("tool_response"), event.get("result"))

    given = event.get("tokens_estimated")
    usage_tokens = _tokens_from_usage(event.get("token_usage"))
    if isinstance(given, (int, float)) and given >= 0:
        event["tokens_estimated"] = int(given)
    elif usage_tokens is not None:
        event["tokens_estimated"] = usage_tokens
    else:
        event["tokens_estimated"] = estimate_tokens(event)

    session_id = event.get("session_id") or event.get("sessionId") or event.get("sessionID")
    if isinstance(session_id, str) and session_id:
        event["session_id"] = session_id
    call_id = event.get("tool_use_id") or event.get("callID") or event.get("call_id")
    if isinstance(call_id, str) and call_id:
        event["call_id"] = call_id
    duration = event.get("durationMs")
    if duration is None:
        duration = event.get("duration_ms")
    if isinstance(duration, (int, float)):
        event["duration_ms"] = duration

    event["timestamp"] = datetime.now(timezone.utc).isoformat()
    return event


def read_input(argv):
    """Retorna o texto do evento: arquivo .json, argumento JSON ou stdin."""
    if len(argv) > 1:
        arg = argv[1]
        path = Path(arg)
        if path.suffix == ".json" and path.is_file():
            return path.read_text(encoding="utf-8")
        return arg
    data = sys.stdin.read()
    if not data.strip():
        raise ValueError("nenhum evento JSON recebido (stdin vazio)")
    return data


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    config = load_config()
    try:
        text = read_input(argv)
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON inválido: {exc}") from exc
        if not isinstance(raw, dict):
            raise ValueError("evento deve ser um objeto JSON")
        event = normalize_event(raw)
        if not event.get("model"):
            event["model"] = config.get("default_model", "gpt-5")
    except ValueError as exc:
        # Hook nunca deve quebrar o agente: registra o erro e segue.
        event = normalize_event({
            "event_type": "invalid_event",
            "agent": "unknown",
            "tool": "hook",
            "error": str(exc),
            "input_text": "",
        })
        event["model"] = config.get("default_model", "gpt-5")

    path = log_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")
    print(json.dumps(event, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
