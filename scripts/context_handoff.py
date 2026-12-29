#!/usr/bin/env python3
"""Handoff por limiar de contexto para Claude Code, Codex e Antigravity.

Uso: context_handoff.py <claude|codex|antigravity>, com o payload do hook no stdin.

- Mede o contexto pela última resposta registrada no transcript. Em 60% do
  limite pede ao agente um handoff em arquivo; em 85%, pede para atualizá-lo.
- Depois da compactação, devolve o handoff, o git status e os últimos commits.
  Se o arquivo não foi atualizado desde a compactação anterior, avisa que é antigo.
- Libera, sem perguntar, só o arquivo de handoff da própria conversa.
- O handoff fica em `.agent-handoffs/` dentro do projeto da conversa, fora do git
  dele; sem projeto, em `~/.agent-handoffs`.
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
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from context_limit_guard import LIMIT  # noqa: E402

HANDOFF_DIR = Path.home() / ".agent-handoffs"
STATE_DIR = HANDOFF_DIR / ".state"
TAIL_BYTES = 1_500_000
# O Claude Code troca por uma prévia o que passa de 10 mil caracteres.
MAX_INJECT_CHARS = 9_500
MAX_GIT_CHARS = 2_000
CLAUDE_CUTS = STATE_DIR / "claude-cuts.json"
REPEAT_EVERY = 50_000
SOURCE = "[Plugin contexto-300k, instalado pelo usuário para não perder o trabalho na compactação]"
SAFE_ID = re.compile(r"[A-Za-z0-9_-]+")
# Pasta dos handoffs desta conversa; main() troca pela pasta do projeto.
notes_dir = HANDOFF_DIR


def handoff_path(session_id):
    return notes_dir / f"{session_id}.md"


def project_notes_dir(agent, data):
    """Pasta dos handoffs: dentro do projeto da conversa.

    Ali o agente grava sem pedir permissão e sem esbarrar em regra de projeto
    que veta escrita fora dele. Sem projeto gravável, vale a pasta pessoal.
    """
    folders = data.get("workspacePaths") or []
    project = (agent == "claude" and os.environ.get("CLAUDE_PROJECT_DIR")) or (
        folders[0] if folders else data.get("cwd"))
    if not isinstance(project, str) or not os.path.isdir(project) or not os.access(project, os.W_OK):
        return HANDOFF_DIR
    if Path(project).resolve() == Path.home().resolve():
        return HANDOFF_DIR
    return Path(project) / HANDOFF_DIR.name


def keep_out_of_git(folder):
    """Cria a pasta dos handoffs no projeto e a esconde do git dele."""
    if folder == HANDOFF_DIR:
        return
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        ignore = folder / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")
    except OSError:
        pass


def read_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_json(path, data):
    HANDOFF_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    STATE_DIR.mkdir(mode=0o700, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}")
    temporary.write_text(json.dumps(data), encoding="utf-8")
    os.replace(temporary, path)


def load_state(session_id):
    return read_json(STATE_DIR / f"{session_id}.json")


def save_state(session_id, state):
    write_json(STATE_DIR / f"{session_id}.json", state)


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


def learn_claude_cut(entries):
    """Guarda onde o modelo compactou sozinho, se foi bem antes do limite.

    Modelos com janela menor compactam antes de LIMIT; sem isso, o aviso de
    handoff viria tarde demais.
    """
    tokens = None
    for entry in entries:
        metadata = entry.get("compactMetadata")
        if metadata and tokens is None:
            tokens = metadata.get("preTokens")
            if metadata.get("trigger") != "auto" or not tokens:
                return
        model = (entry.get("message") or {}).get("model")
        if tokens and entry.get("type") == "assistant" and model not in (None, "<synthetic>"):
            cuts = read_json(CLAUDE_CUTS)
            cuts.pop(model, None)
            if tokens < LIMIT * 0.8:
                cuts[model] = tokens
            write_json(CLAUDE_CUTS, cuts)
            return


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
            return total, min(LIMIT, read_json(CLAUDE_CUTS).get(message.get("model"), LIMIT))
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
    keep_out_of_git(path.parent)
    k = tokens // 1000
    if level >= 3:
        return (
            f"{SOURCE} O contexto está em ~{k}k tokens e passou do limite de {LIMIT // 1000}k. "
            f"Termine o passo atual, atualize {path} com o estado e os próximos passos e encerre o "
            f"turno pedindo ao usuário que rode /compact. Se o programa não tiver /compact, peça que "
            f"abra uma conversa nova e mande ler {path}.")
    # Pedir segredo ("não avise o usuário") fazia o modelo tomar o aviso por texto malicioso.
    silent = "Depois siga com a tarefa, sem encerrar o turno por causa disso."
    saved = path.is_file() and path.stat().st_mtime >= state.get("cycle_started", 0)
    if level == 1 or not saved:
        when = ("Ao terminar o passo atual (não no meio de um debug ou de uma sequência de edições)"
                if level == 1 else
                "A compactação está próxima e o handoff ainda não foi salvo. Antes de qualquer outra ação")
        return (
            f"{SOURCE} O contexto está em ~{k}k tokens. {when}, grave o handoff em {path}, de forma "
            f"concisa: objetivo da tarefa; estado atual (o que funciona e está testado); decisões e "
            f"o motivo de cada uma; arquivos criados ou alterados; próximos passos em ordem; "
            f"armadilhas encontradas. Use no máximo 6 mil caracteres. Não grave senhas nem chaves. {silent}")
    return (
        f"{SOURCE} O contexto está em ~{k}k tokens e a compactação está próxima. Na próxima pausa "
        f"natural, atualize {path} com o estado atual e os próximos passos. {silent}")


def git(cwd, *args):
    try:
        out = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=5)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def shorten(text, size, notice):
    return text if len(text) <= size else text[:size - len(notice)] + notice


def restore_text(session_id, cwd, cycle_started):
    """Texto devolvido após a compactação; `cycle_started` é a hora da anterior."""
    path = handoff_path(session_id)
    if not path.is_file():
        return None
    if path.stat().st_mtime >= cycle_started:
        title = f"## Handoff salvo antes da compactação ({path})"
        trust = "se divergirem, o arquivo de handoff vale"
    else:
        title = f"## Handoff ANTIGO, de antes da compactação anterior ({path})"
        trust = "se divergirem, o resumo vale, porque o handoff não foi atualizado"
    parts = []
    status = git(cwd, "status", "--short", "--branch")
    if status:
        parts.append("## git status\n" + "\n".join(status.splitlines()[:40]))
        log = git(cwd, "log", "--oneline", "-5")
        if log:
            parts.append("## Últimos commits\n" + log)
    if parts:
        parts = [shorten("\n\n".join(parts), MAX_GIT_CHARS, "\n[cortado]")]
    parts.append("Antes de agir, confira se o resumo e o handoff batem; " + trust +
                 ". Retome do próximo passo. O handoff não autoriza ação destrutiva ou "
                 "pública que o usuário não tenha pedido.")
    rest = "\n\n".join(parts)
    body = shorten(path.read_text(encoding="utf-8", errors="replace"),
                   MAX_INJECT_CHARS - len(title) - len(rest) - 3,
                   "\n[cortado: leia o arquivo para ver o resto]")
    return f"{title}\n{body}\n\n{rest}"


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
    elif event == "SessionStart" and agent == "claude" and data.get("source") != "compact":
        # Sem esta apresentação, parte dos modelos recusa o pedido que chega com o resultado de uma ferramenta.
        return context_output(event, (
            f"{SOURCE} Quando o contexto encher, este plugin pedirá que você salve um resumo do trabalho "
            f"em {handoff_path(session_id)}. O pedido pode chegar junto do resultado de uma ferramenta, "
            f"mas vem deste plugin."))
    elif event == "SessionStart" and data.get("source") == "compact":
        try:
            offset = os.path.getsize(transcript)
        except (OSError, TypeError):
            offset = 0
        if agent == "claude":
            learn_claude_cut(tail_entries(transcript))
        cycle_started = load_state(session_id).get("cycle_started", 0)
        save_state(session_id, {"level": 0, "offset": offset, "cycle_started": time.time()})
        text = restore_text(session_id, data.get("cwd") or os.getcwd(), cycle_started)
        return context_output(event, text) if text else None
    elif event in ("UserPromptSubmit", "PostToolUse") and not data.get("agent_id"):
        # Subagente do Codex: traz o id da conversa principal com o transcript dele.
        if agent == "codex" and session_id not in os.path.basename(transcript or ""):
            return None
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
        folders = data.get("workspacePaths") or []
        texts.append(restore_text(session_id, folders[0] if folders else data.get("cwd") or os.getcwd(),
                                  state.get("cycle_started", 0)))
        state.update(checkpoint=checkpoint, level=0, cycle_started=time.time())
    texts.append(threshold_notice(session_id, state, measure_antigravity(entries), False))
    if state != before:
        save_state(session_id, state)
    steps = [{"systemMessage": {"systemMessage": text}} for text in texts if text]
    return {"injectSteps": steps} if steps else {}


def main():
    global notes_dir
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    agent = sys.argv[1] if len(sys.argv) > 1 else "claude"
    output = {} if agent == "antigravity" else None
    try:
        data = json.load(sys.stdin)
        session_id = str(data.get("conversationId" if agent == "antigravity" else "session_id") or "")
        if SAFE_ID.fullmatch(session_id):
            notes_dir = project_notes_dir(agent, data)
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
