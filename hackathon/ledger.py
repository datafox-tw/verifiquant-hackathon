"""White box v0: the decision ledger, for the four question types of the black-box harness.

The AI writes a program whose first statement is a literal list named DECISIONS. Each entry
declares one financial convention the code chooses: the axis, the choice, where the choice came
from (the question, or the AI's own assumption) and an anchor, the code that implements it.
Nothing here reads the AI's explanation. Every declaration is checked by running the code:

  gate          axis and choice are in the vocabulary; the anchor occurs in the code OUTSIDE the
                DECISIONS literal (it always occurs inside it, so the naive check passes any
                fabrication); a question quote is verbatim; only a recorded human action may set
                the source to user or reviewer
  contradiction the anchored code, read by the axis's recogniser, says the opposite of the
                declaration. The only hard verdict on a single line
  load-bearing  flipping the anchored choice and re-running changes ANSWER; otherwise the
                declaration is anchored on code that does not matter
  source        a choice declared as assumed on an axis the question talks about goes to review
  silent        a site the operators can flip, that changes ANSWER, and that no declaration
                covers: a decision the AI made without saying so

The vocabulary IS the operator set: an axis is accepted only if some operator can flip it,
because an axis nobody can flip is an axis nobody can verify. Same rule as the Agenthon L5
ledger (agenthon/agent/decisions.py); the axes here are the conventions of the four harness
cards instead of the pandas/numpy ones.

Humans close the loop. An `approve`, `change` or `declare` action is applied to the program as a
deterministic edit (the same operator that verified the line), never by asking a model, and is
the only way a declaration can carry source user or reviewer. Actions are replayed from the
original program on every request, so the server keeps no state.

Programs run out of process (_ledger_runner.py, `python -I`, only `import math`). When the
program's solve() matches a harness card, the card's pre/post/meta invariants run too, through
the harness sandbox: the white box sits on top of the black box, it does not replace it.
"""

from __future__ import annotations

import ast
import datetime as dt
import hashlib
import json
import math
import re
import subprocess
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

RUNNER = Path(__file__).with_name("_ledger_runner.py")

SOURCES_PROGRAM = ("instruction", "assumed")       # what a program may write
SOURCES_HUMAN = ("user", "reviewer")               # only a recorded action may write these
SOURCE_LABELS = {"instruction": "題目原文", "assumed": "AI 自己假設", "user": "使用者", "reviewer": "審核者"}
ROLE_LABELS = {"user": "使用者", "reviewer": "審核者"}

MAX_ACTIONS = 40


# ---------------------------------------------------------------------------
# Vocabulary and operators
# ---------------------------------------------------------------------------

def _const(n: ast.AST, *values: float) -> bool:
    return (isinstance(n, ast.Constant) and isinstance(n.value, (int, float))
            and not isinstance(n.value, bool) and n.value in values)


def _is_one_plus(n: ast.AST) -> bool:
    return isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add) and _const(n.left, 1)


def _is_log(n: ast.AST) -> bool:
    return (isinstance(n, ast.Call) and len(n.args) == 1 and not n.keywords
            and getattr(n.func, "attr", getattr(n.func, "id", "")) == "log")


def _num(value: float) -> ast.Constant:
    return ast.Constant(int(value) if float(value).is_integer() else value)


def _shift(expr: ast.expr, delta: int) -> ast.expr:
    """expr + delta, folding constants so range(1, n + 1) shifts to range(0, n), not range(1 - 1, n + 1 - 1)."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, (int, float)):
        return _num(expr.value + delta)
    if isinstance(expr, ast.BinOp) and isinstance(expr.right, ast.Constant) and isinstance(expr.op, (ast.Add, ast.Sub)):
        c = expr.right.value if isinstance(expr.op, ast.Add) else -expr.right.value
        c += delta
        if c == 0:
            return expr.left
        return ast.BinOp(expr.left, ast.Add() if c > 0 else ast.Sub(), _num(abs(c)))
    return ast.BinOp(expr, ast.Add() if delta > 0 else ast.Sub(), _num(abs(delta)))


@dataclass(frozen=True)
class Axis:
    label: str
    choices: dict[str, str]                       # value -> zh label
    recognise: Callable[[ast.AST], str | None]    # the choice this node encodes, or None
    retarget: Callable[[ast.AST, str], ast.expr | None]
    flip_to: Callable[[str], str]                 # the alternative tried by the load-bearing test
    cues: str                                     # question wording that means "the question talks about this"
    decider: str                                  # who settles an assumption: user or reviewer


# rate_unit: 2% written as 2 / 100. The flip drops the conversion.
def _rec_rate_unit(n):
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div) and _const(n.right, 100):
        return "decimal"
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mult) and (_const(n.right, 0.01) or _const(n.left, 0.01)):
        return "decimal"
    return None


def _ret_rate_unit(n, target):
    if target == "percent":
        return n.right if _const(n.left, 0.01) else n.left
    return None


# periodic_rate: annual_rate / 12 (nominal) against (1 + annual_rate) ** (1 / 12) - 1 (effective).
_PERIODS = (12, 4, 2, 52, 365)
_PERIOD_NAMES = ("freq", "m", "periods", "periods_per_year")


def _rec_periodic(n):
    if (isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div) and isinstance(n.left, ast.Name)
            and "rate" in n.left.id
            and (_const(n.right, *_PERIODS) or (isinstance(n.right, ast.Name) and n.right.id in _PERIOD_NAMES))):
        return "nominal"
    if (isinstance(n, ast.BinOp) and isinstance(n.op, ast.Sub) and _const(n.right, 1)
            and isinstance(n.left, ast.BinOp) and isinstance(n.left.op, ast.Pow) and _is_one_plus(n.left.left)
            and isinstance(n.left.right, ast.BinOp) and isinstance(n.left.right.op, ast.Div)
            and _const(n.left.right.left, 1)):
        return "effective"
    return None


def _ret_periodic(n, target):
    cur = _rec_periodic(n)
    if cur == "nominal" and target == "effective":
        return ast.BinOp(ast.BinOp(ast.BinOp(_num(1), ast.Add(), n.left), ast.Pow(),
                                   ast.BinOp(_num(1), ast.Div(), n.right)), ast.Sub(), _num(1))
    if cur == "effective" and target == "nominal":
        return ast.BinOp(n.left.left.right, ast.Div(), n.left.right.right)
    return None


# payment_timing: range(1, n + 1) puts every payment at the end of its period, range(0, n) at
# the start. Holds for both directions the harness cards use: (1 + r) ** (n - k) when
# accumulating forward and / (1 + r) ** t when discounting.
def _rec_timing(n):
    if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "range"
            and len(n.args) == 2 and not n.keywords and _const(n.args[0], 0, 1)):
        return "end" if n.args[0].value == 1 else "begin"
    return None


# The same choice written as an accumulating loop body (the loop variable is then unused):
#   fv = (fv + pmt) * (1 + r)   deposit, then a period of interest: start of period
#   fv = fv * (1 + r) + pmt     a period of interest, then deposit:  end of period
# Recognised only as the value assigned back to the same name (see sites()), so an unrelated
# (a + b) * (1 + r) elsewhere is not mistaken for a timing choice.
def _is_growth(n: ast.AST) -> bool:
    return isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add) and (_const(n.left, 1) or _const(n.right, 1))


def _accum_parts(n: ast.AST, acc: str | None = None):
    """(form, accumulator, payment, growth) of an accumulate step, or None."""
    def is_acc(x):
        return isinstance(x, ast.Name) and (acc is None or x.id == acc)

    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mult):
        for g, inner in ((n.right, n.left), (n.left, n.right)):
            if _is_growth(g) and isinstance(inner, ast.BinOp) and isinstance(inner.op, ast.Add):
                for x, pay in ((inner.left, inner.right), (inner.right, inner.left)):
                    if is_acc(x):
                        return "begin", x, pay, g
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
        for prod, pay in ((n.left, n.right), (n.right, n.left)):
            if isinstance(prod, ast.BinOp) and isinstance(prod.op, ast.Mult):
                for x, g in ((prod.left, prod.right), (prod.right, prod.left)):
                    if is_acc(x) and _is_growth(g):
                        return "end", x, pay, g
    return None


def _ret_timing(n, target):
    parts = _accum_parts(n)
    if parts is not None:
        form, x, pay, g = parts
        if form == target:
            return None
        if target == "end":
            return ast.BinOp(ast.BinOp(x, ast.Mult(), g), ast.Add(), pay)
        return ast.BinOp(ast.BinOp(x, ast.Add(), pay), ast.Mult(), g)
    cur = _rec_timing(n)
    if cur is None or cur == target:
        return None
    delta = -1 if target == "begin" else 1
    return ast.Call(n.func, [_shift(n.args[0], delta), _shift(n.args[1], delta)], [])


# compounding: (end / start) ** (1 / years) - 1 (discrete) against log(end / start) / years.
def _rec_comp(n):
    if (isinstance(n, ast.BinOp) and isinstance(n.op, ast.Sub) and _const(n.right, 1)
            and isinstance(n.left, ast.BinOp) and isinstance(n.left.op, ast.Pow)
            and isinstance(n.left.left, ast.BinOp) and isinstance(n.left.left.op, ast.Div)
            and isinstance(n.left.right, ast.BinOp) and isinstance(n.left.right.op, ast.Div)
            and _const(n.left.right.left, 1)):
        return "discrete"
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div) and _is_log(n.left):
        return "continuous"
    return None


def _ret_comp(n, target):
    cur = _rec_comp(n)
    if cur == "discrete" and target == "continuous":
        log = ast.Attribute(ast.Name("math", ast.Load()), "log", ast.Load())
        return ast.BinOp(ast.Call(log, [n.left.left], []), ast.Div(), n.left.right.right)
    if cur == "continuous" and target == "discrete":
        return ast.BinOp(ast.BinOp(n.left.args[0], ast.Pow(), ast.BinOp(_num(1), ast.Div(), n.right)),
                         ast.Sub(), _num(1))
    return None


# rounding: round(x) or round(x, 2). The flip drops it.
def _rec_round(n):
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "round" and n.args and not n.keywords:
        if len(n.args) == 1 or _const(n.args[1], 0):
            return "integer"
        if _const(n.args[1], 2):
            return "cents"
    return None


def _ret_round(n, target):
    if target == "none":
        return n.args[0]
    if target == "integer":
        return ast.Call(n.func, [n.args[0]], [])
    if target == "cents":
        return ast.Call(n.func, [n.args[0], _num(2)], [])
    return None


VOCAB: dict[str, Axis] = {
    "rate_unit": Axis("利率單位", {"decimal": "小數（2% 寫成 0.02）", "percent": "直接用百分比的數字"},
                      _rec_rate_unit, _ret_rate_unit, lambda c: "percent",
                      r"%|％|percent|百分", "reviewer"),
    "periodic_rate": Axis("期利率換算", {"nominal": "年利率 ÷ 每年期數", "effective": "換算成有效期利率"},
                          _rec_periodic, _ret_periodic, lambda c: "effective" if c == "nominal" else "nominal",
                          r"有效|名目|effective|nominal|APR|EAR", "reviewer"),
    "payment_timing": Axis("付款時點", {"end": "期末（月底、年底）", "begin": "期初（月初、年初）"},
                           _rec_timing, _ret_timing, lambda c: "begin" if c == "end" else "end",
                           r"月初|月底|月末|年初|年底|年末|期初|期末|beginning|end of", "user"),
    "compounding": Axis("複利方式", {"discrete": "每年複利一次", "continuous": "連續複利"},
                        _rec_comp, _ret_comp, lambda c: "continuous" if c == "discrete" else "discrete",
                        r"連續複利|continuous|每年複利|compounded", "reviewer"),
    "rounding": Axis("四捨五入", {"none": "不四捨五入", "integer": "取到整數", "cents": "取到小數兩位"},
                     _rec_round, _ret_round, lambda c: "none",
                     r"四捨五入|取整|整數|小數點|小數第|nearest|round", "reviewer"),
}


# ---------------------------------------------------------------------------
# Source text helpers: offsets, segments, replacement
# ---------------------------------------------------------------------------

def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s or "").replace('"', "'")


def _char_offset(lines: list[str], lineno: int, col_bytes: int) -> int:
    """Character offset in the joined source of (1-based line, UTF-8 byte column)."""
    before = sum(len(l) + 1 for l in lines[: lineno - 1])
    return before + len(lines[lineno - 1].encode("utf-8")[:col_bytes].decode("utf-8", "ignore"))


def _span_chars(code: str, node: ast.AST) -> tuple[int, int]:
    lines = code.split("\n")
    return (_char_offset(lines, node.lineno, node.col_offset),
            _char_offset(lines, node.end_lineno, node.end_col_offset))


_ATOMIC = (ast.Name, ast.Constant, ast.Call, ast.Attribute, ast.Subscript)
_TIGHT_PARENTS = (ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.Attribute, ast.Subscript)


def _replace(code: str, node: ast.AST, parent: ast.AST | None, new: ast.expr) -> str:
    a, b = _span_chars(code, node)
    text = ast.unparse(ast.fix_missing_locations(new))
    if isinstance(parent, _TIGHT_PARENTS) and not isinstance(new, _ATOMIC):
        text = f"({text})"
    return code[:a] + text + code[b:]


def _decisions_node(tree: ast.Module) -> ast.Assign | None:
    for n in tree.body:
        if (isinstance(n, ast.Assign) and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "DECISIONS"):
            return n
    return None


def extract(code: str) -> list | None:
    """The DECISIONS literal. literal_eval, never eval: a program that computes its own
    declarations has turned them back into code nobody checked."""
    try:
        node = _decisions_node(ast.parse(code))
        if node is None:
            return None
        raw = ast.literal_eval(node.value)
    except (SyntaxError, ValueError):
        return None
    return raw if isinstance(raw, list) else None


def _without_decisions(code: str) -> str:
    """The program with the DECISIONS literal blanked out, line numbers preserved."""
    node = _decisions_node(ast.parse(code))
    if node is None:
        return code
    lines = code.split("\n")
    for i in range(node.lineno - 1, node.end_lineno):
        lines[i] = ""
    return "\n".join(lines)


def _render_decisions(entries: list[dict]) -> str:
    keys = ("axis", "choice", "source", "quote", "anchor")
    rows = []
    for e in entries:
        d = {k: e[k] for k in keys if e.get(k) not in (None, "") or k in ("axis", "choice", "source", "anchor")}
        rows.append("    " + json.dumps(d, ensure_ascii=False) + ",")
    return "DECISIONS = [\n" + "\n".join(rows) + "\n]"


def _with_decisions(code: str, entries: list[dict]) -> str:
    tree = ast.parse(code)
    node = _decisions_node(tree)
    lines = code.split("\n")
    block = _render_decisions(entries).split("\n")
    if node is None:
        return "\n".join(block + [""] + lines)
    return "\n".join(lines[: node.lineno - 1] + block + lines[node.end_lineno:])


# ---------------------------------------------------------------------------
# Sites: every place an operator can flip, outside the DECISIONS literal
# ---------------------------------------------------------------------------

@dataclass
class Site:
    k: int
    axis: str
    current: str
    node: ast.AST
    parent: ast.AST | None
    line: int
    end_line: int
    snippet: str

    @property
    def id(self) -> str:
        return f"S-{self.k}"


def _children_preorder(node: ast.AST, parent: ast.AST | None = None):
    yield node, parent
    for child in ast.iter_child_nodes(node):
        yield from _children_preorder(child, node)


def sites(code: str) -> list[Site]:
    tree = ast.parse(code)
    skip = _decisions_node(tree)
    out: list[Site] = []
    for node, parent in _children_preorder(tree):
        if skip is not None and getattr(node, "lineno", 0) and skip.lineno <= node.lineno <= skip.end_lineno:
            continue
        if not isinstance(node, ast.expr):
            continue
        for name, ax in VOCAB.items():
            cur = ax.recognise(node)
            if cur is not None:
                out.append(Site(len(out) + 1, name, cur, node, parent, node.lineno, node.end_lineno,
                                ast.get_source_segment(code, node) or ast.unparse(node)))
                break
        else:
            if (isinstance(parent, ast.Assign) and parent.value is node and len(parent.targets) == 1
                    and isinstance(parent.targets[0], ast.Name)):
                parts = _accum_parts(node, parent.targets[0].id)
                if parts is not None:
                    out.append(Site(len(out) + 1, "payment_timing", parts[0], node, parent, node.lineno,
                                    node.end_lineno, ast.get_source_segment(code, node) or ast.unparse(node)))
    return out


def _is_range(node: ast.AST) -> bool:
    return _rec_timing(node) is not None


def _loop_use(code: str, node: ast.AST) -> dict | None:
    """For a range() that drives a loop: its variable, whether the loop reads it, and the body's lines."""
    key = (node.lineno, node.col_offset, node.end_col_offset)

    def pos(x):
        return (x.lineno, x.col_offset, x.end_col_offset)

    def reads(nodes, names):
        return any(isinstance(n, ast.Name) and n.id in names and isinstance(n.ctx, ast.Load)
                   for x in nodes for n in ast.walk(x))

    for n in ast.walk(ast.parse(code)):
        if isinstance(n, ast.For) and pos(n.iter) == key:
            names = {t.id for t in ast.walk(n.target) if isinstance(t, ast.Name)}
            return {"var": ", ".join(sorted(names)) or "_", "used": reads(n.body + n.orelse, names),
                    "body": (n.body[0].lineno, max(b.end_lineno for b in n.body))}
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            for i, g in enumerate(n.generators):
                if pos(g.iter) == key:
                    names = {t.id for t in ast.walk(g.target) if isinstance(t, ast.Name)}
                    rest = [n.key, n.value] if isinstance(n, ast.DictComp) else [n.elt]
                    rest += list(g.ifs) + [x for later in n.generators[i + 1:] for x in (later.iter, *later.ifs)]
                    return {"var": ", ".join(sorted(names)) or "_", "used": reads(rest, names), "body": None}
    return None


def _entry_sites(code: str, all_sites: list, axis: str, span: tuple[int, int]) -> tuple[list, str | None]:
    """The flippable sites a declaration anchored on `span` covers, and, when its only timing site
    is a loop whose variable is never read, that variable. A loop like that keeps its timing in the
    body (deposit before or after interest), so the declaration covers the body's accumulate step."""
    mine = [x for x in all_sites if x.axis == axis and span[0] <= x.line <= span[1]]
    if axis != "payment_timing":
        return mine, None
    out, dead = [], None
    for x in mine:
        info = _loop_use(code, x.node) if _is_range(x.node) else None
        if info is not None and not info["used"]:
            body = [b for b in all_sites if b.axis == axis and not _is_range(b.node) and info["body"]
                    and info["body"][0] <= b.line <= info["body"][1]]
            if body:
                out += [b for b in body if b not in out]
            else:
                dead = info["var"]
            continue
        if x not in out:
            out.append(x)
    return out, (dead if not out else None)


def _flip(code: str, site: Site, target: str) -> str | None:
    new = VOCAB[site.axis].retarget(site.node, target)
    return None if new is None else _replace(code, site.node, site.parent, new)


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------

def _gate_code(code: str) -> str | None:
    """The harness sandbox's gate for untrusted code; fail closed if it cannot be loaded."""
    try:
        from harness_demo.sandbox import check_code
    except Exception as exc:  # pragma: no cover
        return f"安全檢查無法載入（{type(exc).__name__}），不執行"
    return check_code(code)


def _child_env() -> dict:
    try:
        from harness_demo.sandbox import child_env
        return child_env()
    except Exception:  # pragma: no cover
        return {"PYTHONIOENCODING": "utf-8"}


def _run_batch(variants: list[str], timeout: float = 8.0) -> list[dict]:
    if not variants:
        return []
    blocked = [_gate_code(v) for v in variants]
    if any(blocked):
        return [{"ok": False, "answer": None, "inputs": None, "error": f"程式含有不允許的寫法：{b}"} if b
                else {"ok": False, "answer": None, "inputs": None, "error": "同批程式有不允許的寫法，整批不執行"}
                for b in blocked]
    return _spawn(variants, timeout)


def _spawn(variants: list[str], timeout: float = 8.0) -> list[dict]:
    try:
        proc = subprocess.run([sys.executable, "-I", str(RUNNER)], input=json.dumps({"variants": variants}),
                              capture_output=True, text=True, timeout=timeout, env=_child_env())
    except subprocess.TimeoutExpired:
        return [{"ok": False, "answer": None, "inputs": None, "error": "Timeout: 執行超過時間上限"}] * len(variants)
    if proc.returncode != 0 or not proc.stdout.strip():
        err = (proc.stderr.strip().splitlines() or ["程式異常終止"])[-1]
        return [{"ok": False, "answer": None, "inputs": None, "error": err}] * len(variants)
    return json.loads(proc.stdout)


def _differs(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(a - b) > max(1e-9, 1e-12 * abs(a))


def _moved(base: dict, other: dict) -> bool:
    """Did flipping change the program, at the question's numbers or at the probe point?"""
    if not other["ok"]:
        return True  # the flip broke the program: the choice is not inert
    return _differs(base["answer"], other["answer"]) or _differs(base.get("probe"), other.get("probe"))


def _only_at_probe(base: dict, other: dict) -> bool:
    return other["ok"] and not _differs(base["answer"], other["answer"]) and _differs(base.get("probe"), other.get("probe"))


# ---------------------------------------------------------------------------
# Gate and checks
# ---------------------------------------------------------------------------

@dataclass
class Entry:
    id: str
    axis: str
    choice: str
    source: str
    quote: str
    anchor: str
    span: tuple[int, int] | None = None
    status: str = ""
    detail: str = ""
    flip: dict | None = None
    options: list = field(default_factory=list)


def _locate(anchor: str, body: str) -> tuple[int, int] | None:
    """Smallest 1-based line span of the body whose squashed text contains the anchor."""
    want = _squash(anchor)
    lines = body.split("\n")
    best = None
    for i in range(len(lines)):
        acc = ""
        for j in range(i, min(i + 12, len(lines))):
            acc += _squash(lines[j])
            if want in acc:
                if best is None or (j - i) < (best[1] - best[0]):
                    best = (i + 1, j + 1)
                break
    return best


def locate_anchor(anchor: str, body: str) -> tuple[int, int] | None:
    """The anchor's line span. `name = expr` also matches the same binding spelled `name=expr` or
    `"name": expr` (INPUTS written as a dict literal); the expression itself must still be there."""
    span = _locate(anchor, body)
    if span is not None:
        return span
    m = re.fullmatch(r"\s*([A-Za-z_]\w*)\s*=(?!=)\s*(.+?)\s*", anchor or "")
    if not m or len(_squash(m.group(2))) < 3:
        return None
    name, expr = m.group(1), m.group(2)
    for variant in (f"{name}={expr}", f"'{name}':{expr}", f'"{name}": {expr}'):
        span = _locate(variant, body)
        if span is not None:
            return span
    return None


def gate(raw: list, question: str, body: str, human_ids: set[str]) -> tuple[list[Entry], list[dict]]:
    kept: list[Entry] = []
    rejected: list[dict] = []
    seen: set[tuple[str, str]] = set()
    q = _squash(question)
    for i, d in enumerate(raw or [], start=1):
        tag = f"D-{i:02d}"

        def no(reason: str) -> None:
            rejected.append({"id": tag, "axis": d.get("axis") if isinstance(d, dict) else None, "reason": reason})

        if not isinstance(d, dict):
            no("不是一個物件")
            continue
        axis = str(d.get("axis", "")).strip()
        choice = str(d.get("choice", "")).strip().lower()
        source = str(d.get("source", "")).strip().lower()
        quote = str(d.get("quote", "") or "").strip()
        anchor = str(d.get("anchor", "") or "").strip()
        ax = VOCAB.get(axis)
        if ax is None:
            no(f"慣例軸 {axis} 不在詞彙表內")
            continue
        if choice not in ax.choices:
            no(f"{ax.label} 的選項 {choice} 不在詞彙表內")
            continue
        if source in SOURCES_HUMAN and tag not in human_ids:
            no(f"來源寫成{SOURCE_LABELS[source]}，但沒有任何人做過這個決定。只有人的操作能把來源標成使用者或審核者")
            continue
        if source not in SOURCES_PROGRAM + SOURCES_HUMAN:
            no(f"來源 {source} 不是題目原文或 AI 自己假設")
            continue
        if source == "instruction" and (len(_squash(quote)) < 2 or _squash(quote) not in q):
            no("宣稱來自題目，但引文不在題目原文裡")
            continue
        span = None
        if anchor and len(_squash(anchor)) < 3 and not (axis == "rounding" and choice == "none"):
            no(f"錨點 {anchor} 太短，對不到特定的程式碼")
            continue
        if anchor:
            span = locate_anchor(anchor, body)
            if span is None:
                no("錨點不在程式碼裡（只出現在帳本本身不算）")
                continue
        elif not (axis == "rounding" and choice == "none"):
            no("沒有錨點")
            continue
        key = (axis, _squash(anchor))
        if key in seen:
            no("同一個位置重複宣告")
            continue
        seen.add(key)
        kept.append(Entry(tag, axis, choice, source, quote, anchor, span))
    return kept, rejected


# ---------------------------------------------------------------------------
# Number grounding: every value in INPUTS must come from the question or a person
# ---------------------------------------------------------------------------

_NUM = r"([0-9][0-9,]*(?:\.[0-9]+)?)"
_MULT = {"千": 1e3, "萬": 1e4, "億": 1e8}
# same words as the harness's deterministic re-parser (harness_demo/units.py)
_FREQ_WORDS = (("每月", 12), ("每個月", 12), ("按月", 12), ("月繳", 12), ("每季", 4), ("按季", 4), ("季繳", 4),
               ("每半年", 2), ("每年", 1), ("按年", 1), ("年繳", 1))


def question_numbers(question: str) -> list[dict]:
    """Every number the question states, as the value a program would use, with the words it came from."""
    q = question.replace("，", ",")
    found: list[dict] = []
    for m in re.finditer(_NUM + r"\s*[%％]", q):
        found.append({"value": float(m.group(1).replace(",", "")) / 100, "text": m.group(0).strip()})
    for m in re.finditer(_NUM + r"(?![0-9.,]*\s*[%％])\s*([千萬億]?)", q):
        raw = float(m.group(1).replace(",", ""))
        found.append({"value": raw * _MULT.get(m.group(2), 1), "text": m.group(0).strip()})
    for word, per_year in _FREQ_WORDS:
        if word in q:
            found.append({"value": float(per_year), "text": f"{word} → {per_year}"})
    return found


def ground_inputs(inputs: dict | None, question: str, human_ids: set[str]) -> list[dict]:
    nums = question_numbers(question)
    rows = []
    for name, value in (inputs or {}).items():
        if f"IN:{name}" in human_ids:
            rows.append({"name": name, "value": value, "grounded": True, "source": "user", "text": "使用者提供"})
            continue
        hit = next((n for n in nums if math.isclose(float(value), n["value"], rel_tol=1e-9, abs_tol=1e-12)), None)
        rows.append({"name": name, "value": value, "grounded": hit is not None,
                     "source": "instruction" if hit else None, "text": hit["text"] if hit else None})
    return rows


def _inputs_call(tree: ast.Module) -> ast.AST | None:
    for n in tree.body:
        if (isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
                and n.targets[0].id == "INPUTS"):
            return n.value
    return None


def _input_value_node(code: str, name: str) -> tuple[ast.AST, ast.AST] | None:
    """(value node, parent) of INPUTS[name], for dict(name=...) or {"name": ...}."""
    call = _inputs_call(ast.parse(code))
    if isinstance(call, ast.Call):
        for kw in call.keywords:
            if kw.arg == name:
                return kw.value, kw
    if isinstance(call, ast.Dict):
        for k, v in zip(call.keys, call.values):
            if isinstance(k, ast.Constant) and k.value == name:
                return v, call
    return None


STATUS_LABELS = {
    "verified": "通過",
    "no_effect": "此題無差別",
    "absent_verified": "通過",
    "assumed": "需要決定",
    "review": "送審",
    "contradicted": "矛盾",
    "not_load_bearing": "不承重",
    "unverifiable": "無法驗證",
}


@lru_cache(maxsize=256)
def _evaluate_cached(code: str, question: str, human_key: str, card_id: str | None) -> str:
    return json.dumps(_evaluate(code, question, set(json.loads(human_key)), card_id), ensure_ascii=False)


def _evaluate(code: str, question: str, human_ids: set[str], card_id: str | None) -> dict:
    try:
        ast.parse(code)
    except SyntaxError as exc:
        return {"crash": f"程式無法解析：{exc}"}
    if why := _gate_code(code):
        return {"crash": f"程式含有不允許的寫法，不執行：{why}"}
    raw = extract(code)
    notes = []
    if raw is None:
        notes.append("程式沒有宣告 DECISIONS，所有會改變答案的位置都會被當成沉默決策")
        raw = []
    body = _without_decisions(code)
    entries, rejected = gate(raw, question, body, human_ids)
    all_sites = sites(code)

    # one subprocess for everything: baseline twice, each declared flip, each silent probe,
    # and the answer under every alternative a human may pick
    variants: list[str] = [code, code]
    jobs: list[tuple[str, Any]] = []

    def queue(kind: str, ref: Any, variant: str | None) -> None:
        if variant is not None:
            jobs.append((kind, ref))
            variants.append(variant)

    covered: set[int] = set()
    for e in entries:
        ax = VOCAB[e.axis]
        if e.axis == "rounding" and e.choice == "none":   # a claim of absence, checked over the whole program
            present = [s for s in all_sites if s.axis == e.axis]
            if present:
                e.status, e.detail = "contradicted", f"宣告不四捨五入，但第 {present[0].line} 行有 {present[0].snippet}"
            else:
                e.status, e.detail = "absent_verified", "程式裡沒有任何四捨五入，保留完整精度，不需要另外決定"
            continue
        covered.update(s.k for s in all_sites if s.axis == e.axis and e.span[0] <= s.line <= e.span[1])
        mine, dead = _entry_sites(code, all_sites, e.axis, e.span)
        covered.update(s.k for s in mine)
        if dead:
            e.status, e.detail = "unverifiable", (
                f"錨點的迴圈變數 {dead} 在迴圈裡沒有用到。付款時點其實寫在迴圈裡的運算順序，"
                "而這個寫法不是運算子認得的形式，翻轉 range() 改不到它，所以無法驗證這條宣告")
            continue
        if not mine:
            e.status, e.detail = "unverifiable", f"錨點那段程式沒有可以翻轉的{ax.label}寫法，無法用重跑驗證"
            continue
        seen = {s.current for s in mine}
        if len(seen) == 1 and e.choice not in seen:
            got = next(iter(seen))
            e.status, e.detail = "contradicted", f"宣告{ax.choices[e.choice]}，但錨點的程式實際是{ax.choices[got]}"
            continue
        site = mine[0]
        target = ax.flip_to(e.choice)
        queue("flip", (e.id, target), _flip(code, site, target))
        # liveness: does the anchored expression feed the answer at all? (range() is not a number;
        # for timing the flip itself is the liveness test)
        if not isinstance(site.node, ast.Call) or getattr(site.node.func, "id", "") != "range":
            queue("live", e.id, _replace(code, site.node, site.parent,
                                         ast.BinOp(site.node, ast.Mult(), ast.Constant(1.001))))
        for alt in ax.choices:
            if alt not in (e.choice, target):
                queue("option", (e.id, alt), _flip(code, site, alt))

    silent_candidates = [s for s in all_sites if s.k not in covered]
    for s in silent_candidates:
        target = VOCAB[s.axis].flip_to(s.current)
        queue("silent", (s.k, target), _flip(code, s, target))
        for alt in VOCAB[s.axis].choices:
            if alt not in (s.current, target):
                queue("silent_option", (s.k, alt), _flip(code, s, alt))

    format_error = _signature_error(code, card_id) if card_id else None
    results = _run_batch(variants)
    base, again = results[0], results[1]
    if not base["ok"]:
        crash = f"程式執行失敗：{base['error']}" + (f"。格式：{format_error}" if format_error else "")
        return {"crash": crash, "format_error": format_error, "rejected": rejected, "notes": notes}
    if not again["ok"] or again["answer"] != base["answer"]:
        notes.append("同一份程式跑兩次答案不同，重跑比較不可靠")
    answer = base["answer"]
    by_job = {(kind, json.dumps(ref)): res for (kind, ref), res in zip(jobs, results[2:])}

    def val(res: dict | None):
        return None if res is None or not res["ok"] else res["answer"]

    for e in entries:
        if e.status:
            continue
        ax = VOCAB[e.axis]
        target = ax.flip_to(e.choice)
        res = by_job.get(("flip", json.dumps([e.id, target])))
        e.flip = {"to": target, "to_label": ax.choices[target], "value": val(res),
                  "error": None if res is None or res["ok"] else res["error"]}
        e.options = [{"choice": e.choice, "label": ax.choices[e.choice], "value": answer, "current": True},
                     {"choice": target, "label": ax.choices[target], "value": val(res), "current": False}]
        for alt in ax.choices:
            if alt not in (e.choice, target):
                r = by_job.get(("option", json.dumps([e.id, alt])))
                e.options.append({"choice": alt, "label": ax.choices[alt], "value": val(r), "current": False})
        probe_note = "（題目的數字剛好讓兩種寫法同值，換一組輸入才分得出來）" if res is not None and _only_at_probe(base, res) else ""
        live_res = by_job.get(("live", json.dumps(e.id)))
        if (res is None or not _moved(base, res)) and live_res is not None and _moved(base, live_res):
            e.status, e.detail = "no_effect", (f"錨點的程式有進入計算，但在這題的條件下兩種{ax.label}算出同樣的答案"
                                               "（例如每年只存一次時，名目與有效期利率相同），不需要決定")
        elif res is None or not _moved(base, res):
            e.status, e.detail = "not_load_bearing", "把錨點的選擇翻過來重跑，換一組輸入也一樣，答案完全沒變。這條宣告錨在不影響答案的程式碼上"
        elif e.source == "assumed" and re.search(ax.cues, question, re.I):
            e.status, e.detail = "review", f"宣告為 AI 自己假設，但題目其實談到了{ax.label}"
        elif e.source == "assumed":
            e.status, e.detail = "assumed", "會改變答案，題目沒有說，需要人決定" + probe_note
        else:
            e.status, e.detail = "verified", "翻轉後答案改變，宣告確實承重" + probe_note

    silent = []
    for s in silent_candidates:
        ax = VOCAB[s.axis]
        target = ax.flip_to(s.current)
        res = by_job.get(("silent", json.dumps([s.k, target])))
        if res is None or not _moved(base, res):
            continue
        options = [{"choice": s.current, "label": ax.choices[s.current], "value": answer, "current": True},
                   {"choice": target, "label": ax.choices[target], "value": val(res), "current": False}]
        for alt in ax.choices:
            if alt not in (s.current, target):
                r = by_job.get(("silent_option", json.dumps([s.k, alt])))
                options.append({"choice": alt, "label": ax.choices[alt], "value": val(r), "current": False})
        silent.append({"id": s.id, "axis": s.axis, "label": ax.label, "line": s.line, "snippet": s.snippet,
                       "current": s.current, "current_label": ax.choices[s.current], "options": options,
                       "detail": f"第 {s.line} 行的{ax.label}會改變答案，但帳本沒有交代"})

    card = None if format_error else (_card_checks(code, base.get("inputs"), card_id) if card_id else None)
    if base.get("inputs") is None:
        notes.append("程式沒有 INPUTS，無法檢查數字是否來自題目")
    return {
        "answer": answer,
        "inputs": base.get("inputs"),
        "grounding": ground_inputs(base.get("inputs"), question, human_ids),
        "format_error": format_error,
        "entries": [e.__dict__ for e in entries],
        "rejected": rejected,
        "silent": silent,
        "card": card,
        "notes": notes,
        "reruns": len(variants),
        "anchor_lines": sorted({ln for e in entries if e.span for ln in range(e.span[0], e.span[1] + 1)}),
        "silent_lines": sorted({x["line"] for x in silent}),
    }


def _signature_error(code: str, card_id: str) -> str | None:
    """The card's invariants call solve() by name, so a program that names it otherwise (or takes
    other arguments) cannot be checked by the black-box layer at all: that is a format error."""
    try:
        from harness_demo.cards import CARDS
    except Exception:
        return None
    card = CARDS.get(card_id)
    if card is None:
        return None
    want = re.findall(r"\w+", card["signature"].split("(", 1)[1].rsplit(")", 1)[0])
    fn = next((n for n in ast.parse(code).body if isinstance(n, ast.FunctionDef) and n.name == "solve"), None)
    if fn is None:
        names = [n.name for n in ast.parse(code).body if isinstance(n, ast.FunctionDef)]
        return f"卡片要求 {card['signature']}，程式卻沒有 solve()" + (f"（寫成了 {', '.join(names)}）" if names else "")
    got = [a.arg for a in fn.args.args]
    if got != want:
        return f"卡片要求 {card['signature']}，程式寫成 solve({', '.join(got)})"
    return None


def _card_checks(code: str, inputs: dict | None, card_id: str) -> dict | None:
    """The black-box layer: the harness card's pre/post/meta invariants on this program's solve()."""
    try:
        from harness_demo import sandbox as hsandbox
        from harness_demo.cards import CARDS
    except Exception as exc:  # the ledger still works without the harness
        return {"id": card_id, "available": False, "error": f"{type(exc).__name__}: {exc}", "checks": [], "ok": None}
    card = CARDS.get(card_id)
    if card is None or not inputs:
        return None
    invs = [i for i in card["invariants"] if i["kind"] in ("pre", "post", "meta")]
    res = hsandbox.run(code, inputs, invs)
    checks = []
    for inv in invs:
        c = (res.get("checks") or {}).get(inv["id"], {"ok": False, "error": res.get("error") or "沒有執行"})
        checks.append({"id": inv["id"], "kind": inv["kind"], "text": inv["text"], "ok": bool(c["ok"]), "error": c.get("error")})
    return {"id": card_id, "title": card["title"], "available": True, "fixed": [f["text"] for f in card.get("fixed", [])],
            "checks": checks, "ok": res.get("ok", False) and all(c["ok"] for c in checks), "error": res.get("error")}


# ---------------------------------------------------------------------------
# Human actions: deterministic edits, replayed from the original program
# ---------------------------------------------------------------------------

class ActionError(ValueError):
    pass


def _strip_rounding(code: str) -> tuple[str, int]:
    """Remove every rounding site. "No rounding" is a claim about the whole program (it is checked
    by absence), so a person choosing it must not leave a second round() elsewhere, e.g. in a
    zero-rate branch, that would make the claim false."""
    removed = 0
    while removed < 50:
        rs = [s for s in sites(code) if s.axis == "rounding"]
        if not rs:
            break
        s = max(rs, key=lambda s: (s.line, s.node.col_offset))  # innermost and last first, re-parse each time
        code = _replace(code, s.node, s.parent, s.node.args[0])
        removed += 1
    return code, removed


def apply_action(code: str, human_ids: set[str], action: dict) -> tuple[str, set[str], str]:
    kind = action.get("type")
    role = action.get("role")
    if role not in SOURCES_HUMAN:
        raise ActionError("role 必須是 user 或 reviewer")
    entries = extract(code) or []
    if kind in ("approve", "change"):
        did = str(action.get("decision", ""))
        idx = int(did[2:]) - 1 if re.fullmatch(r"D-\d{2}", did) else -1
        if not 0 <= idx < len(entries):
            raise ActionError(f"沒有 {did} 這條宣告")
        e = entries[idx]
        ax = VOCAB.get(e.get("axis"))
        if ax is None:
            raise ActionError(f"{did} 的慣例軸不在詞彙表內")
        if kind == "approve":
            e["source"] = role
            note = f"{ROLE_LABELS[role]}同意 {did} {ax.label}：{ax.choices.get(e.get('choice'), e.get('choice'))}"
        else:
            target = str(action.get("choice", ""))
            if target not in ax.choices:
                raise ActionError(f"{ax.label} 沒有 {target} 這個選項")
            if e["axis"] == "rounding" and target == "none":
                code, removed = _strip_rounding(code)
                e["anchor"], e["choice"], e["source"] = "", target, role
                note = f"{ROLE_LABELS[role]}把 {did} 四捨五入改成不四捨五入，程式裡 {removed} 處 round() 全部移除"
                return _with_decisions(code, entries), human_ids | {did}, note
            body = _without_decisions(code)
            span = locate_anchor(e.get("anchor", ""), body) if e.get("anchor") else None
            if span is None:
                raise ActionError(f"{did} 的錨點找不到，無法改寫")
            mine, _ = _entry_sites(code, sites(code), e["axis"], span)
            if not mine:
                raise ActionError(f"{did} 的錨點沒有可以改寫的位置")
            # edit bottom-up so earlier offsets stay valid
            for s in sorted(mine, key=lambda s: (s.line, s.node.col_offset), reverse=True):
                new = ax.retarget(s.node, target)
                if new is None and s.current != target:
                    raise ActionError(f"{did} 無法改成 {ax.choices[target]}")
                if new is not None:
                    old_seg = s.snippet
                    code = _replace(code, s.node, s.parent, new)
                    new_seg = ast.unparse(new)
                    anchor = e.get("anchor", "")
                    e["anchor"] = anchor.replace(old_seg, new_seg) if old_seg in anchor else new_seg
            e["choice"], e["source"] = target, role
            note = f"{ROLE_LABELS[role]}把 {did} {ax.label}改成{ax.choices[target]}，程式依同一個運算子改寫"
        human_ids = human_ids | {did}
        return _with_decisions(code, entries), human_ids, note
    if kind == "set_input":
        # a person supplies (or confirms) a number the question does not state
        name = str(action.get("name", ""))
        raw = str(action.get("value", "")).strip().replace(",", "")
        found = _input_value_node(code, name)
        if found is None:
            raise ActionError(f"INPUTS 裡沒有 {name}")
        node, parent = found
        pct = raw.endswith(("%", "％"))
        try:
            num = float(raw.rstrip("%％"))
        except ValueError:
            raise ActionError(f"{raw} 不是數字") from None
        if not math.isfinite(num) or len(raw) > 24:
            raise ActionError(f"{raw} 不是可用的數字")
        # keep the program's own form: a value written as p / 100 stays p / 100, so the rate_unit
        # declaration anchored on it still points at real code
        if _rec_rate_unit(node) == "decimal":
            new = ast.BinOp(_num(num if pct else num * 100), ast.Div(), _num(100))
        else:
            new = _num(num / 100 if pct else num)
        old_seg = ast.get_source_segment(code, node) or ast.unparse(node)
        code = _replace(code, node, parent, new)
        new_seg = ast.unparse(new)
        for e in entries:
            if old_seg and old_seg in str(e.get("anchor", "")):
                e["anchor"] = e["anchor"].replace(old_seg, new_seg)
        note = f"使用者提供 {name} = {new_seg}"
        return _with_decisions(code, entries), human_ids | {f"IN:{name}"}, note
    if kind == "declare":
        sid = str(action.get("site", ""))
        site = next((s for s in sites(code) if s.id == sid), None)
        if site is None:
            raise ActionError(f"沒有 {sid} 這個位置")
        ax = VOCAB[site.axis]
        target = str(action.get("choice", site.current))
        if target not in ax.choices:
            raise ActionError(f"{ax.label} 沒有 {target} 這個選項")
        anchor = site.snippet
        if site.axis == "rounding" and target == "none":
            code, _ = _strip_rounding(code)
            anchor = ""
        elif target != site.current:
            new = ax.retarget(site.node, target)
            if new is None:
                raise ActionError(f"無法改成 {ax.choices[target]}")
            code = _replace(code, site.node, site.parent, new)
            anchor = ast.unparse(new)
        entries.append({"axis": site.axis, "choice": target, "source": role, "anchor": anchor})
        did = f"D-{len(entries):02d}"
        note = f"{ROLE_LABELS[role]}替第 {site.line} 行補上宣告 {did}：{ax.label}{ax.choices[target]}"
        return _with_decisions(code, entries), human_ids | {did}, note
    raise ActionError(f"不認得的操作 {kind}")


# ---------------------------------------------------------------------------
# The case runner and the output envelope (vq.assurance/v0)
# ---------------------------------------------------------------------------

EXIT_TEXT = {
    "answer": "回答",
    "clarify": "需要人決定",
    "reject": "程式退件",
    "abstain": "拒答",
}


def run_case(case: dict, actions: list[dict] | None = None, live: dict | None = None) -> dict:
    """Replay the actions on the case's program and check the result. `live` marks a program written
    by Gemini (ledger_live.py): it carries the call count and whether a rewrite is still allowed."""
    actions = list(actions or [])[:MAX_ACTIONS]
    program = case["program"]
    code, human_ids, log = program["code"], set(), []
    retried = False
    for a in actions:
        if a.get("type") == "retry":
            if not case.get("retry") or retried:
                raise ActionError("這個例子沒有重寫版本")
            code, human_ids, retried = case["retry"]["code"], set(), True
            log.append({"action": a, "note": "AI 依退件理由重寫程式（示範模式載入預先寫好的重寫版本）"})
            continue
        code, human_ids, note = apply_action(code, human_ids, a)
        log.append({"action": a, "note": note})

    ev = json.loads(_evaluate_cached(code, case["question"], json.dumps(sorted(human_ids)), case.get("card")))
    return _envelope(case, code, ev, log, retried, live)


def _envelope(case: dict, code: str, ev: dict, log: list, retried: bool, live: dict | None = None) -> dict:
    out: dict[str, Any] = {
        "schema": "vq.assurance/v0",
        "tier": "whitebox",
        "mode": "live" if live else "scripted",
        "case": {k: case.get(k) for k in ("id", "title", "question", "unit", "display", "story")},
        "program": {"code": code, "sha256": hashlib.sha256(code.encode()).hexdigest(),
                    "anchor_lines": ev.get("anchor_lines", []), "silent_lines": ev.get("silent_lines", []),
                    "retried": retried},
        "log": log,
        "retry_available": bool(live["can_retry"]) if live else (bool(case.get("retry")) and not retried),
        "audit": {"model_calls": live["model_calls"] if live else 0, "model": live.get("model") if live else None,
                  "reruns": ev.get("reruns", 0), "time": dt.datetime.now().isoformat(timespec="seconds")},
        "not_checked": [
            "數字填進哪個欄位：只檢查每個數字在題目裡找得到，不檢查 5,000 是不是被當成正確的那個量",
            "詞彙表以外的慣例軸，例如稅、手續費、日數基礎",
        ],
    }
    if "crash" in ev:
        out.update(exit="reject", exit_label=EXIT_TEXT["reject"], headline="程式退件：無法執行", text=ev["crash"], value=None,
                   format_error=ev.get("format_error"),
                   current_output=None, grounding=[],
                   ledger=[], rejected=ev.get("rejected", []), silent=[], card=None, questions=[], readings=[],
                   checks=[])
        return out

    entries = ev["entries"]
    ledger = []
    for e in entries:
        ax = VOCAB[e["axis"]]
        ledger.append({
            "id": e["id"], "axis": e["axis"], "label": ax.label, "choice": e["choice"],
            "choice_label": ax.choices[e["choice"]], "source": e["source"], "source_label": SOURCE_LABELS[e["source"]],
            "quote": e["quote"], "anchor": e["anchor"], "lines": e["span"], "status": e["status"],
            "status_label": STATUS_LABELS[e["status"]], "detail": e["detail"], "flip": e["flip"],
            "decider": ax.decider, "options": e["options"],
        })
    card = ev["card"]
    hard = [x for x in ledger if x["status"] in ("contradicted", "not_load_bearing", "unverifiable")]
    pending = [x for x in ledger if x["status"] in ("assumed", "review")]
    questions = [{"id": x["id"], "kind": "review" if x["status"] == "review" else "decision", "axis": x["axis"],
                  "label": x["label"], "decider": x["decider"], "prompt": x["detail"], "options": x["options"]}
                 for x in pending]
    questions += [{"id": s["id"], "kind": "silent", "axis": s["axis"], "label": s["label"],
                   "decider": VOCAB[s["axis"]].decider, "prompt": s["detail"], "options": s["options"]}
                  for s in ev["silent"]]
    grounding = ev.get("grounding") or []
    questions += [{"id": f"IN:{g['name']}", "kind": "input", "axis": None, "label": f"輸入 {g['name']}",
                   "decider": "user", "name": g["name"], "current_value": g["value"],
                   "prompt": f"程式用了 {g['name']} = {g['value']:g}，但題目裡找不到這個數字。請提供，或確認這個值。",
                   "options": []}
                  for g in grounding if not g["grounded"]]
    card_failed = bool(card and card.get("available") and not card.get("ok"))

    if ev["rejected"] or hard or ev.get("format_error"):
        reasons = ([f"格式：{ev['format_error']}"] if ev.get("format_error") else []) + \
                  [f"{r['id']}：{r['reason']}" for r in ev["rejected"]] + [f"{x['id']} {x['label']}：{x['detail']}" for x in hard]
        exit_, headline, text = "reject", "程式退件：帳本和程式對不上", "；".join(reasons)
    elif questions:
        exit_ = "clarify"
        headline = f"需要人決定 {len(questions)} 件事"
        text = "這些決定會改變答案，但題目沒有說清楚，或程式沒有交代。決定之後程式會依同一個運算子改寫並重跑。"
        if card_failed:
            text += " 目前的寫法也沒有通過卡片的不變量。"
    elif card_failed:
        failed = [c["text"] for c in card["checks"] if not c["ok"]]
        exit_, headline = "abstain", "拒答：卡片無法驗證這個讀法"
        text = "每個決定都有來源，但程式違反卡片的不變量：" + "；".join(failed)
    else:
        exit_, headline = "answer", "回答：每個會改變答案的決定都有來源"
        text = "帳本每一條都承重、沒有矛盾、沒有沉默決策" + ("，卡片的不變量也全部通過。" if card else "。")

    readings = [{"axis": x["axis"], "label": x["label"], "choice": x["choice"], "choice_label": x["choice_label"],
                 "decided_by": x["source"], "decided_by_label": x["source_label"], "quote": x["quote"] or None,
                 "anchor": x["anchor"] or None, "lines": x["lines"]} for x in ledger]
    checks = [{"id": f"ledger.{x['id']}", "kind": "ledger", "passed": x["status"] in ("verified", "absent_verified", "no_effect"),
               "status": x["status"]} for x in ledger]
    checks += [{"id": f"ledger.silent.{s['id']}", "kind": "silent", "passed": False} for s in ev["silent"]]
    checks += [{"id": f"inputs.{g['name']}", "kind": "grounding", "passed": g["grounded"]} for g in grounding]
    if card and card.get("available"):
        checks += [{"id": f"card.{c['id']}", "kind": c["kind"], "passed": c["ok"]} for c in card["checks"]]

    out.update(exit=exit_, exit_label=EXIT_TEXT[exit_], headline=headline, text=text,
               value=ev["answer"] if exit_ == "answer" else None, current_output=ev["answer"],
               unit=case.get("unit"), inputs=ev.get("inputs"), grounding=grounding, format_error=ev.get("format_error"),
               ledger=ledger, rejected=ev["rejected"],
               silent=ev["silent"], card=card, questions=questions, readings=readings, checks=checks,
               notes=ev["notes"])
    return out
