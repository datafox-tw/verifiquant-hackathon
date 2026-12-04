"""Run candidate code out of process. The harness never execs LLM code in its own interpreter."""

from __future__ import annotations

import ast
import json
import math
import subprocess
import sys
from pathlib import Path

RUNNER = Path(__file__).with_name("_runner.py")

# ---------------------------------------------------------------------------------------------
# The gate for untrusted code (LLM-written candidates and inspectors, white-box live programs).
#
# Restricted builtins are not a security boundary on their own: attribute traversal reaches the
# runner's globals without calling anything forbidden, e.g. format-string fields from the
# __import__ builtin, or a running generator's gi_frame.f_back.f_globals, and from there
# sys.modules["os"]. So untrusted code may only touch attributes from a small allowlist (math's
# public names and plain container methods), no dunder names, no classes or match statements.
# The child also gets an empty environment, so even an escape finds no API key in os.environ.
# ---------------------------------------------------------------------------------------------

SAFE_ATTRS = frozenset(n for n in dir(math) if not n.startswith("_")) | frozenset({
    "append", "extend", "insert", "pop", "index", "count", "copy", "sort", "reverse", "clear",
    "items", "keys", "values", "get", "update", "setdefault",
    "real", "imag", "conjugate", "is_integer", "args"})
_BANNED_NODES = (ast.ClassDef, ast.AsyncFunctionDef, ast.Await, ast.Match, ast.Global, ast.Nonlocal)


def check_code(code: str) -> str | None:
    """Why this untrusted program may not run, or None. A syntax error is left to the runner."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return None
    for node in ast.walk(tree):
        line = getattr(node, "lineno", "?")
        if isinstance(node, ast.Attribute) and node.attr not in SAFE_ATTRS:
            return f"第 {line} 行：不允許存取屬性 .{node.attr}（只開放 math 的函式與 list、dict 的基本方法）"
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            return f"第 {line} 行：不允許使用名稱 {node.id}"
        if isinstance(node, (ast.FunctionDef, ast.arg)) and getattr(node, "name", getattr(node, "arg", "")).startswith("__"):
            return f"第 {line} 行：不允許以 __ 開頭的名稱"
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "__" in node.value:
            return f"第 {line} 行：字串裡不允許出現 __"
        if isinstance(node, _BANNED_NODES):
            return f"第 {line} 行：不允許使用 {type(node).__name__}"
        if isinstance(node, ast.Import) and any(a.name != "math" for a in node.names):
            return f"第 {line} 行：只允許 import math"
        if isinstance(node, ast.ImportFrom) and node.module != "math":
            return f"第 {line} 行：只允許 import math"
    return None


def child_env() -> dict:
    """The environment for a sandbox child: nothing from the server, in particular no API key."""
    return {"PYTHONIOENCODING": "utf-8"}


def run(code: str, inputs: dict, invariants: list[dict] | None = None, extra: dict | None = None,
        timeout: float = 5.0, allow: list[str] | None = None, path: list | None = None,
        mutate: bool = False, raw: bool = False) -> dict:
    """path: pick the result out of a structured return value; mutate: run the element probe."""
    if not allow and (why := check_code(code)):  # `allow` marks trusted reference code only
        return {"ok": False, "result": None, "error": f"程式含有不允許的寫法：{why}", "checks": {}}
    job = {"code": code, "inputs": inputs, "invariants": invariants or [], "extra": extra or {},
           "allow": allow or [], "path": path, "mutate": mutate, "raw": raw}
    try:
        proc = subprocess.run([sys.executable, "-I", str(RUNNER)], input=json.dumps(job),
                              capture_output=True, text=True, timeout=timeout, env=child_env())
    except subprocess.TimeoutExpired:
        return {"ok": False, "result": None, "error": "Timeout: 程式執行超過時間上限", "checks": {}}
    if proc.returncode != 0 or not proc.stdout.strip():
        err = (proc.stderr.strip().splitlines() or ["程式異常終止"])[-1]
        return {"ok": False, "result": None, "error": err, "checks": {}}
    return json.loads(proc.stdout)


def eval_pre(invariants: list[dict], inputs: dict) -> dict:
    """Input-contract checks need no candidate; run them through the same sandbox anyway."""
    code = "def solve(**kw):\n    return 0.0\n"
    return run(code, inputs, invariants)["checks"]
