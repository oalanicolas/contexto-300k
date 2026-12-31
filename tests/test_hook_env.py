import os
import unittest
from pathlib import Path

from hook_env import hook_env

TESTS = Path(__file__).parent


class HookEnvTest(unittest.TestCase):
    def test_drops_plugin_variables_from_the_caller(self):
        os.environ["CLAUDE_CONTEXT_LIMIT"] = "400000"
        self.addCleanup(os.environ.pop, "CLAUDE_CONTEXT_LIMIT", None)
        env = hook_env(HOME="/tmp/home")
        self.assertNotIn("CLAUDE_CONTEXT_LIMIT", env)
        self.assertEqual(env["HOME"], "/tmp/home")

    def test_hook_tests_do_not_inherit_os_environ(self):
        for path in sorted(TESTS.glob("test_*.py")):
            if path.name == Path(__file__).name:
                continue
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(
                "{**os.environ",
                text,
                f"{path.name} copia os.environ; use hook_env() para isolar CLAUDE_*")


if __name__ == "__main__":
    unittest.main()
