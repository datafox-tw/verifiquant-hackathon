"""Run the hackathon site locally.

    pip install -r requirements.txt
    python3 run.py            # http://127.0.0.1:6230/hackerthon/

The black box (the harness) and the white box (the decision ledger) run fully here. Their
scripted cases need no network; live Gemini mode reads GEMINI_API_KEY from the environment
or from a .env file in this folder. The certified-contract tier calls the full VerifiQuant
engine (/api/diagnose), which lives in github.com/datafox-tw/icaif-verifiquant and runs on
https://verifiquant.com/hackathon.
"""
import os
import time

from flask import Flask, jsonify, redirect

from hackathon import register

app = Flask(__name__)
register(app)
ASSET_VERSION = str(int(time.time()))


@app.context_processor
def _asset_version():
    return {"asset_version": ASSET_VERSION}


@app.get("/")
def root():
    return redirect("/hackerthon/")


# The certified-contract tier needs the full engine (contract library and funnel), which this
# repository does not include. Answer its two endpoints with a pointer instead of a bare 404.
FULL_ENGINE = ("本機版不含認證合約引擎。請到 https://verifiquant.com/hackathon 試用，"
               "或使用 github.com/datafox-tw/icaif-verifiquant 的完整引擎。")


@app.post("/api/diagnose")
@app.post("/api/transform/apply")
def certified_needs_full_engine():
    return jsonify({"status": "error", "message": FULL_ENGINE}), 503


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 6230)))
