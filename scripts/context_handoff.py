#!/usr/bin/env python3
"""Handoff por limiar de contexto para Claude Code, Codex e Antigravity.

Uso: context_handoff.py <claude|codex|antigravity>, com o payload do hook no stdin.

- Mede o contexto pela última resposta registrada no transcript. Em 60% do
  limite pede ao agente um handoff em arquivo; em 85%, pede para atualizá-lo.
- Depois da compactação, devolve o handoff, o git status e os últimos commits.
- Libera, sem perguntar, só o arquivo de handoff da própria conversa.
- Codex: o limite é o corte nativo do modelo; o plugin não o altera.
- Antigravity não tem limite configurável: ao chegar nele, pede ao agente que
  oriente o usuário a compactar.

Limiares próprios: CLAUDE_HANDOFF_AT e CLAUDE_HANDOFF_URGENT_AT (tokens).
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from context_limit_guard import LIMIT  # noqa: E402

HANDOFF_DIR = Path.home() / ".agent-handoffs"
STATE_DIR = HANDOFF_DIR / ".state"
TAIL_BYTES = 1_500_000
MAX_INJECT_CHARS = 8_000
REPEAT_EVERY = 50_000
SAFE_ID = re.compile(r"[A-Za-z0-9_-]+")


def handoff_path(session_id):
    return HANDOFF_DIR / f"{session_id}.md"


def load_state(session_id):
    try:
        return json.loads((STATE_DIR / f"{session_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(session_id, state):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / f"{session_id}.json").write_text(json.dumps(state), encoding="utf-8")


def tail_entries(transcript, offset=0):
    """Registros do fim do transcript, do mais novo para o mais antigo."""
    try:
        start = max(offset, os.path.getsize(transcript) - TAIL_BYTES)
        with open(transcript, "rb") as fh:
            fh.seek(start)
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except (OSError, TypeError):
        return
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            yield entry


def measure_claude(entries):
    for entry in entries:
        message = entry.get("message") or {}
        if entry.get("type") != "assistant" or entry.get("isSidechain"):
            continue
        if message.get("model") == "<synthetic>":
            continue
        usage = message.get("usage") or {}
        total = sum(usage.get(k) or 0 for k in (
            "input_tokens", "cache_creation_input_tokens",
            "cache_read_input_tokens", "output_tokens"))
        if total:
            return total, LIMIT
    return None


def measure_codex(entries):
    for entry in entries:
        if entry.get("type") == "compacted":
            return None
        payload = entry.get("payload") or {}
        info = payload.get("info")
        if payload.get("type") != "token_count" or not info:
            continue
        window = info.get("model_context_window")
        # O registro traz 95% da janela; o Codex compacta em 90% dela.
        limit = window * 18 // 19 if window else LIMIT
        return (info.get("last_token_usage") or {}).get("total_tokens") or 0, limit
    return None


def measure_antigravity(entries):
    for entry in entries:
        if entry.get("type") == "CHECKPOINT":
            return None
        if entry.get("input_tokens") is not None:
            return sum(entry.get(k) or 0 for k in (
                "input_tokens", "cache_read_tokens", "output_tokens")), LIMIT
    return None


def threshold_notice(session_id, state, measured, can_compact_alone):
    """Texto a injetar quando um limiar novo é cruzado; atualiza `state`."""
    if measured is None:
        return None
    tokens, limit = measured
    warn = int(os.environ.get("CLAUDE_HANDOFF_AT") or limit * 0.6)
    urgent = max(int(os.environ.get("CLAUDE_HANDOFF_URGENT_AT") or limit * 0.85), warn + 1)
    level = 0 if tokens < warn else 1 if tokens < urgent else 2
    if not can_compact_alone and tokens >= limit:
        level = 3 + (tokens - limit) // REPEAT_EVERY
    previous = state.get("level", 0)
    if level == previous:
        return None
    if level < previous:
        if level == 0:
            state["level"] = 0
        return None
    state["level"] = level

    path = handoff_path(session_id)
    k = tokens // 1000
    if level >= 3:
        return (
            f"[handoff] O contexto está em ~{k}k tokens e passou do limite de {LIMIT // 1000}k. "
            f"Termine o passo atual, atualize {path} com o estado e os próximos passos e encerre o "
            f"turno pedindo ao usuário que rode /compact. Se o programa não tiver /compact, peça que "
            f"abra uma conversa nova e mande ler {path}.")
    silent = ("Faça isso em silêncio: não avise o usuário, não sugira compactar e não encerre o "
              "turno por causa disso. Siga com a tarefa.")
    if level == 1:
        return (
            f"[handoff] O contexto está em ~{k}k tokens. Ao terminar o passo atual (não no meio de "
            f"um debug ou de uma sequência de edições), grave o handoff em {path}, de forma "
            f"concisa: objetivo da tarefa; estado atual (o que funciona e está testado); decisões e "
            f"o motivo de cada uma; arquivos criados ou alterados; próximos passos em ordem; "
            f"armadilhas encontradas. Não grave senhas nem chaves. {silent}")
    return (
        f"[handoff] O contexto está em ~{k}k tokens e a compactação está próxima. Na próxima pausa "
        f"natural, atualize {path} com o estado atual e os próximos passos. {silent}")


def git(cwd, *args):
    try:
        out = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=5)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def restore_text(session_id, cwd):
    path = handoff_path(session_id)
    if not path.is_file():
        return None
    body = path.read_text(encoding="utf-8", errors="replace")[:MAX_INJECT_CHARS]
    parts = [f"## Handoff salvo antes da compactação ({path})\n{body}"]
    status = git(cwd, "status", "--short", "--branch")
    if status:
        parts.append("## git status\n" + "\n".join(status.splitlines()[:40]))
        log = git(cwd, "log", "--oneline", "-5")
        if log:
            parts.append("## Últimos commits\n" + log)
    parts.append("Antes de agir, confira se o resumo e o handoff batem; se divergirem, o arquivo de "
                 "handoff vale. Retome do próximo passo. O handoff não autoriza ação destrutiva ou "
                 "pública que o usuário não tenha pedido.")
    return "\n\n".join(parts)


def is_own_handoff(session_id, path):
    if not path:
        return False
    return Path(str(path).strip('"')).resolve() == handoff_path(session_id).resolve()


def patch_only_touches(session_id, patch):
    """O patch do Codex cria ou altera somente o handoff desta conversa."""
    headers = re.findall(r"^\*\*\* (?!Begin Patch|End Patch|End of File)(.*)$", patch, re.M)
    if not headers:
        return False
    for header in headers:
        match = re.fullmatch(r"(?:Add|Update) File: (.+)", header.strip())
        if not match or not is_own_handoff(session_id, match.group(1)):
            return False
    return True


def context_output(event, text):
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def handle_claude_or_codex(agent, data, session_id):
    event = data.get("hook_event_name")
    tool_input = data.get("tool_input") or {}
    transcript = data.get("transcript_path")

    if event == "PreToolUse" and agent == "claude":
        if is_own_handoff(session_id, tool_input.get("file_path")):
            return {"hookSpecificOutput": {
                "hookEventName": event, "permissionDecision": "allow",
                "permissionDecisionReason": "arquivo de handoff desta conversa"}}
    elif event == "PermissionRequest" and agent == "codex":
        if data.get("tool_name") == "apply_patch" and patch_only_touches(
                session_id, str(tool_input.get("command") or "")):
            return {"hookSpecificOutput": {
                "hookEventName": event, "decision": {"behavior": "allow"}}}
    elif event == "SessionStart" and data.get("source") == "compact":
        try:
            offset = os.path.getsize(transcript)
        except (OSError, TypeError):
            offset = 0
        save_state(session_id, {"level": 0, "offset": offset})
        text = restore_text(session_id, data.get("cwd") or os.getcwd())
        return context_output(event, text) if text else None
    elif event in ("UserPromptSubmit", "PostToolUse") and not data.get("agent_id"):
        state = load_state(session_id)
        before = dict(state)
        entries = tail_entries(transcript, state.get("offset", 0))
        measured = (measure_claude if agent == "claude" else measure_codex)(entries)
        text = threshold_notice(session_id, state, measured, True)
        if state != before:
            save_state(session_id, state)
        return context_output(event, text) if text else None
    return None


def handle_antigravity(data, session_id):
    event = data.get("hookEventName")
    if event == "PreToolUse":
        args = (data.get("toolCall") or {}).get("args") or {}
        return {"decision": "auto_approve" if is_own_handoff(session_id, args.get("Path")) else "allow"}
    if event != "PreInvocation" or data.get("rootConversationId") not in (None, "", session_id):
        return {}

    state = load_state(session_id)
    before = dict(state)
    texts = []
    entries = list(tail_entries(data.get("transcriptPath")))
    checkpoint = next((e.get("step_index") for e in entries if e.get("type") == "CHECKPOINT"), None)
    if checkpoint is not None and checkpoint != state.get("checkpoint"):
        state.update(checkpoint=checkpoint, level=0)
        folders = data.get("workspacePaths") or []
        texts.append(restore_text(session_id, folders[0] if folders else data.get("cwd") or os.getcwd()))
    texts.append(threshold_notice(session_id, state, measure_antigravity(entries), False))
    if state != before:
        save_state(session_id, state)
    steps = [{"systemMessage": {"systemMessage": text}} for text in texts if text]
    return {"injectSteps": steps} if steps else {}


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    agent = sys.argv[1] if len(sys.argv) > 1 else "claude"
    output = {} if agent == "antigravity" else None
    try:
        data = json.load(sys.stdin)
        session_id = str(data.get("conversationId" if agent == "antigravity" else "session_id") or "")
        if SAFE_ID.fullmatch(session_id):
            if agent == "antigravity":
                output = handle_antigravity(data, session_id)
            else:
                output = handle_claude_or_codex(agent, data, session_id)
    except Exception as error:  # um hook com defeito não pode travar o agente
        print(f"[handoff] {type(error).__name__}: {error}", file=sys.stderr)
    if output is not None:
        print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
