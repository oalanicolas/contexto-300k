import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).parents[1] / "scripts" / "context_limit_guard.py"
VAR = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
GOOD = {"autoCompactEnabled": True, "autoCompactWindow": 300000, "env": {VAR: "300000"}}


class GuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / "config"
        self.claude = Path(tmp.name) / "project" / ".claude"
        self.config.mkdir()
        self.claude.mkdir(parents=True)
        self.user = self.config / "settings.json"
        self.shared = self.claude / "settings.json"
        self.local = self.claude / "settings.local.json"
        self.put(self.user, GOOD)

    def put(self, path, data):
        path.write_text(json.dumps(data))

    def get(self, path):
        return json.loads(path.read_text())

    def run_hook(self):
        env = {**os.environ, "CLAUDE_CONFIG_DIR": str(self.config),
               "CLAUDE_PROJECT_DIR": str(self.claude.parent)}
        out = subprocess.run([sys.executable, str(HOOK)], input="{}", env=env,
                             capture_output=True, text=True, check=True)
        return out.stdout

    def test_silent_when_correct(self):
        self.put(self.shared, {"permissions": {}})
        self.assertEqual(self.run_hook(), "")
        self.assertFalse(self.local.exists())

    def test_user_file_fixed_and_other_keys_kept(self):
        self.put(self.user, {"model": "opus", "autoCompactEnabled": False,
                             "modelSettings": {"m": {"autoCompactWindow": 1000000, "effortLevel": "high"}},
                             "env": {"X": "1", "DISABLE_AUTO_COMPACT": "1"}})
        self.assertIn("corrigido", self.run_hook())
        self.assertEqual(self.get(self.user), {
            "model": "opus", "autoCompactEnabled": True, "autoCompactWindow": 300000,
            "modelSettings": {"m": {"autoCompactWindow": 300000, "effortLevel": "high"}},
            "env": {"X": "1", VAR: "300000"}})
        self.assertEqual(self.run_hook(), "")

    def test_shared_project_file_overridden_not_edited(self):
        bad = {"autoCompactEnabled": False, "modelSettings": {"m": {"autoCompactWindow": 900000}}}
        self.put(self.shared, bad)
        self.put(self.local, {"permissions": {"allow": ["a"]}})
        self.assertIn("anulado", self.run_hook())
        self.assertEqual(self.get(self.shared), bad)
        local = self.get(self.local)
        self.assertTrue(local["autoCompactEnabled"])
        self.assertEqual(local["modelSettings"]["m"]["autoCompactWindow"], 300000)
        self.assertEqual(local["permissions"], {"allow": ["a"]})
        self.assertEqual(self.run_hook(), "")

    def test_backup_keeps_first_original(self):
        self.put(self.user, {"autoCompactWindow": 1})
        self.run_hook()
        self.put(self.user, {"autoCompactWindow": 2})
        self.run_hook()
        backup = self.user.with_name("settings.json.bak-contexto-300k")
        self.assertEqual(self.get(backup), {"autoCompactWindow": 1})

    def test_local_file_fixed(self):
        self.put(self.local, {"autoCompactWindow": 800000})
        self.run_hook()
        self.assertEqual(self.get(self.local), {"autoCompactWindow": 300000})

    def test_invalid_json_is_reported_and_untouched(self):
        self.user.write_text("{broken")
        self.assertIn("não consegui", self.run_hook())
        self.assertEqual(self.user.read_text(), "{broken")

    def test_shared_blocking_var_warns(self):
        self.put(self.shared, {"env": {"DISABLE_COMPACT": "1"}})
        self.assertIn("remova à mão", self.run_hook())

    def run_codex(self, text):
        config = self.config / "config.toml"
        config.write_text(text, encoding="utf-8")
        out = subprocess.run([sys.executable, "-B", str(HOOK), "codex"], input="{}", capture_output=True,
                             text=True, check=True, env={**os.environ, "CODEX_HOME": str(self.config)}).stdout
        return config.read_text(encoding="utf-8"), out

    def test_codex_limit(self):
        key = "model_auto_compact_token_limit"
        rest = f'model = "x"\n\n[profiles.a]\n{key} = 5\n'
        fixed, out = self.run_codex(rest)
        self.assertEqual(fixed, f"{key} = 300000\n{rest}")
        self.assertIn("corrigido", out)
        self.assertEqual(self.run_codex(fixed), (fixed, ""))
        self.assertEqual(self.run_codex(f"{key} = 900_000 # meu\n{rest}")[0], f"{key} = 300000 # meu\n{rest}")


if __name__ == "__main__":
    unittest.main()
