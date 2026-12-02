/* VeriFi Assistant - bottom-right chat widget. Self-contained: include
   <script src="/chat-assets/chat.js" defer></script> on any page.
   Replies are built as DOM text nodes (never innerHTML), so model output
   can't inject markup. The conversation lives in this tab's sessionStorage. */
(() => {
  "use strict";
  if (window.__verifiChat) return;
  window.__verifiChat = true;

  const STORE_KEY = "verifi-chat-v1";
  const SUGGESTIONS = [
    "How did Infosys do in its latest quarter?",
    "Compare TCS and Wipro revenue growth",
    "Which NIFTY IT company has the most revenue?",
    "Is it true Infosys's net profit grew 12% YoY in Q1 FY27?",
    "What is the SRIT India IPO money being used for?",
    "What can VeriFi do?",
  ];

  const css = document.createElement("link");
  css.rel = "stylesheet";
  css.href = "/chat-assets/chat.css";
  document.head.append(css);

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    return el;
  }

  // Minimal, safe markdown: paragraphs, "-"/"*"/"1." lists, **bold**, `code`.
  function inline(text) {
    const out = [];
    const re = /(\*\*[^*]+\*\*|`[^`]+`)/g;
    let last = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > last) out.push(text.slice(last, m.index));
      const tok = m[0];
      out.push(tok.startsWith("**") ? h("strong", {}, tok.slice(2, -2)) : h("code", {}, tok.slice(1, -1)));
      last = m.index + tok.length;
    }
    if (last < text.length) out.push(text.slice(last));
    return out;
  }
  function render(text) {
    const frag = document.createDocumentFragment();
    let list = null, para = [];
    const flush = () => { if (para.length) { frag.append(h("p", {}, inline(para.join(" ")))); para = []; } };
    for (const raw of text.replace(/\r/g, "").split("\n")) {
      const line = raw.trim();
      const bullet = line.match(/^(?:[-*•]|\d+[.)])\s+(.*)$/);
      if (bullet) {
        flush();
        if (!list) { list = h(/^\d/.test(line) ? "ol" : "ul", {}); frag.append(list); }
        list.append(h("li", {}, inline(bullet[1])));
      } else if (!line) { flush(); list = null; }
      else { list = null; para.push(line.replace(/^#+\s*/, "")); }
    }
    flush();
    return frag;
  }

  let messages = [];
  try { messages = JSON.parse(sessionStorage.getItem(STORE_KEY) || "[]"); } catch { messages = []; }
  const save = () => { try { sessionStorage.setItem(STORE_KEY, JSON.stringify(messages.slice(-30))); } catch { /* storage unavailable */ } };

  const root = h("div", { class: "vfc-root" });
  const launcher = h("button", { class: "vfc-launcher", type: "button", "aria-haspopup": "dialog", "aria-expanded": "false" },
    svgIcon(), "Ask VeriFi");
  const log = h("div", { class: "vfc-log", role: "log", "aria-live": "polite", "aria-label": "Conversation" });
  const input = h("textarea", { rows: "1", maxlength: "2000", placeholder: "Ask about a company, a claim or an IPO…", "aria-label": "Message" });
  const send = h("button", { class: "vfc-send", type: "submit" }, "Send");
  const form = h("form", { class: "vfc-form" }, input, send);
  const panel = h("section", { class: "vfc-panel", role: "dialog", "aria-modal": "false", "aria-labelledby": "vfc-title", hidden: true },
    h("div", { class: "vfc-head" },
      h("h2", { id: "vfc-title" }, "VeriFi Assistant", h("small", {}, "Answers from VeriFi's filings and reports")),
      h("button", { class: "vfc-icon-btn", type: "button", title: "Start a new conversation", onclick: reset }, "New chat"),
      h("button", { class: "vfc-icon-btn", type: "button", "aria-label": "Close assistant", onclick: close }, "✕")),
    log, form,
    h("div", { class: "vfc-foot" }, "Figures come from VeriFi's stored NSE filings and IPO reports. Not investment advice."));
  root.append(launcher, panel);
  document.body.append(root);

  function svgIcon() {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("fill", "none"); svg.setAttribute("aria-hidden", "true");
    const p = document.createElementNS(ns, "path");
    p.setAttribute("d", "M4 5.5A2.5 2.5 0 0 1 6.5 3h11A2.5 2.5 0 0 1 20 5.5v8a2.5 2.5 0 0 1-2.5 2.5H10l-4.5 4v-4A2.5 2.5 0 0 1 4 13.5z");
    p.setAttribute("stroke", "currentColor"); p.setAttribute("stroke-width", "2"); p.setAttribute("stroke-linejoin", "round");
    svg.append(p);
    return svg;
  }

  let opener = launcher;
  window.addEventListener("verifi:ask", () => { opener = document.activeElement; open(); });
  function open() {
    panel.hidden = false; launcher.hidden = true; launcher.setAttribute("aria-expanded", "true");
    draw(); input.focus();
  }
  function close() {
    panel.hidden = true; launcher.hidden = false; launcher.setAttribute("aria-expanded", "false"); opener?.focus();
  }
  function reset() { messages = []; save(); draw(); input.focus(); }
  launcher.addEventListener("click", open);
  panel.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });

  function bubble(m) {
    if (m.role === "user") return h("div", { class: "vfc-msg vfc-user" }, m.content);
    if (m.role === "error") {
      const box = h("div", { class: "vfc-msg vfc-error", role: "alert" }, m.content);
      if (m.needsSession) box.append(h("div", {}, h("button", { class: "vfc-btn", type: "button", onclick: startGuest }, "Start a guest session")));
      return box;
    }
    const box = h("div", { class: "vfc-msg vfc-bot" }, render(m.content));
    if (m.sources && m.sources.length) {
      box.append(h("div", { class: "vfc-sources" }, "Sources:",
        m.sources.map((s) => h("a", { href: s.url, target: s.url.startsWith("http") ? "_blank" : null, rel: "noopener noreferrer" }, s.label))));
    }
    if (m.llm === false) box.append(h("div", { class: "vfc-meta" }, "Shown without AI wording - the model was unavailable."));
    return box;
  }
  function draw(typing = false) {
    log.replaceChildren();
    if (!messages.length) {
      log.append(h("div", { class: "vfc-welcome" },
        h("p", {}, h("strong", {}, "Hi! I'm VeriFi's assistant. "),
          "Ask me about NIFTY IT companies' results, check a claim, or ask about an IPO VeriFi covers. I only quote figures from VeriFi's stored filings and reports."),
        h("div", { class: "vfc-chips" }, SUGGESTIONS.map((s) => h("button", { class: "vfc-chip", type: "button", onclick: () => ask(s) }, s)))));
    }
    messages.forEach((m) => log.append(bubble(m)));
    if (typing) log.append(h("div", { class: "vfc-msg vfc-bot vfc-typing", "aria-label": "Assistant is typing" }, h("span"), h("span"), h("span")));
    log.scrollTop = log.scrollHeight;
  }

  let busy = false;
  async function ask(text) {
    text = (text || "").trim();
    if (!text || busy) return;
    busy = true; send.disabled = true;
    messages = messages.filter((m) => m.role !== "error");
    messages.push({ role: "user", content: text });
    save(); draw(true); input.value = ""; autosize();
    const payload = messages.filter((m) => m.role === "user" || m.role === "assistant").slice(-10).map((m) => ({ role: m.role, content: m.content }));
    try {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 120000);
      const res = await fetch("/api/chat", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ messages: payload }), signal: ctrl.signal });
      clearTimeout(timer);
      if (res.status === 401) {
        messages.push({ role: "error", content: "The assistant needs a VeriFi session. Sign in, or start a guest session to try it.", needsSession: true, retry: text });
      } else if (!res.ok) {
        let detail = `The assistant couldn't answer (HTTP ${res.status}).`;
        try { const b = await res.json(); if (b.detail) detail = typeof b.detail === "string" ? b.detail : detail; } catch { /* not JSON */ }
        messages.push({ role: "error", content: detail + " Please try again." });
      } else {
        const b = await res.json();
        messages.push({ role: "assistant", content: b.reply, sources: b.sources || [], llm: b.llm });
      }
    } catch (e) {
      messages.push({ role: "error", content: e.name === "AbortError" ? "That took too long - please try again." : "Couldn't reach VeriFi. Check your connection and try again." });
    } finally {
      busy = false; send.disabled = false; save(); draw(); input.focus();
    }
  }
  async function startGuest() {
    const pending = [...messages].reverse().find((m) => m.role === "error" && m.retry);
    try {
      const r = await fetch("/api/auth/demo", { method: "POST", credentials: "same-origin" });
      if (!r.ok) throw new Error();
      messages = messages.filter((m) => m.role !== "error");
      if (pending) { messages = messages.filter((m, i, arr) => !(m.role === "user" && m.content === pending.retry && i === arr.length - 1)); save(); ask(pending.retry); }
      else { save(); draw(); }
    } catch { messages.push({ role: "error", content: "Couldn't start a guest session." }); draw(); }
  }

  function autosize() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 120) + "px"; }
  input.addEventListener("input", autosize);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(input.value); } });
  form.addEventListener("submit", (e) => { e.preventDefault(); ask(input.value); });
})();
