/* Certified-contract page: the verified repair (no LLM) and the live diagnose box.
   Both call the main app's existing endpoints; nothing here computes a number itself. */
(function () {
  "use strict";
  const { escapeHtml, postJson } = window.HK;
  const fmt = (v) => Number(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  /* verified repair */
  const rpBtn = document.getElementById("rp-run");
  const rpOut = document.getElementById("rp-result");

  async function runRepair() {
    const choice = (document.querySelector('input[name="rp-timing"]:checked') || {}).value || "end_of_period";
    const inputs = {
      principal: Number(document.getElementById("rp-principal").value),
      annual_interest_rate: Number(document.getElementById("rp-rate").value),
      loan_term_years: Number(document.getElementById("rp-term").value),
    };
    rpBtn.disabled = true;
    rpOut.innerHTML = '<p class="note"><span class="spinner"></span>驗證中…</p>';
    try {
      // The default option has no transform (the contract's code is the default), so the
      // verifier is always asked about the declared alternative; result_old is the default.
      const { data } = await postJson("/api/transform/apply", { fic_id: "fic_article_2164", chosen_value: "beginning_of_period", inputs });
      if (data.status === "rejected") {
        rpOut.innerHTML = `<div class="result-card"><span class="exit-name exit-abstain">驗證器拒絕</span>
          <p>結果沒有被修改。${escapeHtml(data.error || data.message || "")}</p></div>`;
        return;
      }
      if (data.status !== "ok") throw new Error(data.message || "verifier error");
      if (choice === "end_of_period") {
        rpOut.innerHTML = `<div class="result-card"><span class="eyebrow">合約程式，預設慣例</span>
          <div class="flow"><span class="new">${fmt(data.result_old)}</span></div>
          <p class="note">期末付款就是合約程式本身的算法，不需要修改。改選期初付款，看宣告的轉換怎麼被驗證。</p></div>`;
        return;
      }
      const samples = data.numerical_samples;
      const n = Array.isArray(samples) ? samples.length : (typeof samples === "number" ? samples : null);
      rpOut.innerHTML = `<div class="result-card">
        <div class="flow"><span class="old">${fmt(data.result_old)}</span><span>→</span><span class="new">${fmt(data.result_new)}</span></div>
        <ul class="checks">
          <li><span class="ok">✓</span><span>在規則 <code>${escapeHtml(data.rule_id || "")}</code> 找到宣告的轉換。</span></li>
          <li><span class="ok">✓</span><span>AST 範圍、白名單與確定性檢查通過。</span></li>
          <li><span class="ok">✓</span><span>恆等式 <code>${escapeHtml(data.invariant)}</code> 成立${n ? `（抽樣 ${n} 組輸入）` : ""}。</span></li>
        </ul>
        <details><summary>合約鎖定的程式碼</summary><pre class="code" style="margin-top:8px">${escapeHtml(data.python_code || "")}</pre></details>
      </div>`;
    } catch (err) {
      rpOut.innerHTML = `<p class="note">驗證器暫時無法使用：${escapeHtml(err.message)}</p>`;
    } finally {
      rpBtn.disabled = false;
    }
  }

  if (rpBtn) {
    rpBtn.addEventListener("click", runRepair);
    document.querySelectorAll('input[name="rp-timing"]').forEach((el) => el.addEventListener("change", runRepair));
  }

  /* live diagnose */
  const dxBtn = document.getElementById("dx-run");
  const dxQ = document.getElementById("dx-q");
  const dxC = document.getElementById("dx-c");
  const dxOut = document.getElementById("dx-result");
  const dxQuota = document.getElementById("dx-quota");

  const EXITS = {
    success: ["回答", "exit-answer"],
    needs_clarification: ["澄清", "exit-ask"],
    refusal: ["拒答", "exit-abstain"],
    alert: ["警示：數值不合理", "exit-alert"],
    error: ["錯誤", "exit-error"],
  };
  const GAP = { F: "缺輸入", E: "不合理", I: "沒說清楚", I_HARD: "沒說清楚", I_SOFT: "沒說清楚", M: "方法不明", N: "超出範圍", C: "可計算" };

  async function refreshQuota() {
    if (!dxQuota) return;
    try {
      const r = await (await fetch("/api/rate-limit")).json();
      if (r && typeof r.remaining === "number") dxQuota.textContent = `這個小時還能送 ${r.remaining} / ${r.limit} 次`;
    } catch (_) { /* quota display is optional */ }
  }

  function renderSoft(data) {
    const soft = Array.isArray(data.soft_warnings) ? data.soft_warnings : [];
    if (!soft.length) return "";
    return soft.map((w) => {
      const opts = (w.options || []).map((o) => (typeof o === "string" ? o : o && (o.label || o.value))).filter(Boolean);
      return `<div><p><b>採用的讀法：</b>${escapeHtml(w.assumption_if_not_clarified || "-")}</p>
        <p class="note">${escapeHtml(w.clarification_question || "")}</p>
        ${opts.length ? `<div class="examples">${opts.map((o) => `<span class="chip">${escapeHtml(o)}</span>`).join("")}</div>` : ""}</div>`;
    }).join("");
  }

  function renderDiagnosis(data) {
    let [label, cls] = EXITS[data.status] || [data.status || "未知", "exit-error"];
    if (data.status === "success" && Array.isArray(data.soft_warnings) && data.soft_warnings.length) label = "回答，附採用的讀法";
    if (data.status === "error" && data.diagnostic_type === "F") [label, cls] = ["澄清：缺輸入", "exit-ask"];
    const why = data.support_gap_reason || data.reason || data.message || "";
    const type = data.diagnostic_type && data.diagnostic_type !== "None" && data.diagnostic_type !== "Unknown"
      ? `<span class="verdict ask">${escapeHtml(data.diagnostic_type)} · ${escapeHtml(GAP[data.diagnostic_type] || "")}</span>` : "";
    const et = data.execution_trace || {};
    const value = data.status === "success" && et.parsed_output_value !== undefined && et.parsed_output_value !== null
      ? `<div class="flow"><span class="new">${escapeHtml(et.parsed_output_value)}</span></div>
         <p class="note">合約 <code>${escapeHtml(et.fic_id || "")}</code> 的程式計算。</p>` : "";
    const findings = (data.findings || []).map((f) =>
      `<li><span class="no">!</span><span>${escapeHtml(f.message || "")}${f.suggested_fix ? `<br><small class="note">${escapeHtml(f.suggested_fix)}</small>` : ""}</span></li>`).join("");
    const fields = (data.requested_fields || []).length
      ? `<p>需要補上的欄位：${data.requested_fields.map((x) => `<code>${escapeHtml(x)}</code>`).join(" ")}</p>` : "";
    const cr = data.clarification_request || {};
    const qs = Array.isArray(cr.questions) ? cr.questions : [];
    const opts = (Array.isArray(cr.options) ? cr.options : [])
      .map((o) => (typeof o === "string" ? o : o && (o.label || o.value)))
      .filter(Boolean);
    const clar = qs.length
      ? `<div><b>請澄清：</b>${qs.map((q) => `<p>${escapeHtml(q)}</p>`).join("")}${opts.length ? `<div class="examples">${opts.map((o) => `<span class="chip">${escapeHtml(o)}</span>`).join("")}</div>` : ""}</div>` : "";
    return `<div class="result-card">
      <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap"><span class="exit-name ${cls}">${escapeHtml(label)}</span>${type}</div>
      ${value}
      ${why ? `<p>${escapeHtml(why)}</p>` : ""}
      ${fields}${clar}${renderSoft(data)}
      ${findings ? `<ul class="checks">${findings}</ul>` : ""}
      <details><summary>完整 JSON</summary><pre class="code json-out" style="margin-top:8px">${escapeHtml(JSON.stringify(data, null, 2))}</pre></details>
    </div>`;
  }

  async function runDiagnose() {
    const question = (dxQ.value || "").trim();
    if (!question) { dxQ.focus(); return; }
    dxBtn.disabled = true;
    dxOut.innerHTML = '<p class="note"><span class="spinner"></span>執行中，通常需要 5 到 20 秒…</p>';
    try {
      const context = (dxC && dxC.value || "").trim();
      const { res, data } = await postJson("/api/diagnose", { question, context });
      if (res.status === 429) {
        dxOut.innerHTML = `<p class="note">${escapeHtml(data.message || "已達每小時上限，請稍後再試。")}</p>`;
      } else {
        dxOut.innerHTML = renderDiagnosis(data);
      }
    } catch (err) {
      dxOut.innerHTML = `<p class="note">請求失敗：${escapeHtml(err.message)}</p>`;
    } finally {
      dxBtn.disabled = false;
      refreshQuota();
    }
  }

  if (dxBtn) {
    dxBtn.addEventListener("click", runDiagnose);
    document.querySelectorAll("#dx-examples .chip").forEach((c) => c.addEventListener("click", () => { dxQ.value = c.dataset.q || ""; if (dxC) dxC.value = c.dataset.c || ""; }));
    refreshQuota();
  }
})();
