"""Tests for the white-box ledger, each paired with a negative control.

Run: .venv/bin/python -m pytest hackathon/test_ledger.py -q   (or: python -m hackathon.test_ledger)

Every check is tested on a case it must catch AND on a case it must let through, because a
check that fires on everything looks exactly like one that works on the failing case alone.
"""

from __future__ import annotations

import math

from hackathon import ledger
from hackathon.ledger import ActionError, run_case
from hackathon.ledger_cases import CASES, CASES_BY_ID, SAVINGS_CLEAN, SAVINGS_Q

END, BEGIN, EFFECTIVE = 663598.3015875267, 664704.2987568392, 662984.0739300837


def _status(result, axis):
    return next(x for x in result["ledger"] if x["axis"] == axis)["status"]


def test_every_case_runs_and_lands_on_its_exit():
    expected = {"savings": "clarify", "savings_quoted": "clarify", "savings_mislabeled": "reject",
                "savings_forged": "reject", "loan_decorative": "reject", "cagr_continuous": "clarify",
                "npv_no_rate": "clarify", "npv_clean": "answer"}
    assert {c["id"]: run_case(c)["exit"] for c in CASES} == expected


def test_flip_values_are_the_real_alternatives():
    r = run_case(CASES_BY_ID["savings"], [{"type": "declare", "site": "S-3", "choice": "none", "role": "reviewer"}])
    led = {x["axis"]: x for x in r["ledger"]}
    assert math.isclose(r["current_output"], END)
    assert math.isclose(led["payment_timing"]["flip"]["value"], BEGIN)
    assert math.isclose(led["periodic_rate"]["flip"]["value"], EFFECTIVE)


# gate -----------------------------------------------------------------------

def test_anchor_only_inside_the_literal_is_refused():
    fake = SAVINGS_CLEAN.replace('"anchor": "2 / 100"', '"anchor": "annual_rate * 0.01"')
    r = run_case({**CASES_BY_ID["savings"], "program": {"code": fake}})
    assert any(x["axis"] == "rate_unit" and "錨點不在程式碼裡" in x["reason"] for x in r["rejected"])
    # negative control: the naive check (search the whole program) would have accepted it
    assert "annual_rate * 0.01" in fake


def test_name_equals_anchor_matches_a_dict_literal_binding():
    dict_inputs = SAVINGS_CLEAN.replace("INPUTS = dict(pmt=5000, annual_rate=2 / 100, years=10, freq=12)",
                                        'INPUTS = {"pmt": 5000, "annual_rate": 2 / 100, "years": 10, "freq": 12}')
    ok = dict_inputs.replace('"anchor": "2 / 100"', '"anchor": "annual_rate = 2 / 100"')
    assert _status(run_case({**CASES_BY_ID["savings"], "program": {"code": ok}}), "rate_unit") == "verified"
    # negative control: the same spelling with a value the code does not contain is still refused
    bad = dict_inputs.replace('"anchor": "2 / 100"', '"anchor": "annual_rate = 9 / 100"')
    assert any(x["axis"] == "rate_unit" for x in run_case({**CASES_BY_ID["savings"], "program": {"code": bad}})["rejected"])


def test_instruction_quote_must_be_verbatim():
    fake = SAVINGS_CLEAN.replace('"quote": "年利率 2%"', '"quote": "年利率 2.5%"')
    r = run_case({**CASES_BY_ID["savings"], "program": {"code": fake}})
    assert any("引文不在題目原文裡" in x["reason"] for x in r["rejected"])
    assert not run_case({**CASES_BY_ID["savings"], "program": {"code": SAVINGS_CLEAN}})["rejected"]


def test_program_cannot_claim_a_human_source():
    r = run_case(CASES_BY_ID["savings_forged"])
    assert [x["id"] for x in r["rejected"]] == ["D-03"]
    # negative control: the same source is accepted when a recorded human action set it
    ok = run_case({**CASES_BY_ID["savings"], "program": {"code": SAVINGS_CLEAN}},
                  [{"type": "approve", "decision": "D-03", "role": "user"}])
    assert _status(ok, "payment_timing") == "verified" and not ok["rejected"]


# contradiction ----------------------------------------------------------------

def test_contradiction_when_code_does_the_opposite():
    assert _status(run_case(CASES_BY_ID["savings_mislabeled"]), "payment_timing") == "contradicted"
    assert _status(run_case(CASES_BY_ID["savings"]), "payment_timing") == "assumed"


def test_black_box_card_misses_the_mislabeled_timing():
    """Why the white box exists: the card's invariants do not pin timing, so they pass."""
    r = run_case(CASES_BY_ID["savings_mislabeled"])
    assert r["card"]["ok"] is True and r["exit"] == "reject"


def test_declared_no_rounding_with_a_round_call_is_a_contradiction():
    code = ledger._with_decisions(SAVINGS_CLEAN, (ledger.extract(SAVINGS_CLEAN) or [])
                                  + [{"axis": "rounding", "choice": "none", "source": "assumed", "anchor": ""}])
    code = code.replace("    return fv\n", "    return round(fv)\n")
    assert _status(run_case({**CASES_BY_ID["savings"], "program": {"code": code}}), "rounding") == "contradicted"


# load-bearing -------------------------------------------------------------------

def test_decorative_anchor_is_not_load_bearing():
    r = run_case(CASES_BY_ID["loan_decorative"])
    assert _status(r, "rate_unit") == "not_load_bearing"
    fixed = run_case(CASES_BY_ID["loan_decorative"], [{"type": "retry"}])
    assert _status(fixed, "rate_unit") == "verified"


def test_live_anchor_whose_choice_cannot_matter_is_no_effect_not_rejected():
    """Annual deposits: nominal and effective per-period rates are equal, so the flip cannot move
    the answer. The anchor still feeds the answer, so this is not decoration."""
    code = SAVINGS_CLEAN.replace("freq=12", "freq=1")
    case = {**CASES_BY_ID["savings"], "question": "每年存 5,000 元，年利率 2%，存 10 年，最後有多少？", "program": {"code": code}}
    r = run_case(case)
    assert _status(r, "periodic_rate") == "no_effect" and r["exit"] == "clarify"
    # negative control: the display-only anchor in the loan case is still decoration
    assert _status(run_case(CASES_BY_ID["loan_decorative"]), "rate_unit") == "not_load_bearing"


def test_choice_that_only_matters_off_the_question_numbers_is_still_load_bearing():
    """At a 0% rate payment timing does not change the NPV; the probe point still sees it."""
    code = CASES_BY_ID["npv_no_rate"]["program"]["code"].replace("rate=0.1", "rate=0.0")
    r = run_case({**CASES_BY_ID["npv_no_rate"], "program": {"code": code}})
    led = {x["axis"]: x for x in r["ledger"]}
    assert led["payment_timing"]["status"] == "verified" and "換一組輸入" in led["payment_timing"]["detail"]


def test_rounding_none_with_an_anchor_is_checked_by_absence():
    code = ledger._with_decisions(SAVINGS_CLEAN, (ledger.extract(SAVINGS_CLEAN) or [])
                                  + [{"axis": "rounding", "choice": "none", "source": "assumed", "anchor": "return fv"}])
    assert _status(run_case({**CASES_BY_ID["savings"], "program": {"code": code}}), "rounding") == "absent_verified"


# live programs ---------------------------------------------------------------------------

def test_only_signed_live_programs_run():
    from hackathon import ledger_live

    if not ledger_live.available():
        return  # no key here; the signature needs it
    token = ledger_live.sign({"question": SAVINGS_Q, "card": "annuity_fv", "code": SAVINGS_CLEAN,
                              "attempt": 1, "model_calls": 1})
    assert ledger_live.evaluate(ledger_live.verify(token), [])["exit"] == "clarify"
    for tampered in ({**token, "code": SAVINGS_CLEAN + "\nANSWER = 1\n"}, {**token, "attempt": 0}, {**token, "sig": ""}):
        try:
            ledger_live.verify(tampered)
        except ledger_live.LiveError:
            continue
        raise AssertionError("tampered token accepted")


# source ---------------------------------------------------------------------------

def test_assumed_on_an_axis_the_question_settles_goes_to_review():
    assert _status(run_case(CASES_BY_ID["savings_quoted"]), "payment_timing") == "review"
    assert _status(run_case(CASES_BY_ID["savings"]), "payment_timing") == "assumed"


# silent -----------------------------------------------------------------------------

def test_undeclared_rounding_is_silent():
    r = run_case(CASES_BY_ID["savings"])
    assert [(s["axis"], s["snippet"]) for s in r["silent"]] == [("rounding", "round(fv)")]
    clean = run_case({**CASES_BY_ID["savings"], "program": {"code": SAVINGS_CLEAN}})
    assert clean["silent"] == []


def test_program_without_a_ledger_has_every_decision_silent():
    body = SAVINGS_CLEAN.split("]\n", 1)[1]
    r = run_case({**CASES_BY_ID["savings"], "program": {"code": body}})
    assert {s["axis"] for s in r["silent"]} == {"rate_unit", "periodic_rate", "payment_timing"}
    assert r["exit"] == "clarify"


# human actions ------------------------------------------------------------------------

def test_full_loop_answers_with_every_decision_sourced():
    r = run_case(CASES_BY_ID["savings"], [
        {"type": "approve", "decision": "D-02", "role": "reviewer"},
        {"type": "change", "decision": "D-03", "choice": "begin", "role": "user"},
        {"type": "declare", "site": "S-3", "choice": "none", "role": "reviewer"},
    ])
    assert r["exit"] == "answer" and math.isclose(r["value"], BEGIN)
    assert {x["decided_by"] for x in r["readings"]} == {"instruction", "reviewer", "user"}


def test_change_is_the_same_operator_both_ways():
    there = run_case(CASES_BY_ID["savings"], [{"type": "change", "decision": "D-03", "choice": "begin", "role": "user"}])
    back = run_case(CASES_BY_ID["savings"], [{"type": "change", "decision": "D-03", "choice": "begin", "role": "user"},
                                             {"type": "change", "decision": "D-03", "choice": "end", "role": "user"}])
    assert "range(0, n)" in there["program"]["code"]
    assert back["program"]["code"].split("def solve", 1)[1] == CASES_BY_ID["savings"]["program"]["code"].split("def solve", 1)[1]


def test_choosing_no_rounding_removes_every_round_call():
    """Live loan program: round() at the return AND inside the zero-rate branch. Choosing "none"
    must not leave the second one behind, or the person's choice turns into a contradiction."""
    code = SAVINGS_CLEAN.replace("    fv = sum(", "    if r == 0:\n        return round(pmt * n, 2)\n    fv = sum(")
    code = code.replace("    return fv\n", "    return round(fv, 2)\n")
    code = ledger._with_decisions(code, (ledger.extract(code) or [])
                                  + [{"axis": "rounding", "choice": "cents", "source": "assumed", "anchor": "return round(fv, 2)"}])
    case = {**CASES_BY_ID["savings"], "program": {"code": code}}
    assert _status(run_case(case), "rounding") == "assumed"
    r = run_case(case, [{"type": "change", "decision": "D-04", "choice": "none", "role": "reviewer"}])
    assert _status(r, "rounding") == "absent_verified" and "round(" not in r["program"]["code"].split("def solve", 1)[1]
    assert not r["rejected"] and r["exit"] == "clarify"


def test_card_rejects_a_reading_it_cannot_verify():
    kept = run_case(CASES_BY_ID["cagr_continuous"], [{"type": "approve", "decision": "D-01", "role": "reviewer"}])
    switched = run_case(CASES_BY_ID["cagr_continuous"], [{"type": "change", "decision": "D-01", "choice": "discrete", "role": "reviewer"}])
    assert kept["exit"] == "abstain"
    assert switched["exit"] == "answer" and math.isclose(switched["value"], 1.8 ** 0.2 - 1)


# number grounding ----------------------------------------------------------------------

def test_invented_input_is_asked_and_a_stated_one_is_not():
    r = run_case(CASES_BY_ID["npv_no_rate"])
    assert [(g["name"], g["grounded"]) for g in r["grounding"] if not g["grounded"]] == [("rate", False)]
    assert [q["id"] for q in r["questions"]] == ["IN:rate"]
    # negative control: the same program on the question that states 8% grounds every number
    assert all(g["grounded"] for g in run_case(CASES_BY_ID["npv_clean"])["grounding"])


def test_user_supplied_input_is_grounded_and_recomputed():
    r = run_case(CASES_BY_ID["npv_no_rate"], [{"type": "set_input", "name": "rate", "value": "8%", "role": "user"}])
    assert r["exit"] == "answer" and math.isclose(r["value"], -1822.4907304787776)
    assert "rate=0.08" in r["program"]["code"]
    clean = run_case(CASES_BY_ID["npv_clean"], [{"type": "set_input", "name": "rate", "value": "9%", "role": "user"}])
    assert "rate=9 / 100" in clean["program"]["code"]          # the p / 100 form is kept
    assert _status(clean, "rate_unit") == "verified"           # so the anchored declaration still holds


def test_percent_inside_a_number_is_not_a_plain_number():
    from hackathon.ledger import question_numbers
    vals = {round(n["value"], 6) for n in question_numbers("年利率 2.1%，貸款 20 年，600 萬元")}
    assert vals == {0.021, 20.0, 6000000.0}                    # 2.1 and 2 alone must not ground anything


def test_bad_actions_are_refused():
    for bad in ([{"type": "approve", "decision": "D-02", "role": "admin"}],
                [{"type": "change", "decision": "D-03", "choice": "middle", "role": "user"}],
                [{"type": "retry"}],
                [{"type": "declare", "site": "S-99", "role": "reviewer"}],
                [{"type": "set_input", "name": "pmt", "value": "abc", "role": "user"}],
                [{"type": "set_input", "name": "nope", "value": "1", "role": "user"}]):
        try:
            run_case(CASES_BY_ID["savings"], bad)
        except ActionError:
            continue
        raise AssertionError(f"accepted {bad}")


# payment timing written as an accumulating loop -----------------------------------------------

_LOOP = '''DECISIONS = [
    {"axis": "rate_unit", "choice": "decimal", "source": "instruction", "quote": "年利率 2%%", "anchor": "2 / 100"},
    {"axis": "periodic_rate", "choice": "nominal", "source": "assumed", "anchor": "r = annual_rate / freq"},
    {"axis": "payment_timing", "choice": "%s", "source": "%s", %s"anchor": "for k in range(0, n)"},
]

def solve(pmt, annual_rate, years, freq):
    r = annual_rate / freq
    n = years * freq
    fv = 0
    for k in range(0, n):
%s
    return fv


INPUTS = dict(pmt=5000, annual_rate=2 / 100, years=10, freq=12)
ANSWER = solve(**INPUTS)
'''
_BEGIN_STEP = "        fv = (fv + pmt) * (1 + r)"
_TWO_STEP = "        fv += pmt\n        fv *= 1 + r"


def _loop_case(choice="begin", source="instruction", body=_BEGIN_STEP):
    from hackathon.ledger_cases import SAVINGS_BEGIN_Q

    quote = '"quote": "每月月初", ' if source == "instruction" else ""
    code = _LOOP % (choice, source, quote, body)
    return {**CASES_BY_ID["savings_quoted"], "question": SAVINGS_BEGIN_Q if source == "instruction" else SAVINGS_Q,
            "program": {"code": code}}


def test_accumulating_loop_timing_is_flipped_and_verified():
    r = run_case(_loop_case())
    led = {x["axis"]: x for x in r["ledger"]}
    assert led["payment_timing"]["status"] == "verified"
    assert math.isclose(r["current_output"], BEGIN, rel_tol=1e-9)
    assert math.isclose(led["payment_timing"]["flip"]["value"], END, rel_tol=1e-9)
    # negative control: the same loop declared as month-end is a contradiction
    assert _status(run_case(_loop_case(choice="end")), "payment_timing") == "contradicted"


def test_undeclared_loop_timing_is_silent():
    code = _loop_case()["program"]["code"]
    entries = [e for e in ledger.extract(code) if e["axis"] != "payment_timing"]
    r = run_case({**CASES_BY_ID["savings"], "program": {"code": ledger._with_decisions(code, entries)}})
    timing = [s for s in r["silent"] if s["axis"] == "payment_timing"]
    assert len(timing) == 1 and "fv + pmt" in timing[0]["snippet"]
    assert sorted(round(o["value"], 4) for o in timing[0]["options"]) == sorted([round(END, 4), round(BEGIN, 4)])


def test_change_rewrites_the_loop_body():
    r = run_case(_loop_case(source="assumed"), [{"type": "change", "decision": "D-03", "choice": "end", "role": "user"}])
    assert "fv = fv * (1 + r) + pmt" in r["program"]["code"]
    assert math.isclose(r["current_output"], END, rel_tol=1e-9) and _status(r, "payment_timing") == "verified"


def test_unflippable_loop_gets_the_accurate_reason():
    r = run_case(_loop_case(body=_TWO_STEP))
    x = next(x for x in r["ledger"] if x["axis"] == "payment_timing")
    assert x["status"] == "unverifiable" and "沒有用到" in x["detail"] and r["exit"] == "reject"
    # negative control: the sum form uses k, so its range() is a real timing site
    assert _status(run_case({**CASES_BY_ID["savings"], "program": {"code": SAVINGS_CLEAN}}), "payment_timing") == "assumed"


def test_unrelated_growth_product_is_not_a_timing_site():
    code = "def solve(base, extra, r):\n    total = (base + extra) * (1 + r)\n    return total\n"
    assert [s.axis for s in ledger.sites(code)] == []
    looped = "def f(fv, pmt, r):\n    fv = (fv + pmt) * (1 + r)\n    return fv\n"
    assert [s.current for s in ledger.sites(looped)] == ["begin"]


# sandbox safety -----------------------------------------------------------------------------

_FORMAT_ESCAPE = '''
def solve(**kw):
    return 1.0 if "VQ_LEAK_PROBE" in "{0.__globals__[sys].modules[os].environ}".format(__import__) else 0.0
ANSWER = solve()
INPUTS = {}
'''
_FRAME_ESCAPE = '''
def solve(**kw):
    g = (g.gi_frame for _ in [1])
    fr = [x for x in g][0]
    for _ in range(8):
        if fr is None or "sys" in fr.f_globals:
            break
        fr = fr.f_back
    return 1.0 if fr is not None and "system" in str(fr.f_globals["sys"].modules["os"].system) else 0.0
ANSWER = solve()
INPUTS = {}
'''


def test_escapes_are_blocked_before_running():
    from harness_demo import sandbox as hs

    for code in (_FORMAT_ESCAPE, _FRAME_ESCAPE):
        assert "不允許" in ledger._run_batch([code])[0]["error"]
        assert "不允許" in hs.run(code, {})["error"]
        r = run_case({**CASES_BY_ID["savings"], "program": {"code": code}})
        assert r["exit"] == "reject" and "不允許" in r["text"]
    # negative control: the frame walk really reaches os.system when the gate is bypassed
    assert ledger._spawn([_FRAME_ESCAPE])[0]["answer"] == 1.0


def test_child_process_gets_no_server_environment():
    import os

    os.environ["VQ_LEAK_PROBE"] = "1"
    try:
        from harness_demo import sandbox as hs

        # gate bypassed on purpose (trusted path, raw spawn): only the clean env stands in the way
        assert ledger._spawn([_FORMAT_ESCAPE])[0]["answer"] == 0.0
        assert hs.run(_FORMAT_ESCAPE, {}, allow=["math"])["result"] == 0.0
    finally:
        del os.environ["VQ_LEAK_PROBE"]


def test_gate_passes_every_legitimate_program():
    from harness_demo import sandbox as hs
    from harness_demo.cases import CASES as HCASES, INSPECTORS

    codes = [c["program"]["code"] for c in CASES] + [c["retry"]["code"] for c in CASES if c.get("retry")]
    codes += [cand["code"] for c in (HCASES.values() if isinstance(HCASES, dict) else HCASES) for cand in c.get("candidates", [])]
    codes += [v.replace("{timing}", "end") for v in INSPECTORS.values()]
    assert [hs.check_code(c) for c in codes] == [None] * len(codes)


def test_misnamed_solve_that_crashes_still_reports_the_format():
    code = SAVINGS_CLEAN.replace("def solve(", "def annuity_fv(")   # ANSWER still calls solve -> NameError
    r = run_case({**CASES_BY_ID["savings"], "program": {"code": code}})
    assert r["exit"] == "reject" and "annuity_fv" in (r["format_error"] or "") and "NameError" in r["text"]


def test_one_character_anchor_is_refused():
    code = CASES_BY_ID["npv_no_rate"]["program"]["code"].replace("rate=0.1", "rate=0")
    code = ledger._with_decisions(code, (ledger.extract(code) or [])
                                  + [{"axis": "rate_unit", "choice": "decimal", "source": "assumed", "anchor": "0"}])
    r = run_case({**CASES_BY_ID["npv_no_rate"], "program": {"code": code}})
    assert any("太短" in x["reason"] for x in r["rejected"])


def test_zero_int_input_still_reaches_the_probe_point():
    """rate written as int 0: timing does not matter at 0% but must still be seen to matter."""
    code = CASES_BY_ID["npv_no_rate"]["program"]["code"].replace("rate=0.1", "rate=0")
    r = run_case({**CASES_BY_ID["npv_no_rate"], "program": {"code": code}})
    assert _status(r, "payment_timing") == "verified" and r["exit"] == "clarify"
    assert [q["id"] for q in r["questions"]] == ["IN:rate"]


def test_misnamed_solve_is_a_format_reject():
    code = SAVINGS_CLEAN.replace("def solve(", "def fv_calc(").replace("ANSWER = solve(", "ANSWER = fv_calc(")
    r = run_case({**CASES_BY_ID["savings"], "program": {"code": code}})
    assert r["exit"] == "reject" and "fv_calc" in r["format_error"]
    assert run_case({**CASES_BY_ID["savings"], "program": {"code": SAVINGS_CLEAN}})["format_error"] is None


if __name__ == "__main__":
    import sys

    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print("ok  ", t.__name__)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("FAIL", t.__name__, type(exc).__name__, exc)
    sys.exit(1 if failed else 0)
