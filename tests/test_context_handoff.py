import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).parents[1] / "scripts" / "context_handoff.py"


class HandoffTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.transcript = self.home / "t.jsonl"
        self.handoff = self.home / ".agent-handoffs" / "s1.md"

    def run_hook(self, agent, payload, *entries):
        if entries:
            self.transcript.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home))
        base = ({"conversationId": "s1", "transcriptPath": str(self.transcript)} if agent == "antigravity"
                else {"session_id": "s1", "cwd": str(self.home), "transcript_path": str(self.transcript)})
        run = subprocess.run([sys.executable, "-B", str(HOOK), agent], input=json.dumps({**base, **payload}),
                             env=env, capture_output=True, text=True, encoding="utf-8", check=True)
        self.assertEqual(run.stderr, "")
        return json.loads(run.stdout) if run.stdout else None

    def write_handoff(self):
        self.handoff.parent.mkdir(exist_ok=True)
        self.handoff.write_text("próximo passo: botão", encoding="utf-8")

    def turn(self, agent, tokens, window=316_667):
        if agent == "claude":
            entry = {"type": "assistant", "message": {"model": "m", "usage": {"input_tokens": tokens}}}
        else:
            entry = {"type": "event_msg", "payload": {"type": "token_count", "info": {
                "last_token_usage": {"total_tokens": tokens}, "model_context_window": window}}}
        out = self.run_hook(agent, {"hook_event_name": "PostToolUse"}, entry)
        return out and out["hookSpecificOutput"]["additionalContext"]

    def test_warns_once_per_threshold(self):
        for agent in ("claude", "codex"):
            with self.subTest(agent):
                self.assertIsNone(self.turn(agent, 100_000))
                self.assertIn(str(self.handoff), self.turn(agent, 190_000))
                self.assertIsNone(self.turn(agent, 200_000))
                self.assertIn("próxima", self.turn(agent, 260_000))
                self.assertIsNone(self.turn(agent, 265_000))
                self.assertIsNone(self.turn(agent, 10_000))

    def test_codex_thresholds_follow_native_cut(self):
        self.assertIsNone(self.turn("codex", 140_000, 258_400))
        self.assertIn("grave", self.turn("codex", 150_000, 258_400))
        self.assertIn("próxima", self.turn("codex", 210_000, 258_400))
        self.turn("codex", 10_000)
        self.assertIsNone(self.turn("codex", 265_000, 475_000))
        self.assertIn("grave", self.turn("codex", 275_000, 475_000))
        self.assertIn("próxima", self.turn("codex", 385_000, 475_000))

    def test_restores_after_compaction(self):
        payload = {"hook_event_name": "SessionStart", "source": "compact"}
        self.assertIsNone(self.run_hook("codex", payload))
        self.write_handoff()
        for agent in ("claude", "codex"):
            out = self.run_hook(agent, payload)
            self.assertIn("próximo passo: botão", out["hookSpecificOutput"]["additionalContext"])

    def test_claude_allows_only_own_handoff(self):
        def decide(path):
            return self.run_hook("claude", {"hook_event_name": "PreToolUse", "tool_input": {"file_path": str(path)}})
        self.assertEqual(decide(self.handoff)["hookSpecificOutput"]["permissionDecision"], "allow")
        self.assertIsNone(decide(self.handoff.with_name("s2.md")))
        self.assertIsNone(decide(self.handoff.parent / "../.ssh/config"))

    def test_codex_allows_only_patch_of_own_handoff(self):
        def decide(*headers):
            patch = "*** Begin Patch\n" + "".join(f"*** {h}\n+x\n" for h in headers) + "*** End Patch"
            return self.run_hook("codex", {"hook_event_name": "PermissionRequest", "tool_name": "apply_patch",
                                           "tool_input": {"command": patch}})
        own = f"Add File: {self.handoff}"
        self.assertEqual(decide(own)["hookSpecificOutput"]["decision"], {"behavior": "allow"})
        self.assertIsNone(decide(own, "Add File: /etc/x"))
        self.assertIsNone(decide(f"Update File: {self.handoff}", "Move to: /etc/x"))
        self.assertIsNone(decide(f"Delete File: {self.handoff}"))

    def invoke(self, *entries):
        out = self.run_hook("antigravity", {"hookEventName": "PreInvocation"}, *entries)
        return [s["systemMessage"]["systemMessage"] for s in out.get("injectSteps", [])]

    def test_antigravity_thresholds_and_limit(self):
        def at(tokens):
            return self.invoke({"type": "PLANNER_RESPONSE", "input_tokens": 1000, "cache_read_tokens": tokens})
        self.assertEqual(at(100_000), [])
        self.assertIn("grave", at(190_000)[0])
        self.assertIn("próxima", at(260_000)[0])
        self.assertIn("/compact", at(305_000)[0])
        self.assertEqual(at(310_000), [])
        self.assertIn("/compact", at(355_000)[0])

    def test_antigravity_restores_once_per_checkpoint(self):
        self.write_handoff()
        entry = {"type": "CHECKPOINT", "step_index": 9, "input_tokens": 400_000}
        self.assertIn("próximo passo: botão", self.invoke(entry)[0])
        self.assertEqual(self.invoke(entry), [])

    def test_antigravity_approves_only_own_handoff(self):
        def decide(path):
            return self.run_hook("antigravity", {"hookEventName": "PreToolUse", "toolCall": {
                "name": "write_file", "args": {"Path": str(path)}}})["decision"]
        self.assertEqual(decide(self.handoff), "auto_approve")
        self.assertEqual(decide(self.home / "x"), "allow")

    def test_unsafe_session_id_is_ignored(self):
        out = self.run_hook("claude", {"session_id": "../x", "hook_event_name": "SessionStart", "source": "compact"})
        self.assertIsNone(out)


if __name__ == "__main__":
    unittest.main()
