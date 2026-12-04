"""Hackathon microsite served at verifiquant.com/hackerthon/ (Track 2, AI for Trust & Safety).

One site, three assurance tiers:
  black box  the verifiable-code harness (harness_demo), mounted whole at /hackerthon/blackbox/console/
  white box  the decision ledger v0 (ledger.py, scripted cases in ledger_cases.py), served by
             /hackerthon/api/whitebox/*; same design as the Agenthon L5 ledger
  certified  the original VerifiQuant funnel and its AST-verified repair, through the main app's
             /api/diagnose and /api/transform/apply

Two audiences share every page: `pro` (institutions, 2B) and `learn` (consumers, 2C teaching
mode). Both variants are in the HTML; the body class picks one, so switching needs no reload.
The mode comes from ?mode= first, then a cookie.

Wire it in with `register(app)` from app.create_app().
"""

from __future__ import annotations

import json
import logging
from typing import Any

from flask import Blueprint, Flask, Response, g, redirect, render_template, request

PREFIX = "/hackerthon"
CONSOLE_PATH = PREFIX + "/blackbox/console"
MODES = ("pro", "learn")
MODE_COOKIE = "vq_hk_mode"

NAV = [
    ("index", "總覽"),
    ("blackbox", "黑盒"),
    ("whitebox", "白盒"),
    ("certified", "認證合約"),
    ("agent", "給 AI agent"),
]

bp = Blueprint(
    "hackathon",
    __name__,
    url_prefix=PREFIX,
    template_folder="templates",
    static_folder="static",
    static_url_path="/static",
)

_state: dict[str, Any] = {"console": False, "console_error": None}


@bp.before_request
def _pick_mode() -> None:
    asked = request.args.get("mode")
    g.hk_mode_from_query = asked if asked in MODES else None
    cookie = request.cookies.get(MODE_COOKIE)
    g.hk_mode = g.hk_mode_from_query or (cookie if cookie in MODES else "pro")


@bp.after_request
def _remember_mode(response: Any) -> Any:
    if getattr(g, "hk_mode_from_query", None):
        response.set_cookie(MODE_COOKIE, g.hk_mode_from_query, max_age=365 * 24 * 3600, samesite="Lax")
    return response


@bp.context_processor
def _inject() -> dict[str, Any]:
    return {
        "hk_mode": getattr(g, "hk_mode", "pro"),
        "hk_nav": NAV,
        "hk_console_url": CONSOLE_PATH + "/",
        "hk_console_ok": _state["console"],
    }


def _page(name: str, active: str) -> str:
    return render_template(f"hk/{name}.html", active=active)


@bp.get("/")
def index() -> str:
    return _page("index", "index")


@bp.get("/blackbox/")
def blackbox() -> str:
    return _page("blackbox", "blackbox")


@bp.get("/whitebox/")
def whitebox() -> str:
    return _page("whitebox", "whitebox")


@bp.get("/certified/")
def certified() -> str:
    return _page("certified", "certified")


@bp.get("/agent/")
def agent() -> str:
    return _page("agent", "agent")


# white box v0, scripted cases: the decision ledger, see ledger.py. No model is called, so no quota.

def _json(payload: Any, status: int = 200) -> Response:
    # keep the envelope's field order; Flask's jsonify would sort the keys
    return Response(json.dumps(payload, ensure_ascii=False), status=status, mimetype="application/json")


@bp.get("/api/whitebox/cases")
def whitebox_cases() -> Response:
    from .ledger_cases import CASES

    return _json([{**{k: c[k] for k in ("id", "title", "tag", "question", "story")}, "has_retry": bool(c.get("retry"))}
                  for c in CASES])


@bp.post("/api/whitebox/run")
def whitebox_run() -> Response:
    """Scripted case (`case_id`) or a live program (`live`, the signed token from /api/whitebox/live),
    plus the human actions so far. Never calls a model."""
    from . import ledger_live
    from .ledger import MAX_ACTIONS, ActionError, run_case
    from .ledger_cases import CASES_BY_ID

    body = request.get_json(silent=True) or {}
    actions = body.get("actions") or []
    if not isinstance(actions, list) or len(actions) > MAX_ACTIONS or not all(
            isinstance(a, dict) and all(isinstance(v, str) for v in a.values()) for a in actions):
        return _json({"error": f"actions must be a list of at most {MAX_ACTIONS} objects with string fields"}, 400)
    try:
        if body.get("live") is not None:
            token = ledger_live.verify(body["live"])
            return _json(ledger_live.evaluate(token, actions))
        case = CASES_BY_ID.get(str(body.get("case_id", "")))
        if case is None:
            return _json({"error": "unknown case_id"}, 404)
        return _json(run_case(case, actions))
    except ActionError as exc:
        return _json({"error": str(exc)}, 400)
    except ledger_live.LiveError as exc:  # bad or missing signature
        return _json({"error": str(exc)}, 403)


# white box, live mode: Gemini writes the program and its ledger (ledger_live.py). These two
# endpoints are the only ones that call the model, so they carry the quota.

def _client_ip() -> str:
    return (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()


@bp.get("/api/whitebox/live/status")
def whitebox_live_status() -> Response:
    from . import ledger_live

    return _json({"available": ledger_live.available(), "model": ledger_live.MODEL,
                  "per_ip_hour": ledger_live.PER_IP_HOUR, "max_question_chars": ledger_live.MAX_QUESTION_CHARS})


@bp.post("/api/whitebox/live")
def whitebox_live() -> Response:
    from . import ledger_live

    if not ledger_live.available():
        return _json({"error": "即時模式需要 GEMINI_API_KEY 與 google-genai"}, 503)
    body = request.get_json(silent=True) or {}
    question = str(body.get("question", "")).strip()
    if not question:
        return _json({"error": "請輸入問題"}, 400)
    if len(question) > ledger_live.MAX_QUESTION_CHARS:
        return _json({"error": f"問題請在 {ledger_live.MAX_QUESTION_CHARS} 字以內"}, 400)
    if err := ledger_live.quota_error(_client_ip()):
        return _json({"error": err}, 429)
    try:
        env, token = ledger_live.generate(question)
    except ledger_live.LiveError as exc:
        return _json({"error": str(exc)}, 502)
    except Exception as exc:
        return _json({"error": f"Gemini 呼叫失敗：{type(exc).__name__}: {exc}"}, 502)
    return _json({**env, "live": token})


@bp.post("/api/whitebox/live/retry")
def whitebox_live_retry() -> Response:
    from . import ledger_live

    body = request.get_json(silent=True) or {}
    try:
        token = ledger_live.verify(body.get("live"))
    except ledger_live.LiveError as exc:
        return _json({"error": str(exc)}, 403)
    if err := ledger_live.quota_error(_client_ip()):
        return _json({"error": err}, 429)
    try:
        env, new = ledger_live.rewrite(token)
    except ledger_live.LiveError as exc:
        return _json({"error": str(exc)}, 400)
    except Exception as exc:
        return _json({"error": f"Gemini 呼叫失敗：{type(exc).__name__}: {exc}"}, 502)
    return _json({**env, "live": new})


def _mount_console(app: Flask) -> None:
    """Serve the harness demo, unchanged, under CONSOLE_PATH. Its pages build every URL from
    request.script_root, so the same code also runs standalone at / on the harness-demo service."""
    try:
        from werkzeug.middleware.dispatcher import DispatcherMiddleware

        from harness_demo.app import app as harness_app
    except Exception as exc:  # the site still works without the console; the black-box page says so
        _state["console_error"] = f"{type(exc).__name__}: {exc}"
        logging.getLogger(__name__).warning("harness console not mounted: %s", _state["console_error"])
        return
    app.wsgi_app = DispatcherMiddleware(app.wsgi_app, {CONSOLE_PATH: harness_app})
    _state["console"] = True


def register(app: Flask, mount_console: bool = True) -> None:
    app.register_blueprint(bp)

    # the usual spelling lands on the same pages
    @app.get("/hackathon")
    @app.get("/hackathon/")
    @app.get("/hackathon/<path:rest>")
    def _hackathon_spelling(rest: str = "") -> Any:
        query = request.query_string.decode()
        return redirect(f"{PREFIX}/{rest}" + (f"?{query}" if query else ""), code=301)

    if mount_console:
        _mount_console(app)
