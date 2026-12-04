"""White box, live mode: Gemini writes the program and its decision ledger.

One model call picks the card (or none) and writes the program in the house format. Everything
after that is the same deterministic engine as the scripted cases (ledger.py): gate, flips,
grounding, card invariants, and human actions applied as operator edits. A rejected program
may be rewritten once, with the rejection reasons as feedback; that is the second and last call.

The program travels with the client between requests, signed with an HMAC derived from the
server's Gemini key. Only a program this server generated (and signed) is ever executed, so
the endpoint cannot be used to run arbitrary code, and the server keeps no session state
(the service runs several workers on up to three instances).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
import time
from collections import deque

from . import ledger

MODEL = os.environ.get("WHITEBOX_MODEL", "gemini-2.5-flash")
MAX_QUESTION_CHARS = 300
MAX_CODE_CHARS = 6000
MAX_ATTEMPTS = 2          # first program + one rewrite
PER_IP_HOUR = int(os.environ.get("WHITEBOX_LIVE_PER_IP_HOUR", 12))
PER_DAY = int(os.environ.get("WHITEBOX_LIVE_PER_DAY", 150))

CARD_META = {
    "annuity_fv": {"unit": "元", "display": "money", "title": "定期定額終值"},
    "loan_pmt": {"unit": "元／月", "display": "money", "title": "房貸月付"},
    "cagr": {"unit": "年化", "display": "percent", "title": "年均成長率"},
    "npv": {"unit": "元", "display": "money", "title": "淨現值"},
}

PROMPT = """You write a small Python program that answers a personal-finance question, in a strict
house format. An external checker verifies every financial convention your program chooses by
flipping the code that implements it and re-running the program. It never reads explanations.

Question (verbatim): {question}

Step 1. Pick the ONE card whose solve() fits the question, or "none" if no card fits. The card names
below are card ids, NOT function names: the function is always named solve.
- annuity_fv: solve(pmt, annual_rate, years, freq). Future value in 元 of equal deposits.
  pmt per deposit, annual_rate as a decimal, years, freq = deposits per year (1, 2, 4 or 12).
- loan_pmt: solve(principal, annual_rate, years). Level monthly payment of an amortising loan.
- cagr: solve(start_value, end_value, years). Average annual growth rate, returned as a decimal.
- npv: solve(initial, cash_flow, years, rate). Outlay today, equal cash_flow each year, NPV in 元.

Step 2. Write the program, in this order (the function MUST be named solve, with exactly the
card's arguments in that order; the checker calls solve() by name):
1. DECISIONS = [...] as the FIRST statement: a literal list with one entry per convention your code
   chooses, on these axes only (axis: allowed choices):
     rate_unit: decimal | percent        how a percentage from the question enters INPUTS
     periodic_rate: nominal | effective  annual rate to per-period rate
     payment_timing: end | begin         payments or cash flows at the end or the start of each period
     compounding: discrete | continuous  for growth rates
     rounding: none | integer | cents
   Each entry: {{"axis": ..., "choice": ..., "source": "instruction" or "assumed",
   "quote": the exact words of the question that settle it (only when source is "instruction"),
   "anchor": an exact substring of your code, outside DECISIONS, that implements the choice}}.
   Use "instruction" only when the question's own words settle the choice, and copy those words
   exactly. Otherwise use "assumed"; that is expected. Never use any other source.
   Declare rate_unit only when the question states a rate as a percentage; if it gives no rate, do not
   declare rate_unit. A rate the question writes as a percentage (年利率 2%) settles rate_unit: declare it as
   {{"axis": "rate_unit", "choice": "decimal", "source": "instruction", "quote": "年利率 2%", "anchor": "2 / 100"}}
   with the quote copied from the question and the anchor exactly as written in INPUTS.
   Every entry needs an anchor, copied character for character from your code.
   Declare only conventions your code actually implements in one of the forms below. npv and cagr
   use the annual rate directly, so they have no periodic_rate; do not declare it for them.
   solve() must also work when the rate is 0 (for loan_pmt: return principal / n).
2. `import math` only if needed. No other module is available.
3. def solve(...) with exactly the card's signature.
4. INPUTS = dict(...) with every argument of solve, using only numbers stated in the question.
   Write a percentage p% as p / 100. Do not invent a number the question does not give; if one is
   missing, still write your best value, and the checker will ask the user.
5. ANSWER = solve(**INPUTS)

Write each convention in a form the checker can flip:
- per-period rate: `annual_rate / freq` or `annual_rate / 12` (nominal);
  `(1 + annual_rate) ** (1 / freq) - 1` (effective)
- payment timing: a sum over periods, e.g.
  `sum(pmt * (1 + r) ** (n - k) for k in range(1, n + 1))` (end) or `... for k in range(0, n))` (begin);
  `sum(cash_flow / (1 + rate) ** t for t in range(1, years + 1))` (end) or `range(0, years)` (begin).
  An accumulating loop is also accepted: `fv = (fv + pmt) * (1 + r)` (begin) or `fv = fv * (1 + r) + pmt`
  (end), written as ONE assignment; anchor payment_timing on that assignment.
  A closed-form loan payment formula is fine for loan_pmt; then do not declare payment_timing.
- compounding: `(end_value / start_value) ** (1 / years) - 1` (discrete) or
  `math.log(end_value / start_value) / years` (continuous)
- rounding: do not round unless the question asks for it; if you do, `round(x)` or `round(x, 2)`
An anchor that does not change the answer when flipped is rejected, and a convention you use
without declaring it will be found.
{feedback}
Return JSON only: {{"card": "<annuity_fv | loan_pmt | cagr | npv | none>", "code": "<the full program>"}}
"""

FEEDBACK = """
Your previous program for this question was REJECTED by the checker. Reasons:
{reasons}
Previous program:
```python
{code}
```
Write a corrected program. Keep conventions you had, unless a reason says the code contradicts them.
"""


class LiveError(RuntimeError):
    pass


# ---------------------------------------------------------------- signing

def _key() -> bytes:
    from harness_demo.providers import _load_key

    secret = _load_key()
    if not secret:
        raise LiveError("即時模式需要 GEMINI_API_KEY")
    return hashlib.sha256(b"vq-whitebox-live:" + secret.encode()).digest()


def _payload(token: dict) -> bytes:
    return json.dumps([token.get("question"), token.get("card"), token.get("code"), token.get("attempt"),
                       token.get("model_calls")], ensure_ascii=False).encode()


def sign(token: dict) -> dict:
    return {**token, "sig": hmac.new(_key(), _payload(token), hashlib.sha256).hexdigest()}


def verify(token: dict | None) -> dict:
    if not isinstance(token, dict):
        raise LiveError("缺少程式憑證")
    good = hmac.new(_key(), _payload(token), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good, str(token.get("sig", ""))):
        raise LiveError("程式憑證不符：只有這台伺服器產生的程式能被執行")
    return token


# ---------------------------------------------------------------- quota

_hits: dict[str, deque] = {}
_day = {"date": "", "count": 0}
_lock = threading.Lock()


def quota_error(ip: str) -> str | None:
    now, today = time.time(), time.strftime("%Y-%m-%d")
    with _lock:
        if _day["date"] != today:
            _day.update(date=today, count=0)
        if _day["count"] >= PER_DAY:
            return "今天的即時模式額度已用完，請改用示範例子，或明天再試。"
        q = _hits.setdefault(ip, deque())
        while q and now - q[0] > 3600:
            q.popleft()
        if len(q) >= PER_IP_HOUR:
            return f"即時模式每小時最多 {PER_IP_HOUR} 次，請稍後再試，或先看示範例子。"
        q.append(now)
        _day["count"] += 1
    return None


# ---------------------------------------------------------------- generation

def available() -> bool:
    try:
        from harness_demo.providers import live_available
    except Exception:
        return False
    return live_available()


def _call(question: str, feedback: str = "") -> dict:
    from harness_demo.providers import _ask

    text = _ask(PROMPT.format(question=question, feedback=feedback), temperature=0.2, as_json=True)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise LiveError("模型沒有回傳 JSON") from None
        data = json.loads(m.group(0))
    card = str(data.get("card", "none")).strip()
    code = str(data.get("code", "") or "")
    code = re.sub(r"^```(?:python)?\n|```\s*$", "", code.strip()) + "\n"
    if card != "none" and card not in CARD_META:
        card = "none"
    if len(code) > MAX_CODE_CHARS:
        raise LiveError("模型寫的程式太長")
    return {"card": card, "code": code}


def case_for(token: dict) -> dict:
    meta = CARD_META[token["card"]]
    return {"id": "live", "title": f"即時 Gemini · {meta['title']}", "tag": "即時", "question": token["question"],
            "card": token["card"], "unit": meta["unit"], "display": meta["display"],
            "story": "程式與帳本由 Gemini 現場撰寫。之後的翻轉、重跑、檢查與你的每個決定，都由確定性程式執行，不再呼叫模型。",
            "program": {"code": token["code"]}}


def out_of_scope(question: str, model_calls: int) -> dict:
    return {"schema": "vq.assurance/v0", "tier": "whitebox", "mode": "live",
            "case": {"id": "live", "title": "即時 Gemini", "question": question, "unit": None, "display": "money",
                     "story": ""},
            "exit": "abstain", "exit_label": "拒答", "headline": "拒答：不在白盒目前的四種題型內",
            "text": "白盒 v0 只驗證定期定額終值、房貸月付、年均成長率、淨現值四種計算。這題不屬於其中任何一種，系統不寫程式、不給數字。",
            "value": None, "questions": [], "ledger": [], "silent": [], "rejected": [], "readings": [], "checks": [],
            "program": None, "log": [], "retry_available": False,
            "audit": {"model_calls": model_calls, "model": MODEL, "reruns": 0}}


def generate(question: str) -> tuple[dict, dict | None]:
    """(envelope, signed token or None)."""
    got = _call(question)
    if got["card"] == "none":
        return out_of_scope(question, 1), None
    token = sign({"question": question, "card": got["card"], "code": got["code"], "attempt": 1, "model_calls": 1})
    return evaluate(token, []), token


def evaluate(token: dict, actions: list[dict]) -> dict:
    live = {"can_retry": token["attempt"] < MAX_ATTEMPTS, "model_calls": token["model_calls"], "model": MODEL}
    env = ledger.run_case(case_for(token), actions, live=live)
    env["retry_available"] = _needs_rewrite(env) and token["attempt"] < MAX_ATTEMPTS
    return env


def _card_failures(env: dict) -> list[str]:
    card = env.get("card") or {}
    return ([f"{c['id']} ({c['text']})" + (f", error: {c['error']}" if c.get("error") else "")
             for c in card.get("checks", []) if not c["ok"]] if card.get("available") else [])


def _needs_rewrite(env: dict) -> bool:
    """A rejected program, or one the black-box card catches (a bug, e.g. dividing by zero at 0%)."""
    return env["exit"] == "reject" or bool(_card_failures(env))


def rewrite(token: dict) -> tuple[dict, dict]:
    if token["attempt"] >= MAX_ATTEMPTS:
        raise LiveError("已經重寫過一次")
    current = evaluate(token, [])
    if not _needs_rewrite(current):
        raise LiveError("只有被退件或沒通過卡片的程式需要重寫")
    raw = ledger.extract(token["code"]) or []
    reasons = []
    for r in current.get("rejected", []):
        idx = int(r["id"][2:]) - 1
        d = raw[idx] if 0 <= idx < len(raw) and isinstance(raw[idx], dict) else {}
        hint = (f' Your anchor was "{d.get("anchor", "")}". Copy an exact substring of the code outside DECISIONS,'
                ' for example the expression itself (such as `3 / 100`).') if "錨點" in r["reason"] else ""
        reasons.append(f"- {r['id']} ({r.get('axis')}): rejected by the gate: {r['reason']}.{hint}")
    reasons += [f"- {x['id']} ({x['axis']}, anchor `{x['anchor']}`): {x['status']}: {x['detail']}"
                for x in current.get("ledger", []) if x["status"] in ("contradicted", "not_load_bearing", "unverifiable")]
    if any(x["status"] == "unverifiable" for x in current.get("ledger", [])):
        reasons.append("- an unverifiable declaration: if your code does not make that choice, delete the declaration;"
                       " if it does, write it in one of the listed forms and anchor on it.")
    if any("error: ZeroDivisionError" in f for f in _card_failures(current)):
        reasons.append("- solve() divides by zero when the rate is 0: handle rate == 0 explicitly.")
    if any(x["axis"] == "payment_timing" and x["status"] == "unverifiable" for x in current.get("ledger", [])):
        reasons.append("- payment timing cannot be flipped in this form. Write it as "
                       "`sum(pmt * (1 + r) ** (n - k) for k in range(...))` so that k is used, or as ONE assignment "
                       "`fv = (fv + pmt) * (1 + r)` / `fv = fv * (1 + r) + pmt` inside the loop, and anchor on it.")
    reasons += [f"- line {sv['line']} `{sv['snippet']}` changes the answer ({sv['axis']}) but no declaration covers it."
                " Declare it with that expression as the anchor." for sv in current.get("silent", [])]
    if current.get("format_error"):
        reasons.insert(0, f"- format: {current['format_error']}. The function must be named solve with exactly the card's arguments.")
    if current.get("headline", "").endswith("無法執行"):
        reasons.append(f"- the program did not run: {current.get('text', '')}")
    reasons += [f"- card invariant failed: {t}" for t in _card_failures(current)]
    if not reasons:
        reasons = [f"- {current.get('headline', '')}: {current.get('text', '')}"]
    got = _call(token["question"], FEEDBACK.format(reasons="\n".join(reasons), code=token["code"]))
    if got["card"] == "none":
        got["card"] = token["card"]
    new = sign({"question": token["question"], "card": got["card"], "code": got["code"],
                "attempt": token["attempt"] + 1, "model_calls": token["model_calls"] + 1})
    env = evaluate(new, [])
    env["log"] = [{"action": {"type": "retry"}, "note": "Gemini 依退件理由重寫了一次程式：" + "；".join(r[2:] for r in reasons)}]
    return env, new
