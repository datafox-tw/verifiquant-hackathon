/* Shared behaviour for the hackathon pages: the 2B/2C reading-mode switch and the
   "try it" buttons on the agent page. Page-specific widgets live in their own files. */
(function () {
  "use strict";

  const MODE_COOKIE = "vq_hk_mode";

  function setMode(mode) {
    document.body.classList.remove("mode-pro", "mode-learn");
    document.body.classList.add("mode-" + mode);
    document.querySelectorAll(".mode-switch button").forEach((b) => {
      b.setAttribute("aria-pressed", b.dataset.mode === mode ? "true" : "false");
    });
    try {
      document.cookie = `${MODE_COOKIE}=${mode}; max-age=${365 * 24 * 3600}; path=/; samesite=lax`;
    } catch (_) { /* cookies blocked: the switch still works for this page view */ }
    try {
      const url = new URL(location.href);
      url.searchParams.set("mode", mode);
      history.replaceState(null, "", url);
    } catch (_) { /* ignore */ }
  }

  document.querySelectorAll(".mode-switch button").forEach((b) => {
    b.addEventListener("click", () => setMode(b.dataset.mode));
  });

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  async function postJson(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    let data;
    try { data = await res.json(); } catch (_) { data = { error: `HTTP ${res.status}` }; }
    return { res, data };
  }

  window.HK = { escapeHtml, postJson };

  /* agent page: real requests, raw JSON shown as-is */
  const TRIES = {
    blackbox: () => postJson((window.HK_CONSOLE || "/hackerthon/blackbox/console/") + "api/run", { case_id: "fv_ambiguous" }),
    whitebox: () => postJson("/hackerthon/api/whitebox/run", {
      case_id: "savings",
      actions: [
        { type: "approve", decision: "D-02", role: "reviewer" },
        { type: "change", decision: "D-03", choice: "begin", role: "user" },
        { type: "declare", site: "S-3", choice: "none", role: "reviewer" },
      ],
    }),
    transform: () => postJson("/api/transform/apply", {
      fic_id: "fic_article_2164",
      chosen_value: "beginning_of_period",
      inputs: { principal: 250000, annual_interest_rate: 0.06, loan_term_years: 30 },
    }),
  };

  document.querySelectorAll("[data-try]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const key = btn.dataset.try;
      const out = document.getElementById("out-" + key);
      if (!out || !TRIES[key]) return;
      btn.disabled = true;
      out.innerHTML = '<span class="spinner"></span>送出中…';
      try {
        const { res, data } = await TRIES[key]();
        out.textContent = `// HTTP ${res.status}\n` + JSON.stringify(data, null, 2);
      } catch (err) {
        out.textContent = "// 請求失敗：" + err.message;
      } finally {
        btn.disabled = false;
      }
    });
  });
})();
