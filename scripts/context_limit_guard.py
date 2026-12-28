#!/usr/bin/env python3
"""Mantém a compactação automática ligada em 300 mil tokens.

Outro limite: defina CLAUDE_CONTEXT_LIMIT (mínimo 100000) em "env" no settings.json.
Antes da primeira correção, copia o arquivo para <nome>.bak-contexto-300k.

SessionStart e ConfigChange: confere o settings.json do perfil e os arquivos do
projeto. Desvio no perfil ou no settings.local.json é corrigido no próprio
arquivo. Desvio no settings.json do projeto (versionado) é anulado pelo
settings.local.json, que tem precedência e fica fora do git.

Codex (argumento "codex"): grava model_auto_compact_token_limit no config.toml.
O Codex usa o menor entre esse valor e 90% da janela do modelo.

Limite: um hook não consegue compactar a conversa; ele só garante a
configuração. Variável DISABLE_* no settings.json do projeto gera apenas aviso.
"""

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

def read_limit():
    try:
        return max(100_000, int(os.environ.get("CLAUDE_CONTEXT_LIMIT", "")))
    except ValueError:
        return 300_000


LIMIT = read_limit()
WINDOW_VAR = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
BLOCKING_VARS = ("DISABLE_AUTO_COMPACT", "DISABLE_COMPACT")


def load(path):
    """Devolve {} se o arquivo não existe; JSON inválido levanta ValueError."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: esperado um objeto JSON")
    return data


def save(path, data):
    write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def write_text(path, text):
    target = path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = target.with_name(target.name + ".bak-contexto-300k")
    if target.exists() and not backup.exists():
        shutil.copy2(target, backup)
    mode = target.stat().st_mode & 0o777 if target.exists() else 0o644
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".limit-guard-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        os.unlink(tmp)
        raise


def fix(data, required):
    """Corrige `data` no lugar. Com `required`, também cria as chaves ausentes."""
    changed = []
    if data.get("autoCompactEnabled", not required) is not True:
        data["autoCompactEnabled"] = True
        changed.append("autoCompactEnabled")
    if data.get("autoCompactWindow", None if required else LIMIT) != LIMIT:
        data["autoCompactWindow"] = LIMIT
        changed.append("autoCompactWindow")
    for model, conf in (data.get("modelSettings") or {}).items():
        if isinstance(conf, dict) and conf.get("autoCompactWindow", LIMIT) != LIMIT:
            conf["autoCompactWindow"] = LIMIT
            changed.append(f"modelSettings.{model}")
    env = data.get("env") or {}
    if env.get(WINDOW_VAR, None if required else str(LIMIT)) != str(LIMIT):
        data.setdefault("env", {})[WINDOW_VAR] = str(LIMIT)
        changed.append(f"env.{WINDOW_VAR}")
    for name in BLOCKING_VARS:
        if name in env:
            del env[name]
            changed.append(f"env.{name}")
    return changed


def guard(config_dir, project_dir):
    messages = []

    def attempt(path, action):
        try:
            action()
        except (OSError, ValueError) as error:
            messages.append(f"não consegui conferir {path}: {error}")

    user_file = config_dir / "settings.json"

    def fix_file(path, required):
        data = load(path)
        changed = fix(data, required)
        if changed:
            save(path, data)
            messages.append(f"corrigido {path}: {', '.join(changed)}")

    attempt(user_file, lambda: fix_file(user_file, True))
    if not project_dir:
        return messages

    shared = project_dir / ".claude" / "settings.json"
    local = project_dir / ".claude" / "settings.local.json"
    if local.exists():
        attempt(local, lambda: fix_file(local, False))
    if not shared.exists() or (user_file.exists() and shared.samefile(user_file)):
        return messages

    def override_shared():
        data = load(shared)
        blocked = [n for n in BLOCKING_VARS if n in (data.get("env") or {})]
        if blocked:
            messages.append(f"{shared} define {', '.join(blocked)}: remova à mão")
        drift = [c for c in fix(data, False) if c not in {f"env.{n}" for n in BLOCKING_VARS}]
        if not drift:
            return
        override = load(local)
        before = json.dumps(override)
        fix(override, True)
        for item in drift:
            if item.startswith("modelSettings."):
                model = item.split(".", 1)[1]
                override.setdefault("modelSettings", {}).setdefault(model, {})["autoCompactWindow"] = LIMIT
        if json.dumps(override) != before:
            save(local, override)
            messages.append(f"{shared} fugia do limite ({', '.join(drift)}); anulado em {local}")

    attempt(shared, override_shared)
    return messages


def guard_codex(config_file):
    key = "model_auto_compact_token_limit"
    try:
        text = config_file.read_text(encoding="utf-8") if config_file.exists() else ""
        table = re.search(r"^[ \t]*\[", text, re.M)
        cut = table.start() if table else len(text)
        root, tables = text[:cut], text[cut:]
        current = re.search(rf"^{key}[ \t]*=[ \t]*([\d_]+)", root, re.M)
        if current and int(current.group(1).replace("_", "")) == LIMIT:
            return []
        if current:
            root = root[:current.start()] + f"{key} = {LIMIT}" + root[current.end():]
        else:
            root = f"{key} = {LIMIT}\n" + root
        write_text(config_file, root + tables)
    except (OSError, ValueError) as error:
        return [f"não consegui conferir {config_file}: {error}"]
    return [f"corrigido {config_file}: {key}; vale a partir da próxima sessão"]


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        data = json.load(sys.stdin)
    except ValueError:
        data = {}
    if sys.argv[1:] == ["codex"]:
        messages = guard_codex(Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml")
    else:
        config_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        project = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd")
        messages = guard(config_dir, Path(project) if project else None)
    if messages:
        print(json.dumps({"systemMessage": f"[limite de {LIMIT // 1000} mil] " + "; ".join(messages)},
                         ensure_ascii=False))


if __name__ == "__main__":
    main()
