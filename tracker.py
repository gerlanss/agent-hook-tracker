"""Resumo e painel do agent-hook-tracker.

Uso:
    python3 tracker.py summary [--json] [--log PATH]
    python3 tracker.py report [--out report.html] [--log PATH]

Lê o log JSONL (config.json / HOOK_TRACKER_LOG) e agrega: total de eventos,
tokens estimados, custo estimado (preço por 1M de tokens em config.json),
arquivos mais tocados, erros, eventos por ferramenta, agente, modelo e
origem (source: codex, harness, opencode, claude ou generic).
"""

import argparse
import html
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from hook import load_config, log_path  # noqa: E402


def read_events(path):
    """Lê o log JSONL; linhas inválidas são ignoradas (contadas)."""
    events, skipped = [], 0
    if not path.is_file():
        return events, skipped
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                skipped += 1
    return events, skipped


def summarize(events, pricing, default_model):
    """Agrega os eventos em um dicionário de totais."""
    total_tokens = 0
    total_cost = 0.0
    files = Counter()
    tools = Counter()
    agents = Counter()
    models = Counter()
    sources = Counter()
    errors = []
    for ev in events:
        tokens = ev.get("tokens_estimated") or 0
        total_tokens += tokens
        model = ev.get("model") or default_model
        price = pricing.get(model, pricing.get(default_model, 0.0))
        total_cost += tokens / 1_000_000 * price
        models[model] += 1
        tools[ev.get("tool") or "unknown"] += 1
        agents[ev.get("agent") or "unknown"] += 1
        sources[ev.get("source") or "generic"] += 1
        for f in ev.get("files") or []:
            files[f] += 1
        if ev.get("error"):
            errors.append({
                "timestamp": ev.get("timestamp"),
                "agent": ev.get("agent"),
                "tool": ev.get("tool"),
                "error": ev.get("error"),
            })
    return {
        "total_events": len(events),
        "total_tokens": total_tokens,
        "total_cost_usd": round(total_cost, 6),
        "error_count": len(errors),
        "errors": errors,
        "top_files": files.most_common(10),
        "by_tool": dict(tools.most_common()),
        "by_agent": dict(agents.most_common()),
        "by_model": dict(models.most_common()),
        "by_source": dict(sources.most_common()),
    }


def format_summary(summary, skipped=0):
    """Resumo em texto."""
    lines = [
        "agent-hook-tracker — resumo",
        f"Total de eventos: {summary['total_events']}",
        f"Tokens estimados: {summary['total_tokens']}",
        f"Custo estimado: US$ {summary['total_cost_usd']:.6f}",
        f"Erros: {summary['error_count']}",
    ]
    if skipped:
        lines.append(f"Linhas inválidas ignoradas no log: {skipped}")
    lines.append("")
    lines.append("Arquivos mais tocados:")
    if summary["top_files"]:
        for name, n in summary["top_files"]:
            lines.append(f"  {n}x  {name}")
    else:
        lines.append("  (nenhum)")
    lines.append("")
    lines.append("Por ferramenta:")
    for k, v in summary["by_tool"].items():
        lines.append(f"  {k}: {v}")
    lines.append("")
    lines.append("Por agente:")
    for k, v in summary["by_agent"].items():
        lines.append(f"  {k}: {v}")
    lines.append("")
    lines.append("Por origem:")
    for k, v in summary["by_source"].items():
        lines.append(f"  {k}: {v}")
    lines.append("")
    lines.append("Por modelo:")
    for k, v in summary["by_model"].items():
        lines.append(f"  {k}: {v}")
    if summary["errors"]:
        lines.append("")
        lines.append("Erros:")
        for e in summary["errors"]:
            lines.append(f"  [{e.get('timestamp')}] {e.get('agent')}/{e.get('tool')}: {e.get('error')}")
    return "\n".join(lines)


def build_report(summary, title="agent-hook-tracker — painel"):
    """Gera HTML estático com os mesmos dados do resumo."""
    def rows(pairs):
        return "".join(
            f"<tr><td>{html.escape(str(k))}</td><td>{html.escape(str(v))}</td></tr>"
            for k, v in pairs
        )
    err_rows = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            html.escape(str(e.get("timestamp") or "")),
            html.escape(str(e.get("agent") or "")),
            html.escape(str(e.get("tool") or "")),
            html.escape(str(e.get("error") or "")),
        ) for e in summary["errors"]
    )
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<title>{html.escape(title)}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:800px;margin:2rem auto;padding:0 1rem}}
table{{border-collapse:collapse;margin-bottom:1.5rem}}td,th{{border:1px solid #ccc;padding:.3rem .6rem;text-align:left}}
h1{{font-size:1.4rem}}h2{{font-size:1.1rem;margin-top:1.5rem}}</style></head>
<body><h1>{html.escape(title)}</h1>
<table>
<tr><th>Total de eventos</th><td>{summary['total_events']}</td></tr>
<tr><th>Tokens estimados</th><td>{summary['total_tokens']}</td></tr>
<tr><th>Custo estimado (USD)</th><td>{summary['total_cost_usd']:.6f}</td></tr>
<tr><th>Erros</th><td>{summary['error_count']}</td></tr>
</table>
<h2>Arquivos mais tocados</h2><table><tr><th>Arquivo</th><th>Eventos</th></tr>{rows(summary['top_files'])}</table>
<h2>Por ferramenta</h2><table><tr><th>Ferramenta</th><th>Eventos</th></tr>{rows(summary['by_tool'].items())}</table>
<h2>Por agente</h2><table><tr><th>Agente</th><th>Eventos</th></tr>{rows(summary['by_agent'].items())}</table>
<h2>Por origem</h2><table><tr><th>Origem</th><th>Eventos</th></tr>{rows(summary['by_source'].items())}</table>
<h2>Por modelo</h2><table><tr><th>Modelo</th><th>Eventos</th></tr>{rows(summary['by_model'].items())}</table>
<h2>Erros</h2><table><tr><th>Quando</th><th>Agente</th><th>Ferramenta</th><th>Erro</th></tr>{err_rows or '<tr><td colspan="4">(nenhum)</td></tr>'}</table>
<p><small>Estimativa: ~4 caracteres por token; custo por 1M de tokens conforme config.json. Valores aproximados.</small></p>
</body></html>
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description="Resumo/painel do agent-hook-tracker")
    parser.add_argument("command", choices=["summary", "report"])
    parser.add_argument("--log", default=None, help="caminho do log JSONL")
    parser.add_argument("--json", action="store_true", help="resumo em JSON")
    parser.add_argument("--out", default="report.html", help="arquivo HTML do relatório")
    args = parser.parse_args(argv)

    config = load_config()
    path = Path(args.log) if args.log else log_path(config)
    events, skipped = read_events(path)
    pricing = config.get("pricing_usd_per_1m_tokens", {})
    summary = summarize(events, pricing, config.get("default_model", "gpt-5"))
    summary["skipped_lines"] = skipped
    summary["log_path"] = str(path)

    if args.command == "summary":
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            print(format_summary(summary, skipped))
    else:
        out = Path(args.out)
        out.write_text(build_report(summary), encoding="utf-8")
        print(f"Relatório gerado: {out} ({summary['total_events']} eventos)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
