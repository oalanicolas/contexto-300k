"""Garante encoding explícito em I/O de texto.

No Windows o padrão não é UTF-8. subprocess(..., text=True) sem encoding=
fez o CI falhar ao ler mensagens em português (commit 34f7469).
"""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
TEXT_IO = {"read_text", "write_text"}
SUBPROCESS = {"run", "Popen", "call", "check_call", "check_output"}
OPEN = {"open", "fdopen"}


def _call_name(node):
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _keywords(node):
    return {kw.arg for kw in node.keywords if kw.arg}


def _const_str(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _open_mode(node):
    if len(node.args) >= 2:
        mode = _const_str(node.args[1])
        if mode is not None:
            return mode
    for kw in node.keywords:
        if kw.arg == "mode":
            mode = _const_str(kw.value)
            if mode is not None:
                return mode
    return "r"


def violations(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        keys = _keywords(node)
        if name in TEXT_IO and "encoding" not in keys:
            found.append(f"{path}:{node.lineno}: {name}() sem encoding=")
        elif name in SUBPROCESS and ("text" in keys or "universal_newlines" in keys) and "encoding" not in keys:
            found.append(f"{path}:{node.lineno}: subprocess em modo texto sem encoding=")
        elif name in OPEN and "b" not in _open_mode(node) and "encoding" not in keys:
            found.append(f"{path}:{node.lineno}: open() de texto sem encoding=")
    return found


class TextEncodingTest(unittest.TestCase):
    def test_python_text_io_declares_utf8(self):
        errors = []
        for folder in ("scripts", "tests"):
            for path in sorted((ROOT / folder).glob("*.py")):
                errors.extend(violations(path))
        self.assertEqual(errors, [], "I/O de texto precisa de encoding= explícito:\n" + "\n".join(errors))


if __name__ == "__main__":
    unittest.main()
