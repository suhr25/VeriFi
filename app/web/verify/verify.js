/* Verify with VeriFi - page script. Plain DOM; data is always inserted as
   text (never innerHTML), so claim text and filing rows can't inject markup. */
(() => {
  "use strict";

  // ---------- helpers ----------
  const $ = (id) => document.getElementById(id);
  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") el.className = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (k === "text") el.textContent = v;
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }
  const clear = (el) => { while (el.firstChild) el.removeChild(el.firstChild); return el; };
  const set = (el, ...kids) => { clear(el); el.append(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false)); };
  const fmtDate = (iso) => (iso ? new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) : "n/a");

  class ApiError extends Error { constructor(msg, status) { super(msg); this.status = status; } }
  async function api(path, opts = {}) {
    const init = { credentials: "same-origin", headers: {}, ...opts };
    if (opts.json !== undefined) { init.method = init.method || "POST"; init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.json); }
    const res = await fetch(path, init);
    if (res.status === 401) { renderSession(null); throw new ApiError("Your session has ended. Start a guest session or sign in.", 401); }
    if (res.status === 204) return null;
    const ct = res.headers.get("content-type") || "";
    const body = ct.includes("json") ? await res.json() : await res.blob();
    if (!res.ok) {
      let msg = body && body.detail ? body.detail : `Request failed (${res.status})`;
      if (Array.isArray(msg)) msg = msg.map((d) => d.msg).join("; ");
      throw new ApiError(msg, res.status);
    }
    return body;
  }
  const errorBox = (e) => h("div", { class: "banner error", role: "alert" }, e.message || String(e));
  const spinner = (label) => h("div", { class: "card" }, h("span", { class: "spinner", "aria-hidden": "true" }), " ", label);
  async function copyText(text, btn) {
    try { await navigator.clipboard.writeText(text); btn.textContent = "Copied"; } catch { btn.textContent = "Select and copy"; }
    setTimeout(() => (btn.textContent = "Copy"), 1800);
  }
  function download(blob, name) {
    const url = URL.createObjectURL(blob);
    const a = h("a", { href: url, download: name });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  }

  // ---------- state ----------
  const state = { me: null, companies: [], metrics: [], spec: null, text: "", result: null };
  const KIND_LABEL = { source_reported: "Source-reported", reconciled: "Reconciled", verifi_calculated: "VeriFi-calculated" };
  const BASIS = { yoy: "year on year", qoq: "quarter on quarter" };

  // ---------- session ----------
  function renderSession(me) {
    state.me = me;
    $("who").textContent = me ? (me.kind === "user" ? `Signed in as ${me.name}` : "Guest session") : "";
    const box = $("session");
    if (me) { clear(box); return; }
    set(box, h("div", { class: "banner warn" },
      "VeriFi's tools need a session. ",
      h("button", { class: "btn small primary", type: "button", onclick: startGuest }, "Start a guest session"),
      " or ", h("a", { href: "/#signin" }, "sign in"), " - your claim text stays in this page meanwhile."));
  }
  async function startGuest() {
    try { renderSession(await api("/api/auth/demo", { method: "POST" })); await loadReference(); } catch (e) { set($("session"), errorBox(e)); }
  }
  async function loadSession() {
    try { renderSession(await api("/api/auth/me")); return true; } catch { return false; }
  }
  async function loadReference() {
    const ref = await api("/api/verify/companies");
    state.companies = ref.companies; state.metrics = ref.metrics;
    fillGrowthSelects();
  }
  const companyBy = (sym) => state.companies.find((c) => c.symbol === sym);
  // Every NSE-listed company, for the company field's suggestions (loaded once, on first use).
  let listedLoad = null;
  function loadListed() {
    if (!listedLoad) {
      listedLoad = api("/api/verify/listed").then((r) => {
        const dl = $("listed-companies");
        if (dl) r.companies.forEach((c) => dl.append(h("option", { value: c.symbol }, c.name)));
        state.listed = r.companies;
      }).catch(() => { listedLoad = null; });
    }
    return listedLoad;
  }
  function rememberCompany(info) {
    if (!info) return;
    state.companies = [...state.companies.filter((c) => c.symbol !== info.symbol), info];
  }
  const metricLabel = (k) => (state.metrics.find((m) => m.key === k) || {}).label || k;

  // ---------- tabs (WAI-ARIA tabs pattern) ----------
  const tabs = [...document.querySelectorAll('[role="tab"]')];
  function selectTab(tab, focus = true) {
    tabs.forEach((t) => {
      const on = t === tab;
      t.setAttribute("aria-selected", on); t.tabIndex = on ? 0 : -1;
      $(t.getAttribute("aria-controls")).hidden = !on;
    });
    if (focus) tab.focus();
    onTab(tab.id);
  }
  tabs.forEach((t, i) => {
    t.addEventListener("click", () => selectTab(t));
    t.addEventListener("keydown", (e) => {
      const n = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
      if (n !== undefined) { e.preventDefault(); selectTab(tabs[(n + tabs.length) % tabs.length]); }
    });
  });
  function onTab(id) {
    if (!state.me) return;
    if (id === "tab-ipo") loadIpos();
  }

  // =====================================================================
  // P0 - Verify a claim
  // =====================================================================
  function receiveExtensionText() {
    const hash = location.hash || "";
    if (!hash.startsWith("#claim=")) return;
    let text = "";
    try { text = decodeURIComponent(hash.slice(7)); } catch { text = ""; }
    history.replaceState(null, "", location.pathname); // drop the selection from the address bar and history entry
    if (!text) return;
    $("claim-text").value = text.slice(0, 1000);
    set($("ext-banner"), h("div", { class: "banner" }, "Text received from the VeriFi browser extension. Review it, add where you read it if you like, then press Check claim."));
    $("claim-text").focus();
  }

  async function runCheck(spec) {
    const text = $("claim-text").value.trim();
    if (!text && !spec) { $("claim-text").focus(); return; }
    state.text = text;
    set($("result-area"), spinner("Checking the claim against the company's filings… The first check of a company VeriFi hasn't stored yet fetches its filings from NSE and takes a few seconds."));
    $("check-btn").disabled = true;
    try {
      const res = await api("/api/verify/check", { json: spec ? { text, spec } : { text } });
      state.result = res; state.spec = res.spec; rememberCompany(res.company_info);
      renderFields(); renderResult(res);
    } catch (e) { set($("result-area"), errorBox(e)); } finally { $("check-btn").disabled = false; }
  }
  $("claim-form").addEventListener("submit", (e) => { e.preventDefault(); runCheck(null); });
  $("recheck-btn").addEventListener("click", () => runCheck(readFields()));
  $("demo-btn").addEventListener("click", async () => {
    try {
      const d = await api("/api/verify/demo");
      $("claim-text").value = d.claim;
      set($("demo-box"), h("div", { class: "example" }, h("div", { class: "tag" }, d.label),
        h("ol", {}, d.walkthrough.map((s) => h("li", {}, s)))));
      runCheck(null);
    } catch (e) { set($("demo-box"), errorBox(e)); }
  });

  // ----- editable fields -----
  function sel(id, options, value, label) {
    const s = h("select", { id }, options.map(([v, t]) => h("option", { value: v }, t)));
    s.value = value ?? "";
    return h("div", {}, h("label", { for: id }, label), s);
  }
  function periodOptions(sym) {
    const c = companyBy(sym);
    const opts = [["", "Not stated / ambiguous"]];
    if (c) {
      c.quarters.forEach((q) => opts.push([`quarter|${q.end}`, q.label]));
      c.years.forEach((y) => opts.push([`annual|${y.end}`, y.label]));
    }
    return opts;
  }
  function renderFields() {
    const s = state.spec; if (!s) return;
    $("fields-card").hidden = false;
    const box = $("fields");
    const periodVal = s.period ? `${s.period.type}|${s.period.end}` : "";
    const metricOpts = [["", s.metric_hint ? `Ambiguous ("${s.metric_hint}")` : "Not identified"], ...state.metrics.map((m) => [m.key, m.label])];
    const known = companyBy(s.company);
    const compInput = h("input", { id: "f-company", type: "text", list: "listed-companies", autocomplete: "off", spellcheck: "false",
      placeholder: "Company name or NSE symbol", value: s.company || "" });
    const comp = h("div", {}, h("label", { for: "f-company" }, "Company"), compInput,
      h("div", { class: "small muted", id: "f-company-name" }, known ? known.name : (s.company ? "" : "Any company listed on NSE")));
    compInput.addEventListener("focus", loadListed, { once: true });
    const per = sel("f-period", periodOptions(s.company), periodVal, "Period");
    if (s.period && !periodOptions(s.company).some(([v]) => v === periodVal)) per.querySelector("select").append(h("option", { value: periodVal }, `${s.period.end} (not stored)`));
    per.querySelector("select").value = periodVal;
    compInput.addEventListener("change", (e) => {
      const sym = e.target.value.trim().toUpperCase();
      const hit = companyBy(sym) || (state.listed || []).find((c) => c.symbol === sym);
      $("f-company-name").textContent = hit ? hit.name : "VeriFi will look this company up when you re-check.";
      const ps = $("f-period"); clear(ps); periodOptions(sym).forEach(([v, t]) => ps.append(h("option", { value: v }, t)));
    });
    set(box,
      h("div", { class: "row" }, comp, sel("f-metric", metricOpts, s.metric, "Metric")),
      h("div", { class: "row" }, per, sel("f-scope", [["", "Not stated"], ["consolidated", "Consolidated"], ["standalone", "Standalone"]], s.scope, "Reporting scope")),
      h("h3", {}, "Stated figures"),
      h("div", { id: "f-assertions" }, (s.assertions || []).map((a, i) => assertionEditor(a, i))),
      h("button", { class: "btn small", type: "button", onclick: () => { $("f-assertions").append(assertionEditor({ kind: "change_pct", qualifier: "exact", unit: "percent" }, $("f-assertions").children.length)); } }, "Add a figure"),
      (s.notes || []).map((n) => h("p", { class: "small muted" }, n)));
  }
  function assertionEditor(a, i) {
    const p = `a${i}-`;
    const wrap = h("div", { class: "assertion-edit", "data-assertion": "1" },
      h("div", { class: "row" },
        sel(p + "kind", [["change_pct", "% change"], ["change_abs", "Amount change"], ["level", "Reported value"], ["direction", "Direction only"]], a.kind, "Type"),
        sel(p + "basis", [["", "Not stated"], ["yoy", "YoY"], ["qoq", "QoQ"]], a.basis, "Compared with"),
        sel(p + "dir", [["", "Not stated"], ["up", "Rose"], ["down", "Fell"]], a.direction, "Direction")),
      h("div", { class: "row" },
        sel(p + "qual", [["exact", "Exactly (rounded)"], ["approx", "About"], ["gt", "More than"], ["gte", "At least"], ["lt", "Less than"], ["lte", "At most"]], a.qualifier || "exact", "Qualifier"),
        h("div", {}, h("label", { for: p + "value" }, "Value"), h("input", { id: p + "value", type: "text", inputmode: "decimal", value: a.value ?? "" })),
        sel(p + "unit", [["percent", "%"], ["crore", "₹ crore"], ["lakh crore", "₹ lakh crore"], ["million", "million"], ["billion", "billion"], ["unit", "₹ (per share / units)"]], a.unit || "percent", "Unit"),
        sel(p + "cur", [["", "Not stated"], ["INR", "INR"], ["USD", "USD"]], a.currency, "Currency")),
      h("button", { class: "btn small danger", type: "button", onclick: () => wrap.remove() }, "Remove"));
    wrap.dataset.text = a.text || "";
    return wrap;
  }
  function readFields() {
    const s = JSON.parse(JSON.stringify(state.spec || {}));
    s.company = $("f-company").value.trim() || null;
    const m = $("f-metric").value;
    if (m !== (s.metric || "")) { s.metric = m || null; if (m) s.metric_hint = null; s.metric_unsupported = m ? null : s.metric_unsupported; }
    const pv = $("f-period").value;
    if (pv) { const [type, end] = pv.split("|"); s.period = { type, end }; s.period_hint = null; s.period_options = []; } else s.period = null;
    s.scope = $("f-scope").value || null;
    s.assertions = [...document.querySelectorAll("[data-assertion]")].map((w, i) => {
      const g = (suffix) => w.querySelector(`[id$="-${suffix}"]`).value;
      const raw = g("value").trim().replace(/,/g, "");
      const decimals = raw.includes(".") ? raw.split(".")[1].length : 0;
      return { kind: g("kind"), basis: g("basis") || null, direction: g("dir") || null, qualifier: g("qual"), value: raw || null,
        decimals, unit: g("unit"), currency: g("cur") || null, text: w.dataset.text || `${raw} ${g("unit")}` };
    }).filter((a) => a.kind === "direction" || a.value);
    return s;
  }

  // ----- result rendering -----
  function renderResult(r) {
    const area = $("result-area");
    const parts = [];
    (r.warnings || []).forEach((w) => parts.push(h("div", { class: "banner warn" }, w)));
    if (r.status === "needs_clarification") {
      parts.push(h("div", { class: "verdict v-needs" }, h("span", { class: "badge" }, "Needs clarification"),
        h("h2", {}, r.headline), h("p", { class: "small" }, r.explanation.join(" "))));
      parts.push(h("div", { class: "card" }, r.questions.map(questionBlock)));
      set(area, parts);
      return;
    }
    parts.push(h("div", { class: `verdict v-${r.verdict}` },
      h("span", { class: "badge" }, r.verdict_label),
      h("h2", {}, r.headline),
      r.subject ? h("div", { class: "small muted" }, r.subject) : null,
      h("ul", {}, r.explanation.map((e) => h("li", {}, e))),
      r.assumptions && r.assumptions.length ? h("details", {}, h("summary", {}, `Assumptions (${r.assumptions.length})`), h("ul", { class: "small" }, r.assumptions.map((a) => h("li", {}, a)))) : null));

    if (r.assertions && r.assertions.length) parts.push(h("div", { class: "card" }, h("h2", {}, "Calculation"), r.assertions.map(calcBlock)));
    if (r.replacements && r.replacements.length) {
      parts.push(h("div", { class: "card" }, h("h2", {}, "Replacement sentence"),
        h("p", { class: "small muted" }, "Wording the filing supports. Copy it as written - it keeps the period, basis and scope explicit."),
        r.replacements.map((x) => { const b = h("button", { class: "btn small", type: "button" }, "Copy"); b.addEventListener("click", () => copyText(x.sentence, b));
          return h("div", { class: "sentence" }, h("p", {}, h("span", { class: "label" }, x.label), x.sentence), b); })));
    }
    if (r.evidence && r.evidence.length) parts.push(evidenceCard(r));
    parts.push(h("div", { class: "card" }, h("h2", {}, "Share"),
      h("p", { class: "small muted" }, "Nothing has been saved. Publishing creates a public, unchangeable receipt with this claim, verdict and evidence."),
      h("button", { class: "btn", type: "button", onclick: openPublish }, "Publish a receipt…")));
    if (r.rounding) parts.push(h("details", { class: "card" }, h("summary", {}, "How VeriFi rounds and compares"), h("pre", {}, r.rounding.trim())));
    set(area, parts);
    loadSourceRows(r);
  }

  function questionBlock(q) {
    const name = `q-${q.field.replace(/\W/g, "-")}`;
    const fs = h("fieldset", { class: "question" }, h("legend", {}, q.prompt), h("p", { class: "why" }, q.why));
    if (!q.options.length) {
      fs.append(h("p", { class: "small" }, q.help || "Use the fields panel to add the stated value, then re-check."));
      return fs;
    }
    q.options.forEach((o, i) => {
      const id = `${name}-${i}`;
      const input = h("input", { type: "radio", name, id });
      input.addEventListener("change", () => answerQuestion(q.field, o.value));
      fs.append(h("label", { class: "option", for: id }, input, o.label));
    });
    return fs;
  }
  function answerQuestion(field, value) {
    const s = JSON.parse(JSON.stringify(state.spec));
    if (field === "company") s.company = value;
    else if (field === "metric") { s.metric = value; s.metric_hint = null; }
    else if (field === "period") { s.period = value; s.period_hint = null; s.period_options = []; }
    else if (field.startsWith("assertions.")) { const [, i, key] = field.split("."); s.assertions[+i][key] = value; }
    runCheck(s);
  }

  function inputsTable(inputs, extra) {
    return h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Input"), h("th", {}, "Kind"), h("th", { class: "num" }, "Value"), h("th", {}, "Filed"))),
      h("tbody", {}, (inputs || []).map((x) => h("tr", {},
        h("td", {}, x.label, x.note ? h("div", { class: "meta" }, x.note) : null),
        h("td", {}, h("span", { class: `kind ${x.kind}` }, KIND_LABEL[x.kind] || x.kind)),
        h("td", { class: "num" }, x.display, h("div", { class: "meta" }, x.value)),
        h("td", { class: "small" }, fmtDate(x.filed_at)))),
        extra ? h("tr", {}, h("td", {}, extra.label), h("td", {}, h("span", { class: "kind verifi_calculated" }, "VeriFi-calculated")),
          h("td", { class: "num" }, extra.value), h("td", {})) : null)));
  }
  function readingBlock(title, res, explanation) {
    if (!res) return null;
    return h("div", { class: "calc" }, h("div", { class: "small muted" }, title),
      res.formula ? h("div", { class: "formula" }, res.formula) : null,
      inputsTable(res.inputs, res.computed_display ? { label: "Result", value: res.computed_display } : null),
      res.rule ? h("div", { class: "small muted" }, `Rule: ${res.rule}`) : null,
      res.reason ? h("div", { class: "small" }, res.reason) : null,
      h("div", { class: "small" }, explanation));
  }
  function calcBlock(x) {
    const a = x.assertion;
    const head = h("h3", {}, `Claim: "${a.text}"`);
    if (x.conditional) {
      return h("div", {}, head, h("p", { class: "small" }, "The claim doesn't say what the change is measured against, so both readings are shown."),
        h("div", { class: "interps" }, x.interpretations.map((i) => readingBlock(`If ${BASIS[i.basis]} - ${i.status.replace("_", " ")}`, i.result, i.explanation))));
    }
    return h("div", {}, head, readingBlock(x.result.basis ? `As stated (${BASIS[x.result.basis]})` : "As stated", x.result, x.explanation),
      x.alternate ? readingBlock(`For context: ${BASIS[x.alternate.result.basis]}`, x.alternate.result, x.alternate.explanation) : null);
  }

  function evidenceCard(r) {
    const card = h("div", { class: "card", id: "evidence-card" }, h("h2", {}, "Filings and source rows"),
      h("p", { class: "small muted" }, "Open a filing to reproduce the math. Exact rows are quoted verbatim from the XBRL file the company filed with NSE."));
    r.evidence.forEach((d) => {
      card.append(h("div", { class: "evidence-doc" },
        h("strong", {}, d.title),
        h("div", { class: "meta" }, `Filed ${fmtDate(d.filed_at)} · ${d.audited || "audit status n/a"} · ${d.revision || "original"} · source: ${d.origin === "xbrl" ? "XBRL" : d.origin}`),
        d.url ? h("div", {}, h("a", { href: d.url, target: "_blank", rel: "noopener noreferrer" }, "Open the filing (XBRL) ↗")) : null,
        d.facts.map((f) => h("div", { "data-src": `${d.document_id}|${f.metric}|${f.period_type}|${f.period_end}` }, sourceBlock(f.source, f.reconciliation)))));
    });
    return card;
  }
  function sourceBlock(src, rec) {
    if (!src) return h("div", { class: "linkkind" }, "No source information.");
    const out = [h("div", { class: "linkkind" }, src.kind === "exact_rows" ? "Exact source rows" : "Document-level link only", " - ", src.message)];
    (src.rows || []).forEach((row) => out.push(h("pre", { class: "xbrl" }, row.raw_line)));
    if (src.rows && src.rows.length) {
      const scope = (src.meta || []).find((m) => m.element === "NatureOfReportStandaloneConsolidated");
      if (scope) out.push(h("pre", { class: "xbrl" }, scope.raw_line));
    }
    if (rec) out.push(h("div", { class: "small" }, h("span", { class: `chip ${rec.status === "matches" ? "ok" : "ambiguous"}` }, rec.status), " ", rec.text));
    if (src.sha256) out.push(h("div", { class: "meta" }, `SHA-256 of the file VeriFi read: ${src.sha256}`));
    return h("div", {}, out);
  }
  async function loadSourceRows(r) {
    for (const d of r.evidence || []) {
      for (const f of d.facts) {
        if (f.source && f.source.kind === "exact_rows") continue;
        const holder = document.querySelector(`[data-src="${CSS.escape(`${d.document_id}|${f.metric}|${f.period_type}|${f.period_end}`)}"]`);
        if (!holder) continue;
        set(holder, h("div", { class: "linkkind" }, h("span", { class: "spinner", "aria-hidden": "true" }), " Reading the exact rows from the filing…"));
        const input = (r.assertions || []).flatMap((x) => [x.result, ...(x.interpretations || []).map((i) => i.result)]).filter(Boolean)
          .flatMap((res) => res.inputs || []).find((i) => i.document_id === d.document_id && i.period_end === f.period_end);
        const qs = new URLSearchParams({ metric: f.metric, period_type: f.period_type, period_end: f.period_end, period_start: (input && input.period_start) || "" });
        try {
          const src = await api(`/api/verify/evidence/${encodeURIComponent(d.document_id)}?${qs}`);
          f.source = src;
          set(holder, sourceBlock(src, src.rows && src.rows.length ? reconcile(src, f) : null));
        } catch (e) { set(holder, h("div", { class: "linkkind" }, `Document-level link only - ${e.message}`)); }
      }
    }
  }
  function reconcile(src, f) {
    const v = src.rows[0].raw_value;
    if (Number(v) === Number(f.value)) return { status: "matches", text: `The filing's ${src.rows[0].element} row equals the stored value.` };
    if (f.status === "corrected") return { status: "reconciled", text: f.note || "VeriFi reconciled this value from the filing's own totals." };
    return { status: "differs", text: `The filing row (${v}) differs from the stored value (${f.value}).` };
  }

  // ----- publishing -----
  function openPublish() {
    $("pub-confirm").checked = false; $("pub-url").checked = false; $("pub-go").disabled = true; clear($("publish-out"));
    $("pub-url").disabled = !$("claim-url").value.trim();
    $("publish-dialog").showModal();
  }
  $("pub-confirm").addEventListener("change", (e) => ($("pub-go").disabled = !e.target.checked));
  $("pub-go").addEventListener("click", async () => {
    $("pub-go").disabled = true;
    try {
      const out = await api("/api/verify/receipts", { json: { text: state.text, spec: state.spec, source_url: $("claim-url").value.trim() || null,
        include_source_url: $("pub-url").checked, confirm_public: $("pub-confirm").checked } });
      const link = new URL(out.url, location.origin).href;
      const b = h("button", { class: "btn small", type: "button" }, "Copy");
      b.addEventListener("click", () => copyText(link, b));
      set($("publish-out"), h("div", { class: "banner" }, "Published. ", h("a", { href: link, target: "_blank", rel: "noopener" }, link), " ", b,
        h("div", { class: "meta" }, `Content SHA-256: ${out.content_sha256}`)));
    } catch (e) { set($("publish-out"), errorBox(e)); $("pub-go").disabled = false; }
  });

  // =====================================================================
  // P1 - Spreadsheet audit
  // =====================================================================
  const sheetFile = () => $("sheet-file").files[0];
  async function postSheet(path) {
    const f = sheetFile();
    if (!f) throw new ApiError("Choose an .xlsx file first.", 400);
    const fd = new FormData(); fd.append("file", f);
    return api(path, { method: "POST", body: fd });
  }
  $("sheet-audit").addEventListener("click", async () => {
    set($("sheet-result"), spinner("Auditing rows…"));
    try {
      const r = await postSheet("/api/verify/sheet/audit");
      $("sheet-export").disabled = false;
      const counts = Object.entries(r.counts).map(([k, v]) => h("span", { class: `chip ${k}` }, `${v} ${k.replace("_", " ")}`));
      set($("sheet-result"), h("div", { class: "card" }, h("h2", {}, "Audit result"), h("div", { class: "actions" }, counts),
        r.notes.map((n) => h("p", { class: "small muted" }, n)),
        r.rows.length ? h("div", { class: "table-wrap" }, h("table", {},
          h("thead", {}, h("tr", {}, ["Row", "Your figure", "Status", "VeriFi value", "Explanation", "Source"].map((t) => h("th", {}, t)))),
          h("tbody", {}, r.rows.map((x) => h("tr", {},
            h("td", { class: "num" }, x.row),
            h("td", { class: "small" }, [x.input.company, x.input.metric, x.input.period, x.input.basis, x.input.value, x.input.unit].filter(Boolean).join(" · ")),
            h("td", {}, h("span", { class: `chip ${x.status}` }, x.label)),
            h("td", { class: "num" }, x.verifi_value || "-"),
            h("td", { class: "small" }, x.message, x.inputs && x.inputs.length ? h("details", {}, h("summary", {}, "Inputs"), inputsTable(x.inputs)) : null),
            h("td", { class: "small" }, x.source_url ? h("a", { href: x.source_url, target: "_blank", rel: "noopener noreferrer" }, `Filing ${fmtDate(x.filed_at)} ↗`) : "-")))))) :
          h("div", { class: "empty" }, "No filled rows found on the Figures sheet.")));
    } catch (e) { set($("sheet-result"), errorBox(e)); }
  });
  $("sheet-export").addEventListener("click", async () => {
    try { download(await postSheet("/api/verify/sheet/annotated"), "verifi-audited.xlsx"); } catch (e) { set($("sheet-result"), errorBox(e)); }
  });

  // =====================================================================
  // P2 - Growth breakdown and IPO proceeds
  // =====================================================================
  // ---------- Growth breakdown ----------
  const QUICK = ["INFY", "TCS", "HDFCBANK", "RELIANCE", "ITC", "LT", "BHARTIARTL", "MARUTI"];
  const g = { symbol: "INFY", basis: "yoy" };
  const companyLabel = (c) => `${c.name} (${c.symbol})`;
  function resolveCompany(text) {
    const t = text.trim().toLowerCase();
    if (!t) return null;
    const bySym = t.match(/\(([^)]+)\)\s*$/);
    const sym = (bySym ? bySym[1] : t).toUpperCase();
    return companyBy(sym) || state.companies.find((c) => c.name.toLowerCase() === t || (c.short_name || "").toLowerCase() === t)
      || state.companies.find((c) => c.name.toLowerCase().startsWith(t)) || null;
  }
  function pickCompany(c, run) {
    g.symbol = c.symbol;
    $("g-company").value = companyLabel(c);
    $("g-company-hint").textContent = `${c.quarters.length} quarters of filings`;
    const p = $("g-period"); clear(p);
    c.quarters.forEach((q) => p.append(h("option", { value: q.end }, q.label)));
    document.querySelectorAll("#g-quick button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.s === c.symbol)));
    if (run) runGrowth();
  }
  function fillGrowthSelects() {
    const dl = $("g-companies"); clear(dl);
    state.companies.forEach((c) => dl.append(h("option", { value: companyLabel(c) })));
    const input = $("g-company");
    input.onchange = () => {
      const c = resolveCompany(input.value);
      if (c) pickCompany(c, false);
      else $("g-company-hint").textContent = "No match - pick a company from the list.";
    };
    const quick = QUICK.map(companyBy).filter(Boolean);
    set($("g-quick"), quick.length ? [h("span", { class: "meta" }, "Try"),
      ...quick.map((c) => h("button", { type: "button", class: "chip-btn", "data-s": c.symbol, "aria-pressed": "false", onclick: () => pickCompany(c, true) }, c.short_name || c.symbol))] : []);
    const first = companyBy(g.symbol) || state.companies[0];
    if (first) pickCompany(first, false);
  }
  $("g-basis").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-v]"); if (!b) return;
    g.basis = b.dataset.v;
    $("g-basis").querySelectorAll("button").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
  });
  $("g-form").addEventListener("submit", (e) => { e.preventDefault(); runGrowth(); });

  const num = (s) => { const n = parseFloat(String(s).replace(/[^0-9.+-]/g, "")); return Number.isFinite(n) ? n : 0; };
  const signed = (n, d = 2) => `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toFixed(d)}`;
  const tone = (n) => (n > 0 ? "up" : n < 0 ? "down" : "flat");

  function contributionChart(r) {
    const rows = r.components.map((c) => ({ name: c.segment, v: num(c.contribution_pp), kind: tone(num(c.contribution_pp)), tip: `${c.segment}: ${c.before_display} → ${c.now_display} (${c.segment_growth})` }));
    const resid = num(r.residual_pp);
    if (Math.abs(resid) >= 0.005) rows.push({ name: "Residual", v: resid, kind: "resid", tip: "Eliminations, unallocated revenue and segments that couldn't be matched" });
    rows.sort((a, b) => (a.kind === "resid") - (b.kind === "resid") || b.v - a.v);
    const pos = Math.max(0, ...rows.map((x) => x.v)), neg = Math.max(0, ...rows.map((x) => -x.v));
    const span = Math.max(pos + neg, 0.01), zero = (neg / span) * 100;
    const hasNeg = neg > 0;
    const tipEl = h("div", { class: "g-tip", role: "status", hidden: true });
    const chart = h("div", { class: "g-chart", role: "img",
      "aria-label": "Contribution to revenue growth by segment, in percentage points: " + rows.map((x) => `${x.name} ${signed(x.v)}`).join(", ") },
      rows.map((x) => {
        const w = (Math.abs(x.v) / span) * 100;
        const bar = h("div", { class: `g-bar ${x.kind}${x.v < 0 ? " neg" : ""}`,
          style: x.v < 0 ? `right:${100 - zero}%;width:${w}%` : `left:${zero}%;width:${w}%` });
        const row = h("div", { class: "g-crow", tabindex: "0" },
          h("span", { class: "g-cname", title: x.name }, x.name),
          h("span", { class: "g-track" }, hasNeg ? h("span", { class: "g-zero", style: `left:${zero}%` }) : null, bar),
          h("span", { class: "g-cval" }, `${signed(x.v)} pp`));
        const show = () => { tipEl.textContent = x.tip; tipEl.hidden = false; };
        const hide = () => { tipEl.hidden = true; };
        row.addEventListener("mouseenter", show); row.addEventListener("focus", show);
        row.addEventListener("mouseleave", hide); row.addEventListener("blur", hide);
        return row;
      }));
    return h("div", { class: "g-chart-wrap" }, chart, tipEl);
  }

  async function runGrowth() {
    const c = resolveCompany($("g-company").value);
    if (!c) { $("g-company-hint").textContent = "Pick a company from the list first."; $("g-company").focus(); return; }
    if (c.symbol !== g.symbol) pickCompany(c, false);
    const btn = $("g-run"); btn.disabled = true;
    set($("growth-result"), spinner(`Reading ${c.short_name || c.name}'s segment rows from both filings…`));
    try {
      const qs = new URLSearchParams({ symbol: c.symbol, basis: g.basis, period_end: $("g-period").value });
      const r = await api(`/api/verify/growth-breakdown?${qs}`);
      const docs = (r.documents || []).map((d) => h("a", { class: "g-doc", href: d.url || "#", target: "_blank", rel: "noopener noreferrer" },
        h("strong", {}, d.period, " ↗"), h("span", { class: "meta" }, d.filed_at ? `Filed ${fmtDate(d.filed_at)}` : "XBRL filing", d.sha256 ? ` · sha256 ${d.sha256.slice(0, 10)}…` : "")));
      if (!r.available) {
        set($("growth-result"), h("div", { class: "card g-empty" }, h("h2", {}, "No breakdown for this pair of quarters"), h("p", { class: "muted" }, r.message),
          docs.length ? h("div", { class: "g-docs" }, docs) : null));
        return;
      }
      const growth = num(r.total.growth_pct ?? r.total.growth_display);
      const top = [...r.components].sort((a, b) => num(b.contribution_pp) - num(a.contribution_pp))[0];
      const drag = [...r.components].sort((a, b) => num(a.contribution_pp) - num(b.contribution_pp))[0];
      const stat = (label, value, sub, cls) => h("div", { class: `g-stat ${cls || ""}` }, h("span", { class: "g-stat-l" }, label), h("strong", { title: value }, value), sub ? h("span", { class: "g-stat-s" }, sub) : null);
      const rows = r.components.map((x) => {
        const pp = num(x.contribution_pp);
        return [
          h("tr", {},
            h("td", {}, h("div", { class: "g-seg" }, h("span", { class: `g-dot ${tone(pp)}` }), h("span", {}, x.segment)),
              x.before_name ? h("div", { class: "meta" }, `Reported earlier as “${x.before_name}”`) : null),
            h("td", { class: "num" }, x.before_display), h("td", { class: "num" }, x.now_display),
            h("td", { class: "num" }, x.change_display),
            h("td", { class: "num" }, h("span", { class: `g-pill ${tone(num(x.segment_growth))}` }, x.segment_growth)),
            h("td", { class: "num" }, x.share_now != null ? `${x.share_now}%` : "–"),
            h("td", { class: "num strong" }, `${signed(pp)} pp`),
            h("td", { class: "g-src" }, h("details", {}, h("summary", {}, "XBRL"),
              h("pre", { class: "xbrl" }, [x.rows.before_label, x.rows.before, x.rows.now_label, x.rows.now].filter(Boolean).join("\n"))))),
        ];
      });
      set($("growth-result"),
        h("div", { class: "card g-result" },
          h("div", { class: "g-title" },
            h("div", {}, h("div", { class: "kicker" }, `${r.symbol} · ${r.basis.toUpperCase()}`),
              h("h2", {}, r.company, " revenue ", h("span", { class: `g-hl ${tone(growth)}` }, r.total.growth_display), ` ${r.basis_text}`),
              h("p", { class: "small muted" }, `${r.period} vs ${r.prior_period}`))),
          h("div", { class: "g-stats" },
            stat("Revenue now", r.total.now_display, r.period.split(" (")[0]),
            stat("Revenue before", r.total.before_display, r.prior_period.split(" (")[0]),
            stat("Growth", r.total.growth_display, r.basis_text, tone(growth)),
            top ? stat("Biggest driver", top.segment, `${signed(num(top.contribution_pp))} pp of growth`) : null,
            drag && num(drag.contribution_pp) < 0 ? stat("Biggest drag", drag.segment, `${signed(num(drag.contribution_pp))} pp`, "down") : null),
          h("h3", {}, "Where the growth came from"),
          h("p", { class: "small muted g-sub" }, `Each bar is a segment's share of the ${r.total.growth_display} change, in percentage points. Hover a bar for the figures.`),
          contributionChart(r),
          h("h3", {}, "Segment detail"),
          h("div", { class: "table-wrap" }, h("table", { class: "g-table" },
            h("thead", {}, h("tr", {}, ["Segment", "Before", "Now", "Change", "Segment growth", "Share now", "Contribution", ""].map((t, i) => h("th", { class: i && i < 7 ? "num" : null }, t)))),
            h("tbody", {}, rows.flat(),
              h("tr", { class: "g-resid" }, h("td", {}, h("div", { class: "g-seg" }, h("span", { class: "g-dot resid" }), "Residual"),
                h("div", { class: "meta" }, "Eliminations, unallocated, unmatched")), h("td"), h("td"), h("td"), h("td"), h("td"),
                h("td", { class: "num strong" }, `${signed(num(r.residual_pp))} pp`), h("td"))),
            h("tfoot", {}, h("tr", {}, h("td", {}, "Total revenue"), h("td", { class: "num" }, r.total.before_display), h("td", { class: "num" }, r.total.now_display),
              h("td"), h("td", { class: "num" }, h("span", { class: `g-pill ${tone(growth)}` }, r.total.growth_display)), h("td"),
              h("td", { class: "num strong" }, `${signed(growth)} pp`), h("td"))))),
          r.gaps.length ? h("div", { class: "g-notes" }, h("strong", {}, "Notes"), h("ul", {}, r.gaps.map((x) => h("li", {}, x)))) : null,
          h("div", { class: "calc g-formula" }, h("span", { class: "meta" }, "How it's calculated"), h("div", { class: "formula" }, r.formula)),
          h("h3", {}, "Source filings"),
          h("div", { class: "g-docs" }, docs)));
    } catch (e) { set($("growth-result"), errorBox(e)); }
    finally { btn.disabled = false; }
  }
  async function loadIpos() {
    try {
      const list = await api("/api/verify/ipo-proceeds");
      const s = $("ipo-select"); clear(s); list.forEach((i) => s.append(h("option", { value: i.ipo_id }, i.company)));
      if (!list.length) set($("ipo-result"), h("div", { class: "card empty" }, "No IPOs are stored."));
    } catch (e) { set($("ipo-result"), errorBox(e)); }
  }
  $("ipo-run").addEventListener("click", async () => {
    const id = $("ipo-select").value; if (!id) return;
    try {
      const r = await api(`/api/verify/ipo-proceeds/${encodeURIComponent(id)}`);
      set($("ipo-result"), h("div", { class: "card" }, h("h2", {}, `${r.company} (${r.symbol})`),
        h("div", { class: "small muted" }, `Listed ${fmtDate(r.listing_date)} · fresh issue ₹${r.fresh_issue_cr ?? "n/a"} crore`),
        h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, ["Planned use", "Planned", "Spent", "Reallocated"].map((t) => h("th", {}, t)))),
          h("tbody", {}, r.items.map((i) => h("tr", {}, h("td", {}, i.use), h("td", {}, i.planned_text, h("div", { class: "meta" }, i.planned_status)),
            h("td", {}, h("span", { class: "chip insufficient" }, "unavailable")), h("td", {}, h("span", { class: "chip insufficient" }, "unavailable"))))))),
        h("p", { class: "small" }, h("strong", {}, "Planned amounts: "), r.planned_source),
        h("ul", { class: "small muted" }, r.limitations.map((l) => h("li", {}, l)))));
    } catch (e) { set($("ipo-result"), errorBox(e)); }
  });

  // ---------- boot ----------
  receiveExtensionText();
  (async () => { if (await loadSession()) { try { await loadReference(); } catch (e) { set($("session"), errorBox(e)); } } })();
})();
