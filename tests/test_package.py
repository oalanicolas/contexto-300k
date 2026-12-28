import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]


def read(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


class PackageTest(unittest.TestCase):
    def test_manifests_agree(self):
        root, claude = read("plugin.json"), read(".claude-plugin/plugin.json")
        for key in ("name", "version", "description", "license"):
            self.assertEqual(root[key], claude[key])
        self.assertTrue((ROOT / claude["hooks"]).is_file())
        self.assertTrue((ROOT / root["extensions"]["com.openai"]["hooks"]).is_file())

    def test_hook_commands_point_to_existing_scripts(self):
        for path in ("hooks/claude.json", "hooks/codex.json", "hooks.json"):
            scripts = re.findall(r"[\w.]+\.(?:py|sh)", (ROOT / path).read_text(encoding="utf-8"))
            self.assertTrue(scripts)
            for script in scripts:
                self.assertTrue((ROOT / "scripts" / script).is_file(), script)

    def run_command(self, command, payload, **options):
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, "HOME": home, "USERPROFILE": home, "CLAUDE_CONFIG_DIR": home}
            env.pop("CLAUDE_PROJECT_DIR", None)
            return subprocess.run(command, input=json.dumps(payload), env=env, cwd=ROOT, check=True,
                                  capture_output=True, text=True, encoding="utf-8", **options).stdout

    def test_antigravity_command_in_native_shell(self):
        command = read("hooks.json")["contexto-300k"]["PreInvocation"][0]["command"]
        out = self.run_command(command, {"conversationId": "s1", "hookEventName": "PreInvocation"}, shell=True)
        self.assertEqual(json.loads(out), {})

    @unittest.skipUnless(shutil.which("sh"), "precisa de sh")
    def test_claude_command_in_sh(self):
        command = read("hooks/claude.json")["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        command = command.replace("${CLAUDE_PLUGIN_ROOT}", ROOT.as_posix())
        out = self.run_command([shutil.which("sh"), "-c", command], {"hook_event_name": "SessionStart"})
        self.assertIn("autoCompactWindow", json.loads(out)["systemMessage"])


if __name__ == "__main__":
    unittest.main()
