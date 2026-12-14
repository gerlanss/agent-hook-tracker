"""Install the collector's exact hook groups in one explicit project."""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import stat
import sys

from collector import config_for

CONFIG = "hooks.json"
LIMIT = 1024 * 1024


def reject_link(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"Caminho com link ou ponto de junção recusado: {path.name}")


def resolve_project(path: Path) -> Path:
    absolute = Path(os.path.abspath(path))
    reject_link(absolute)
    if not absolute.is_dir() or absolute.resolve(strict=True) != absolute:
        raise ValueError("Indique a pasta real de um projeto existente, sem links.")
    return absolute


def check_directory(root: Path, directory: Path) -> bool:
    reject_link(root)
    if root.resolve(strict=True) != root:
        raise ValueError("O caminho do projeto mudou.")
    reject_link(directory)
    if not directory.exists():
        return False
    if not directory.is_dir() or directory.resolve(strict=True) != directory:
        raise ValueError(".codex deve ser uma pasta real dentro do projeto.")
    return True


def object_unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("hooks.json contém chaves duplicadas.")
        result[key] = value
    return result


def bad_constant(_):
    raise ValueError("hooks.json contém um valor que não é JSON padrão.")


def parse_config(raw: bytes | None) -> dict | None:
    if raw is None:
        return None
    try:
        obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=object_unique,
                         parse_constant=bad_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("hooks.json inválido; nenhuma alteração foi feita.") from exc
    if not isinstance(obj, dict) or not isinstance(obj.get("hooks", {}), dict):
        raise ValueError("hooks.json deve conter um objeto e uma seção hooks válida.")
    return obj


def read_config(directory: Path, dirfd: int | None) -> tuple[bytes | None, int]:
    path = directory / CONFIG
    if dirfd is None:
        reject_link(path)
    else:
        try:
            info = os.stat(CONFIG, dir_fd=dirfd, follow_symlinks=False)
        except FileNotFoundError:
            return None, 0o600
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("hooks.json não é um arquivo regular.")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    try:
        fd = os.open(path if dirfd is None else CONFIG, flags, dir_fd=dirfd)
    except FileNotFoundError:
        return None, 0o600
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("hooks.json não é um arquivo regular exclusivo.")
        data = f.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("hooks.json ultrapassa o limite de 1 MiB.")
    return data, stat.S_IMODE(info.st_mode)


def same_group(left, right):
    """JSON equality without Python's 1 == True equivalence."""
    return (json.dumps(left, sort_keys=True, separators=(",", ":"))
            == json.dumps(right, sort_keys=True, separators=(",", ":")))


def generated_parts(command, windows=False):
    """Split only the exact command envelope produced by the collector."""
    if not isinstance(command, str) or len(command) > 8192:
        return False
    try:
        if windows:
            if command.startswith("& "):
                tokens = re.findall(r"'(?:[^']|'')*'", command[2:])
                if "& " + " ".join(tokens) != command:
                    return False
                parts = [token[1:-1].replace("''", "'") for token in tokens]
            else:
                parts = command.split(" ")
                if not all(re.fullmatch(r"[A-Za-z0-9._:\\\\/-]+", p) for p in parts):
                    return False
        else:
            parts = shlex.split(command)
            if shlex.join(parts) != command:
                return False
    except ValueError:
        return False
    return parts


def managed_command(command, root):
    """Recognize a previous canonical generator command after a checkout moves."""
    parts = generated_parts(command, os.name == "nt")
    if not parts:
        return False
    if len(parts) != 5 or parts[2:4] != ["hook", "--project"]:
        return False
    binary, script, project = (Path(parts[i]) for i in (0, 1, 4))
    return (binary.is_absolute() and script.is_absolute()
            and script.name == "collector.py"
            and bool(re.fullmatch(r"(?:pythonw?|pypy)(?:\d+(?:\.\d+)*)?(?:\.exe)?",
                                  binary.name, re.IGNORECASE))
            and project == root)


def handler_signature(item):
    handlers = item.get("hooks", []) if isinstance(item, dict) else []
    return [h for h in handlers if isinstance(h, dict)] if isinstance(handlers, list) else []


def entries_for(existing, settings, action, root):
    obj = copy.deepcopy(existing) if existing is not None else {}
    desired = settings["hooks"]
    sections = obj.get("hooks", {})
    summary = []
    for event, desired_groups in desired.items():
        if not isinstance(sections.get(event, []), list):
            raise ValueError(f"Seção {event} inválida; nada foi alterado.")
        current = sections.get(event, [])
        for wanted in desired_groups:
            matches = [i for i, item in enumerate(current) if same_group(item, wanted)]
            commands = {handler["command"] for handler in wanted["hooks"]}
            labels = {h["statusMessage"] for h in wanted["hooks"] if h.get("statusMessage")}
            previous = []
            overlap = False
            for i, item in enumerate(current):
                if i in matches:
                    continue
                handlers = handler_signature(item)
                managed = any(isinstance(h.get("statusMessage"), str)
                              and h["statusMessage"] in labels for h in handlers)
                if managed and len(handlers) == 1 and len(wanted["hooks"]) == 1:
                    revised = copy.deepcopy(item)
                    revised["hooks"][0]["command"] = wanted["hooks"][0]["command"]
                    if (same_group(revised, wanted)
                            and managed_command(handlers[0].get("command"), root)):
                        previous.append(i)
                        continue
                overlap = overlap or managed or any(
                    isinstance(h.get("command"), str) and h["command"] in commands
                    for h in handlers
                )
            if len(matches) + len(previous) > 1 or overlap:
                state = "conflito"
            elif matches:
                state = "presente"
            elif previous:
                state = "desatualizado"
            else:
                state = "ausente"
            operation = "manter"
            if state == "conflito":
                operation = "revisar"
            elif action == "install" and previous:
                operation = "atualizar"
                current = [wanted if i in previous else item for i, item in enumerate(current)]
                sections[event] = current
            elif action == "install" and not matches:
                operation = "adicionar"
                current = [*current, wanted]
                sections[event] = current
            elif action == "uninstall" and (matches or previous):
                operation = "remover"
                current = [item for i, item in enumerate(current) if i not in matches + previous]
                sections[event] = current
            summary.append({"evento": event, "estado": state, "acao": operation})
    if any(item["acao"] in {"adicionar", "remover", "atualizar"} for item in summary):
        obj["hooks"] = sections
        if existing is None and "description" in settings:
            obj["description"] = settings["description"]
    return obj, summary


def anchored(root: Path, directory: Path, fd: int | None) -> None:
    if not check_directory(root, directory):
        raise ValueError("A pasta .codex mudou durante a operação.")
    if fd is not None and not os.path.samestat(directory.stat(), os.fstat(fd)):
        raise ValueError("A pasta .codex foi substituída durante a operação.")


def write_config(root, directory, dirfd, obj, original, mode):
    name = ".hooks-" + secrets.token_hex(8) + ".tmp"
    location = directory / name if dirfd is None else name
    anchored(root, directory, dirfd)
    payload = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(payload) > LIMIT:
        raise ValueError("Resultado ultrapassa o limite de 1 MiB.")
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL
             | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    fd = os.open(location, flags, mode, dir_fd=dirfd)
    try:
        with os.fdopen(fd, "wb") as f:
            if os.name != "nt":
                os.fchmod(f.fileno(), mode)
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        anchored(root, directory, dirfd)
        if read_config(directory, dirfd)[0] != original:
            raise ValueError("hooks.json mudou durante a operação; tente novamente.")
        if dirfd is None:
            os.replace(location, directory / CONFIG)
        else:
            os.replace(location, CONFIG, src_dir_fd=dirfd, dst_dir_fd=dirfd)
            try:
                os.fsync(dirfd)
            except OSError:
                pass  # Some filesystems do not support syncing directories.
    finally:
        try:
            os.unlink(location, dir_fd=dirfd)
        except FileNotFoundError:
            pass


def run(action: str, project: Path, dry_run: bool = False) -> dict:
    root = resolve_project(project)
    directory = root / ".codex"
    exists = check_directory(root, directory)
    if not exists and action == "install" and not dry_run:
        directory.mkdir(mode=0o700, exist_ok=True)
        anchored(root, directory, None)
        exists = True
    dirfd = None
    if exists and os.name != "nt":
        dirfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if exists:
            anchored(root, directory, dirfd)
            original, mode = read_config(directory, dirfd)
        else:
            original, mode = None, 0o600
        existing = parse_config(original)
        proposed, plan = entries_for(existing, config_for(root), action, root)
        conflict = any(step["estado"] == "conflito" for step in plan)
        changed = False
        if not conflict and not dry_run and action != "status":
            changed = any(step["acao"] in {"adicionar", "remover", "atualizar"} for step in plan)
            if changed:
                write_config(root, directory, dirfd, proposed, original, mode)
        return {"config": str(directory / CONFIG), "acao": action, "simulacao": dry_run,
                "alterado": changed, "conflito": conflict, "plano": plan}
    finally:
        if dirfd is not None:
            os.close(dirfd)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "uninstall", "status"))
    parser.add_argument("--project", type=Path, required=True, help="Pasta do projeto existente")
    parser.add_argument("--dry-run", action="store_true", help="Mostra o plano sem escrever")
    parser.add_argument("--json", action="store_true", help="Resultado estruturado")
    args = parser.parse_args(argv)
    try:
        result = run(args.action, args.project, args.dry_run)
    except (ValueError, OSError, RecursionError) as exc:
        if args.json:
            print(json.dumps({"erro": str(exc)}, ensure_ascii=False))
        else:
            print(f"Não foi possível concluir: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(result["config"])
        for row in result["plano"]:
            print(f"{row['evento']}: {row['acao']} ({row['estado']})")
        if result["conflito"]:
            print("Nada foi alterado. Revise a entrada sobreposta manualmente.", file=sys.stderr)
        elif result["alterado"]:
            print("Arquivo atualizado. Nenhuma configuração global ou aprovação foi alterada.")
        else:
            print("Nenhum arquivo foi alterado.")
    return 2 if result["conflito"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
