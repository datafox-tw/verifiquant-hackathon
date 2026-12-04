/* White-box console. Two sources of programs:
     scripted  hand-written stand-ins (ledger_cases.py), picked from the case row
     live      Gemini writes the program and its ledger once (ledger_live.py); the server signs it,
               and this page sends the signed program back with every later request
   Every click appends one human action; the server replays all actions from the original program
   and re-checks it, so undo is just dropping the last action. No click calls the model, except
   "generate" and the one allowed rewrite in live mode. */
(function () {
  "use strict";
  const { escapeHtml, postJson } = window.HK;
  const API = "/hackerthon/api/whitebox/";
  const ROLE = { user: "使用者", reviewer: "審核者" };
  const SOURCE_CLASS = { instruction: "src-q", assumed: "src-ai", user: "src-h", reviewer: "src-h" };
  const STATUS_CLASS = { verified: "ok", absent_verified: "ok", no_effect: "ok", assumed: "ask", review: "ask",
                         contradicted: "bad", not_load_bearing: "bad", unverifiable: "bad" };
  const EXIT_CLASS = { answer: "exit-answer", clarify: "exit-ask", reject: "exit-error", abstain: "exit-abstain" };

  const S = { mode: "scripted", cases: [], caseId: null, live: null, actions: [], data: null, busy: false };
  const casesEl = document.getElementById("wb-cases");
  const stage = document.getElementById("wb-stage");
  const livePanel = document.getElementById("wb-live");
  const liveQ = document.getElementById("wb-live-q");
  const liveRun = document.getElementById("wb-live-run");
  const liveNote = document.getElementById("wb-live-note");
  if (!casesEl || !stage) return;

  function fmt(v, display) {
    if (v === null || v === undefined) return "程式無法執行";
    if (display === "percent") return (v * 100).toFixed(2) + "%";
    return Number(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  /* ---- modes and cases ---- */

  function setMode(mode) {
    S.mode = mode;
    document.querySelectorAll(".wb-mode").forEach((b) => {
      const on = b.dataset.wbmode === mode;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on);
    });
    casesEl.hidden = mode !== "scripted";
    if (livePanel) livePanel.hidden = mode !== "live";
    if (mode === "scripted") {
      pick(S.caseId || (S.cases[0] && S.cases[0].id));
    } else if (S.live || (S.data && S.data.mode === "live")) {
      run();
    } else {
      stage.innerHTML = '<p class="note">輸入一個問題，或點一個例子，再按下按鈕。</p>';
    }
  }

  function renderCases() {
    casesEl.innerHTML = S.cases.map((c) => `
      <button type="button" role="tab" class="wb-case${c.id === S.caseId ? " active" : ""}" data-id="${escapeHtml(c.id)}"
        aria-selected="${c.id === S.caseId}">
        <b>${escapeHtml(c.title)}</b><small>${escapeHtml(c.tag)}</small>
      </button>`).join("");
    casesEl.querySelectorAll(".wb-case").forEach((b) => b.addEventListener("click", () => pick(b.dataset.id)));
  }

  function pick(id) {
    if (!id) return;
    S.caseId = id;
    S.actions = [];
    renderCases();
    try { history.replaceState(null, "", `#case=${encodeURIComponent(id)}`); } catch (_) { /* ignore */ }
    run();
  }

  /* ---- requests ---- */

  async function call(url, body, { popOnError = false } = {}) {
    if (S.busy) return null;
    S.busy = true;
    stage.classList.add("busy");
    try {
      const { res, data } = await postJson(url, body);
      if (!res.ok) {
        if (popOnError) S.actions.pop();
        flash(data.error || `HTTP ${res.status}`);
        return null;
      }
      return data;
    } catch (err) {
      if (popOnError) S.actions.pop();
      flash("請求失敗：" + err.message);
      return null;
    } finally {
      S.busy = false;
      stage.classList.remove("busy");
    }
  }

  async function run() {
    const body = S.mode === "live" ? { live: S.live, actions: S.actions } : { case_id: S.caseId, actions: S.actions };
    if (S.mode === "live" && !S.live) { if (S.data) render(S.data); return; }
    const data = await call(API + "run", body, { popOnError: true });
    if (data) { S.data = data; render(data); }
  }

  async function generate() {
    const question = (liveQ.value || "").trim();
    if (!question) { liveQ.focus(); return; }
    if (S.busy) return;
    stage.innerHTML = '<p class="note wb-wait"><span class="spinner"></span>Gemini 正在選題型、寫程式與帳本，接著逐條翻轉重跑…</p>';
    liveRun.disabled = true;
    const data = await call(API + "live", { question });
    liveRun.disabled = false;
    if (!data) { stage.querySelectorAll(".wb-wait").forEach((el) => el.remove()); return; }
    S.live = data.live || null;
    S.actions = [];
    S.data = data;
    render(data);
  }

  async function rewrite() {
    if (S.mode !== "live") { act({ type: "retry" }); return; }
    stage.insertAdjacentHTML("afterbegin", '<p class="note wb-wait"><span class="spinner"></span>Gemini 依退件理由重寫中…</p>');
    const data = await call(API + "live/retry", { live: S.live });
    stage.querySelectorAll(".wb-wait").forEach((el) => el.remove());
    if (!data) return;
    S.live = data.live;
    S.actions = [];
    S.data = data;
    render(data);
  }

  function flash(msg) {
    const el = stage.querySelector(".wb-flash");
    if (el) { el.textContent = msg; el.hidden = false; }
    else stage.insertAdjacentHTML("afterbegin", `<p class="wb-flash">${escapeHtml(msg)}</p>`);
  }

  function act(action) {
    if (S.busy) return;  // one action per round trip: a queued click would never be evaluated
    S.actions.push(action);
    run();
  }

  /* ---- pieces ---- */

  function codeBox(program) {
    const anchors = new Set(program.anchor_lines || []);
    const silent = new Set(program.silent_lines || []);
    const lines = program.code.replace(/\n+$/, "").split("\n");
    const rows = lines.map((line, i) => {
      const n = i + 1;
      const cls = silent.has(n) ? "ln silent" : anchors.has(n) ? "ln anchor" : "ln";
      return `<span class="${cls}"><span class="no">${n}</span>${escapeHtml(line) || " "}</span>`;
    }).join("");
    return `<pre class="code wb-code" aria-label="程式">${rows}</pre>`;
  }

  function exitBanner(d) {
    const display = d.case.display;
    let value = "";
    if (d.exit === "answer") {
      value = `<div class="flow"><span class="new">${fmt(d.value, display)}</span><span class="note">${escapeHtml(d.unit || "")}</span></div>`;
    } else if (d.current_output !== undefined && d.current_output !== null) {
      value = `<p class="note">目前程式的輸出 ${fmt(d.current_output, display)}，尚未採用。</p>`;
    }
    const retryLabel = d.mode === "live" ? "請 Gemini 依理由重寫（再呼叫一次）" : "請 AI 依退件理由重寫";
    const retryNote = d.mode === "live" ? "只能重寫一次。" : "示範模式會載入預先寫好的重寫版本。";
    const retry = d.retry_available
      ? `<div><button type="button" class="btn btn-primary" data-retry>${retryLabel}</button> <span class="note">${retryNote}</span></div>` : "";
    return `<div class="wb-exit ${d.exit}">
      <div class="wb-exit-head"><span class="exit-name ${EXIT_CLASS[d.exit] || ""}">${escapeHtml(d.exit_label || d.exit)}</span>
        <b>${escapeHtml(d.headline)}</b></div>
      <p>${escapeHtml(d.text)}</p>
      ${value}${retry}
    </div>`;
  }

  function inputCard(q) {
    return `<div class="wb-q">
      <div class="wb-q-head"><b>${escapeHtml(q.label)}</b><span class="verdict bad">數字沒有出處</span>
        <span class="wb-role">由使用者提供</span></div>
      <p class="note">${escapeHtml(q.prompt)}</p>
      <div class="wb-input-row">
        <input type="text" inputmode="decimal" class="wb-input" data-name="${escapeHtml(q.name)}" placeholder="例如 8% 或 0.08" aria-label="${escapeHtml(q.name)}">
        <button type="button" class="btn btn-primary" data-setinput="${escapeHtml(q.name)}">用這個數字</button>
        <button type="button" class="btn btn-ghost" data-confirm="${escapeHtml(q.name)}" data-value="${escapeHtml(String(q.current_value))}">確認目前的值 ${escapeHtml(String(q.current_value))}</button>
      </div>
    </div>`;
  }

  function questionCards(d) {
    if (!d.questions || !d.questions.length) return "";
    const display = d.case.display;
    const cards = d.questions.map((q) => {
      if (q.kind === "input") return inputCard(q);
      const opts = q.options.map((o) => `
        <button type="button" class="wb-opt${o.current ? " current" : ""}" data-q="${escapeHtml(q.id)}" data-kind="${q.kind}"
          data-choice="${escapeHtml(o.choice)}" data-current="${o.current ? 1 : 0}" data-role="${q.decider}">
          <span>${escapeHtml(o.label)}${o.current ? '<small>AI 目前的寫法</small>' : ""}</span>
          <b>${fmt(o.value, display)}</b>
        </button>`).join("");
      const kindLabel = q.kind === "silent" ? "沒有交代" : q.kind === "review" ? "送審" : "AI 自己假設";
      return `<div class="wb-q">
        <div class="wb-q-head"><b>${escapeHtml(q.label)}</b><span class="verdict ${q.kind === "silent" ? "bad" : "ask"}">${kindLabel}</span>
          <span class="wb-role">由${ROLE[q.decider]}決定</span></div>
        <p class="note">${escapeHtml(q.prompt)}</p>
        <div class="wb-opts">${opts}</div>
      </div>`;
    }).join("");
    return `<div class="panel wb-questions"><h3>需要人決定</h3>
      <p class="note">每個選項的數字都是改寫程式後實際重跑的結果。選 AI 目前的寫法等於同意它；選另一個，程式會被改寫。</p>${cards}</div>`;
  }

  function groundingList(d) {
    const rows = (d.grounding || []).map((g) => `<li><span class="${g.grounded ? "ok" : "no"}">${g.grounded ? "✓" : "!"}</span>
      <span><code>${escapeHtml(g.name)} = ${escapeHtml(String(g.value))}</code> ${g.grounded ? `來自${escapeHtml(g.text || "")}` : "題目裡找不到"}</span></li>`).join("");
    return rows ? `<p class="eyebrow" style="margin-top:6px">數字出處</p><ul class="checks">${rows}</ul>` : "";
  }

  function ledgerTable(d) {
    const display = d.case.display;
    const rows = (d.ledger || []).map((x) => {
      const flip = x.flip ? `${escapeHtml(x.flip.to_label)}：${fmt(x.flip.value, display)}` : "無";
      const src = `<span class="src ${SOURCE_CLASS[x.source] || ""}">${escapeHtml(x.source_label)}</span>`;
      const quote = x.quote ? `<small>原文：${escapeHtml(x.quote)}</small>` : "";
      const anchor = x.anchor ? `<code>${escapeHtml(x.anchor)}</code>${x.lines ? `<small>第 ${x.lines[0]} 行</small>` : ""}` : "<small>沒有程式位置</small>";
      return `<tr>
        <td><b>${escapeHtml(x.id)}</b><br>${escapeHtml(x.label)}</td>
        <td>${escapeHtml(x.choice_label)}<br>${src}${quote}</td>
        <td class="wb-anchor">${anchor}</td>
        <td>${flip}</td>
        <td><span class="verdict ${STATUS_CLASS[x.status] || ""}">${escapeHtml(x.status_label)}</span><br><small>${escapeHtml(x.detail)}</small></td>
      </tr>`;
    }).join("");
    const rejected = (d.rejected || []).map((r) =>
      `<li><span class="no">✕</span><span><b>${escapeHtml(r.id)}</b> 被閘門擋下：${escapeHtml(r.reason)}</span></li>`).join("");
    const silent = (d.silent || []).map((s) =>
      `<li><span class="no">!</span><span><b>${escapeHtml(s.id)}</b> 第 ${s.line} 行 <code>${escapeHtml(s.snippet)}</code>：${escapeHtml(s.label)}會改變答案，帳本沒有交代</span></li>`).join("");
    const out = d.current_output !== undefined && d.current_output !== null
      ? `<p class="note">目前程式的輸出：${fmt(d.current_output, display)}。翻轉重跑那一欄，是只改那一個決定之後程式實際算出的數字。</p>` : "";
    return `<div class="panel"><h3>決策帳本</h3>
      <div class="tablewrap"><table class="wb-ledger">
        <thead><tr><th>決定</th><th>宣告與來源</th><th>錨點</th><th>翻轉重跑</th><th>結果</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="5">帳本是空的</td></tr>'}</tbody></table></div>
      ${rejected || silent ? `<ul class="checks">${rejected}${silent}</ul>` : ""}
      ${groundingList(d)}
      ${out}
    </div>`;
  }

  function cardPanel(d) {
    const c = d.card;
    if (!c) return "";
    if (!c.available) return `<div class="panel"><h3>黑盒卡片</h3><p class="note">卡片層沒有載入：${escapeHtml(c.error || "")}</p></div>`;
    const rows = c.checks.map((k) => `<li><span class="${k.ok ? "ok" : "no"}">${k.ok ? "✓" : "✕"}</span><span>${escapeHtml(k.text)}${k.ok || !k.error ? "" : `<br><small class="note">${escapeHtml(k.error)}</small>`}</span></li>`).join("");
    const fixed = (c.fixed || []).map((f) => `<li>${escapeHtml(f)}</li>`).join("");
    return `<div class="panel"><h3>黑盒層：${escapeHtml(c.title)}卡</h3>
      <p class="note">同一份程式也跑一遍黑盒卡片的不變量。白盒在黑盒之上，不是取代它。</p>
      <ul class="checks">${rows}</ul>
      ${fixed ? `<details><summary>卡片的固定假設</summary><ul class="plain" style="margin-top:6px">${fixed}</ul></details>` : ""}
    </div>`;
  }

  function logPanel(d) {
    const items = (d.log || []).map((l) => `<li>${escapeHtml(l.note)}</li>`).join("");
    const model = d.audit.model_calls ? ` · ${escapeHtml(d.audit.model || "模型")} 呼叫 ${d.audit.model_calls} 次` : " · 模型呼叫 0 次";
    return `<div class="panel"><h3>人做過的決定</h3>
      ${items ? `<ol class="rules">${items}</ol>` : '<p class="note">還沒有。</p>'}
      <div class="cta"><button type="button" class="btn btn-ghost" data-undo ${S.actions.length ? "" : "disabled"}>上一步</button>
        <button type="button" class="btn btn-ghost" data-reset ${S.actions.length ? "" : "disabled"}>重來</button></div>
      <p class="note">程式雜湊 <code>${escapeHtml(d.program.sha256.slice(0, 16))}</code> · 重跑 ${d.audit.reruns} 次${model}</p>
    </div>`;
  }

  function render(d) {
    const head = `
      <div class="wb-head">
        <p class="eyebrow">${d.mode === "live" ? "即時 Gemini · 題目" : "題目"}</p>
        <p class="wb-question">${escapeHtml(d.case.question)}</p>
        ${d.case.story ? `<p class="note">${escapeHtml(d.case.story)}</p>` : ""}
      </div>`;
    if (!d.program) {
      stage.innerHTML = head + exitBanner(d);
      return;
    }
    stage.innerHTML = `${head}
      ${exitBanner(d)}
      ${questionCards(d)}
      <div class="wb-grid">
        <div class="stack">
          <div class="panel"><h3>${d.mode === "live" ? "Gemini 寫的程式" : "AI 寫的程式"}${d.program.retried || (d.log || []).some((l) => l.action.type === "retry") ? "（重寫後）" : ""}</h3>
            <p class="note"><span class="key anchor"></span>有交代的決定 <span class="key silent"></span>沒交代但會改變答案</p>
            ${codeBox(d.program)}</div>
          ${cardPanel(d)}
        </div>
        <div class="stack">
          ${ledgerTable(d)}
          ${logPanel(d)}
        </div>
      </div>
      <details class="wb-json"><summary>完整 JSON（vq.assurance/v0）</summary>
        <pre class="code json-out" style="margin-top:8px">${escapeHtml(JSON.stringify(d, null, 2))}</pre></details>`;

    stage.querySelectorAll(".wb-opt").forEach((b) => b.addEventListener("click", () => {
      const { q, kind, choice, current, role } = b.dataset;
      if (kind === "silent") act({ type: "declare", site: q, choice, role });
      else if (current === "1") act({ type: "approve", decision: q, role });
      else act({ type: "change", decision: q, choice, role });
    }));
    stage.querySelectorAll("[data-setinput]").forEach((b) => b.addEventListener("click", () => {
      const input = stage.querySelector(`.wb-input[data-name="${CSS.escape(b.dataset.setinput)}"]`);
      const value = (input && input.value || "").trim();
      if (!value) { if (input) input.focus(); return; }
      act({ type: "set_input", name: b.dataset.setinput, value, role: "user" });
    }));
    stage.querySelectorAll("[data-confirm]").forEach((b) => b.addEventListener("click", () =>
      act({ type: "set_input", name: b.dataset.confirm, value: b.dataset.value, role: "user" })));
    const retry = stage.querySelector("[data-retry]");
    if (retry) retry.addEventListener("click", rewrite);
    const undo = stage.querySelector("[data-undo]");
    if (undo) undo.addEventListener("click", () => { S.actions.pop(); run(); });
    const reset = stage.querySelector("[data-reset]");
    if (reset) reset.addEventListener("click", () => { S.actions = []; run(); });
  }

  /* ---- start ---- */

  document.querySelectorAll(".wb-mode").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.wbmode)));
  if (liveRun) liveRun.addEventListener("click", generate);
  document.querySelectorAll("#wb-live-examples .chip").forEach((c) => c.addEventListener("click", () => { liveQ.value = c.textContent.trim(); }));

  async function load() {
    try {
      S.cases = await (await fetch(API + "cases")).json();
    } catch (err) {
      stage.innerHTML = `<p class="note">白盒主控台暫時無法使用：${escapeHtml(err.message)}</p>`;
      return;
    }
    try {
      const st = await (await fetch(API + "live/status")).json();
      if (liveNote) liveNote.textContent = st.available ? `${st.model} · 每小時每人 ${st.per_ip_hour} 次` : "這個部署沒有開啟即時模式";
      if (!st.available && liveRun) liveRun.disabled = true;
    } catch (_) { /* live mode is optional */ }
    if (/live/.test(location.hash)) { setMode("live"); return; }
    const m = location.hash.match(/case=([\w-]+)/);
    S.caseId = m && S.cases.some((c) => c.id === m[1]) ? m[1] : S.cases[0].id;
    setMode("scripted");
  }

  load();
})();
