/* Public, read-only view of a published verification receipt. */
(() => {
  "use strict";
  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) { if (v == null || v === false) continue; if (k === "class") el.className = v; else el.setAttribute(k, v); }
    for (const kid of kids.flat()) { if (kid == null || kid === false) continue; el.append(kid instanceof Node ? kid : document.createTextNode(String(kid))); }
    return el;
  }
  const KIND = { source_reported: "Source-reported", reconciled: "Reconciled", verifi_calculated: "VeriFi-calculated" };
  const BASIS = { yoy: "year on year", qoq: "quarter on quarter" };
  const fmt = (iso) => (iso ? new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) : "n/a");
  const root = document.getElementById("receipt");
  const show = (...kids) => { root.replaceChildren(...kids.flat().filter(Boolean)); };

  function inputs(res) {
    return h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Input"), h("th", {}, "Kind"), h("th", { class: "num" }, "Value"))),
      h("tbody", {}, (res.inputs || []).map((x) => h("tr", {}, h("td", {}, x.label), h("td", {}, h("span", { class: `kind ${x.kind}` }, KIND[x.kind] || x.kind)),
        h("td", { class: "num" }, x.display, h("div", { class: "meta" }, x.value)))),
        res.computed_display ? h("tr", {}, h("td", {}, "Result"), h("td", {}, h("span", { class: "kind verifi_calculated" }, KIND.verifi_calculated)), h("td", { class: "num" }, res.computed_display)) : null)));
  }
  function reading(title, res, text) {
    return h("div", { class: "calc" }, h("div", { class: "small muted" }, title), res.formula ? h("div", { class: "formula" }, res.formula) : null,
      inputs(res), res.rule ? h("div", { class: "small muted" }, `Rule: ${res.rule}`) : null, h("div", { class: "small" }, text));
  }

  async function load() {
    const id = location.pathname.split("/").pop();
    let res;
    try { res = await fetch(`/api/public/receipts/${encodeURIComponent(id)}`, { credentials: "omit" }); } catch { show(h("div", { class: "banner error" }, "Couldn't reach VeriFi.")); return; }
    if (res.status === 410) { show(h("div", { class: "card" }, h("h2", {}, "Receipt withdrawn"), h("p", {}, "The publisher withdrew this receipt."))); return; }
    if (!res.ok) { show(h("div", { class: "card" }, h("h2", {}, "Receipt not found"), h("p", {}, "Check the link."))); return; }
    const data = await res.json();
    const p = data.payload, r = p.result;
    document.title = `VeriFi receipt - ${r.verdict_label}`;
    show(
      h("div", { class: "card" }, h("div", { class: "kicker" }, "Claim as published"), h("blockquote", {}, p.claim_text),
        p.source_url ? h("div", { class: "small" }, "Read at: ", h("a", { href: p.source_url, rel: "noopener noreferrer nofollow", target: "_blank" }, p.source_url),
          h("div", { class: "meta" }, p.source_url_note)) : null,
        h("div", { class: "meta" }, `Published ${fmt(p.published_at)} · receipt ${data.receipt_id}`)),
      h("div", { class: `verdict v-${r.verdict}` }, h("span", { class: "badge" }, r.verdict_label), h("h2", {}, r.headline),
        r.subject ? h("div", { class: "small muted" }, r.subject) : null, h("ul", {}, r.explanation.map((e) => h("li", {}, e))),
        r.assumptions && r.assumptions.length ? h("ul", { class: "small muted" }, r.assumptions.map((a) => h("li", {}, a))) : null),
      h("div", { class: "card" }, h("h2", {}, "Calculation"), (r.assertions || []).map((x) => h("div", {}, h("h3", {}, `Claim: "${x.assertion.text}"`),
        x.conditional ? h("div", { class: "interps" }, x.interpretations.map((i) => reading(`If ${BASIS[i.basis]}`, i.result, i.explanation)))
          : [reading(x.result.basis ? `As stated (${BASIS[x.result.basis]})` : "As stated", x.result, x.explanation),
             x.alternate ? reading(`For context: ${BASIS[x.alternate.result.basis]}`, x.alternate.result, x.alternate.explanation) : null]))),
      (r.replacements || []).length ? h("div", { class: "card" }, h("h2", {}, "What the filing supports"), r.replacements.map((x) => h("div", { class: "sentence" }, h("p", {}, h("span", { class: "label" }, x.label), x.sentence)))) : null,
      h("div", { class: "card" }, h("h2", {}, "Evidence"), (r.evidence || []).map((d) => h("div", { class: "evidence-doc" }, h("strong", {}, d.title),
        h("div", { class: "meta" }, `Filed ${fmt(d.filed_at)} · ${d.audited || ""} · ${d.revision || ""}`),
        d.url ? h("a", { href: d.url, rel: "noopener noreferrer", target: "_blank" }, "Open the filing (XBRL) ↗") : null,
        d.facts.map((f) => h("div", {}, h("div", { class: "linkkind" }, f.source.kind === "exact_rows" ? "Exact source rows" : "Document-level link only", " - ", f.source.message),
          (f.source.rows || []).map((row) => h("pre", { class: "xbrl" }, row.raw_line)),
          f.source.sha256 ? h("div", { class: "meta" }, `SHA-256 of the filing file read: ${f.source.sha256}`) : null))))),
      h("div", { class: "card small" }, h("strong", {}, "Integrity: "), `content SHA-256 ${data.content_sha256} `,
        data.hash_matches ? h("span", { class: "chip ok" }, "matches stored content") : h("span", { class: "chip fail" }, "does not match"),
        h("p", { class: "muted" }, "Receipts are immutable: the content above is exactly what was published. Figures come from the company's consolidated filing with NSE as held by VeriFi at publication.")),
    );
  }
  load();
})();
