"""Child process for the white-box ledger: run a program and its flipped variants.

Reads {"variants": [code, ...]} as JSON on stdin and writes one result per variant:
{"ok", "answer", "inputs", "error"}. Each variant runs in a fresh namespace with the same
restricted builtins as the harness sandbox (only `import math`). Started with `python -I`
by ledger.py under a CPU limit and a wall-clock timeout. Never imported by the web app.
"""

import json
import math
import resource
import sys

resource.setrlimit(resource.RLIMIT_CPU, (3, 3))

try:  # a memory bomb must fail in the child, not take the container down
    resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
except (ValueError, OSError):
    pass

ALLOWED_MODULES = {"math"}


def _import(name, globals=None, locals=None, fromlist=(), level=0):
    if name.split(".")[0] not in ALLOWED_MODULES:
        raise ImportError(f"import of '{name}' is not allowed in the sandbox")
    return __import__(name, globals, locals, fromlist, level)


_B = __builtins__ if isinstance(__builtins__, dict) else vars(__builtins__)
SAFE_BUILTINS = {n: _B[n] for n in [
    "abs", "min", "max", "sum", "range", "len", "float", "int", "round", "pow", "enumerate", "zip",
    "list", "tuple", "dict", "isinstance", "ValueError", "ZeroDivisionError", "Exception", "True",
    "False", "None", "bool", "str", "any", "all", "reversed", "sorted"]}
SAFE_BUILTINS["__import__"] = _import


def run_one(code: str) -> dict:
    ns = {"__builtins__": SAFE_BUILTINS, "__name__": "candidate"}
    try:
        exec(compile(code, "<candidate>", "exec"), ns)
        answer = float(ns["ANSWER"])
        if not math.isfinite(answer):
            raise ValueError("ANSWER is not finite")
        inputs = ns.get("INPUTS")
        if inputs is not None:  # ints stay ints: years feed range() inside solve()
            inputs = {str(k): (v if isinstance(v, int) and not isinstance(v, bool) else float(v))
                      for k, v in dict(inputs).items()}
        # a second input point, so a choice that happens not to matter at the question's own
        # numbers (timing at a 0% rate) is still seen to matter: every float input moves a little
        probe = None
        if callable(ns.get("solve")) and isinstance(ns.get("INPUTS"), dict):
            try:
                moved = {k: (v * 1.1 + 0.013 if isinstance(v, float)
                             else 0.013 if (isinstance(v, int) and not isinstance(v, bool) and v == 0) else v)
                         for k, v in ns["INPUTS"].items()}
                probe = float(ns["solve"](**moved))
                probe = probe if math.isfinite(probe) else None
            except Exception:
                probe = None
        return {"ok": True, "answer": answer, "inputs": inputs, "probe": probe, "error": None}
    except Exception as exc:
        return {"ok": False, "answer": None, "inputs": None, "error": f"{type(exc).__name__}: {exc}"}


def main():
    job = json.loads(sys.stdin.read())
    print(json.dumps([run_one(code) for code in job["variants"]]))


main()
