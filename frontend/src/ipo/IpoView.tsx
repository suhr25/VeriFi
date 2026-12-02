import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  AlertTriangle, ArrowRight, Banknote, Building2, Calendar, ChevronRight, CircleDollarSign,
  Database, FileText, Landmark, Layers, ListOrdered, Loader2, PieChart, Scale, Search, Send, ShieldCheck,
  Sparkles, ThumbsDown, ThumbsUp, TrendingUp, Users,
} from "lucide-react";
import { ipoApi, type IpoDetail, type IpoSummary, type NseIpo, type NseIpoAnswer, type NseIpoDetail, type NseIpoSearch } from "../services/api";
import { Tabs } from "../components/Tabs";
import "./ipo.css";

const DASH = "—";

function formatDate(iso?: string | null): string {
  if (!iso) return DASH;
  return new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}

function crore(value?: number | null): string {
  if (value == null || !Number.isFinite(value)) return DASH;
  return `₹${value.toLocaleString("en-IN", { maximumFractionDigits: 1 })} Cr`;
}

function rupees(value?: number | null): string {
  if (value == null || !Number.isFinite(value)) return DASH;
  return `₹${value.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}

function priceBand(ipo: IpoSummary): string {
  if (ipo.price_band_low == null && ipo.price_band_high == null) return DASH;
  if (ipo.price_band_low === ipo.price_band_high) return rupees(ipo.price_band_low);
  return `${rupees(ipo.price_band_low)} – ${rupees(ipo.price_band_high)}`;
}

const STATUS_LABEL: Record<string, string> = { upcoming: "Upcoming", open: "Open now", closed: "Closed", listed: "Listed" };

function StatusPill({ status }: { status: string }) {
  return <span className={`ipo-status ipo-status-${status}`}>{status === "open" && <i className="ipo-status-dot" />}{STATUS_LABEL[status] ?? status}</span>;
}

const STATUS_FILTERS: { id: "" | "open" | "upcoming" | "closed" | "listed"; label: string }[] = [
  { id: "", label: "All" }, { id: "open", label: "Open now" }, { id: "upcoming", label: "Upcoming" },
  { id: "closed", label: "Closed" }, { id: "listed", label: "Listed" },
];
const BOARDS: { id: "" | "mainboard" | "sme"; label: string }[] = [{ id: "mainboard", label: "Mainboard" }, { id: "sme", label: "SME" }, { id: "", label: "All boards" }];
const PAGE = 48;

function nsePrice(ipo: NseIpo): string {
  if (ipo.price_band_low == null && ipo.price_band_high == null) return DASH;
  if (ipo.price_band_low === ipo.price_band_high) return rupees(ipo.price_band_low);
  return `${rupees(ipo.price_band_low)} – ${rupees(ipo.price_band_high)}`;
}

export function IpoListView({ onOpenNse }: { onOpenNse: (symbol: string) => void }) {
  const [q, setQ] = useState("");
  const [board, setBoard] = useState<"" | "mainboard" | "sme">("mainboard");
  const [status, setStatus] = useState<"" | "open" | "upcoming" | "closed" | "listed">("");
  const [limit, setLimit] = useState(PAGE);
  const [data, setData] = useState<NseIpoSearch | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => { setLimit(PAGE); }, [q, board, status]);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    const timer = window.setTimeout(() => {
      ipoApi.catalog({ q: q.trim(), board, status, limit })
        .then((res) => { if (!cancelled) { setData(res); setError(""); } })
        .catch((cause) => { if (!cancelled) setError(cause instanceof Error ? cause.message : String(cause)); })
        .finally(() => { if (!cancelled) setLoading(false); });
    }, q ? 200 : 0);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [q, board, status, limit]);

  const countFor = (id: string) => !data ? null : id ? data.counts[id as keyof NseIpoSearch["counts"]] : Object.values(data.counts).reduce((a, b) => a + b, 0);

  return <div className="view-anim">
    <section className="hero">
      <div>
        <div className="hero-kicker"><Building2 size={13} /> IPO Centre</div>
        <h1>IPOs</h1>
        <p>Every IPO on NSE, mainboard and SME: open, upcoming, closed and listed. Search any company, see its issue details and subscription, and ask about GMP, listing gains, profit or anything else.</p>
      </div>
      <div className="hero-note"><ShieldCheck size={15} /><span>Issue facts come from NSE; GMP and market views come from cited web sources.</span></div>
    </section>

    <section className="ipo-search">
      <div className="ipo-search-box">
        <Search size={16} aria-hidden="true" />
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search by company or NSE symbol, e.g. Tata Capital, LICI, Hyundai" aria-label="Search IPOs" autoFocus />
        {loading && <Loader2 size={15} className="spin" aria-hidden="true" />}
      </div>
      <div className="ipo-filters">
        <div className="ipo-seg" role="group" aria-label="Board">
          {BOARDS.map((b) => <button type="button" key={b.id} className={board === b.id ? "on" : ""} aria-pressed={board === b.id} onClick={() => setBoard(b.id)}>{b.label}</button>)}
        </div>
        <div className="ipo-seg" role="group" aria-label="Status">
          {STATUS_FILTERS.map((f) => <button type="button" key={f.id} className={status === f.id ? "on" : ""} aria-pressed={status === f.id} onClick={() => setStatus(f.id)}>
            {f.label}{countFor(f.id) != null && <em>{countFor(f.id)}</em>}
          </button>)}
        </div>
      </div>
    </section>

    {error && <div className="error-panel"><AlertTriangle size={18} /><div><strong>Could not load IPOs</strong><span>{error}</span></div></div>}

    {!data && !error && <div className="ipo-grid">{[0, 1, 2].map((i) => <div className="ipo-card skeleton" key={i} />)}</div>}

    {data && data.items.length === 0 && <div className="empty-state large">
      <div className="empty-icon"><Search size={22} /></div>
      <h2>No IPO matches “{q}”</h2>
      <p>Try the company's first word or its NSE symbol, or switch to “All boards” - many smaller issues are on the SME board.</p>
    </div>}

    {data && data.items.length > 0 && <>
      <p className="ipo-count">{q ? `${data.total} match${data.total === 1 ? "" : "es"}` : `${data.total} IPOs`}{data.total > data.items.length ? `, showing ${data.items.length}` : ""}</p>
      <div className="ipo-grid">
        {data.items.map((ipo) => (
          <button type="button" className="ipo-card" key={ipo.symbol} onClick={() => onOpenNse(ipo.symbol)}>
            <div className="ipo-card-top">
              <span className="ipo-card-mono">{ipo.company_name.slice(0, 1).toUpperCase()}</span>
              <StatusPill status={ipo.status} />
            </div>
            <strong className="ipo-card-name">{ipo.company_name}</strong>
            <span className="ipo-card-sub">{ipo.symbol} · NSE · <span className="ipo-board">{ipo.board === "sme" ? "SME" : "Mainboard"}</span></span>
            <div className="ipo-card-stats">
              <div><span>{ipo.issue_price ? "Issue price" : "Price band"}</span><strong>{ipo.issue_price ? rupees(ipo.issue_price) : nsePrice(ipo)}</strong></div>
              <div><span>{ipo.status === "listed" ? "Listed on" : "Closes"}</span><strong>{formatDate(ipo.status === "listed" ? ipo.listing_date : ipo.close_date)}</strong></div>
              <div><span>Subscribed</span><strong>{ipo.subscription_times != null ? `${ipo.subscription_times}x` : DASH}</strong></div>
            </div>
            <div className="ipo-card-dates"><Calendar size={13} /><span>{formatDate(ipo.open_date)} – {formatDate(ipo.close_date)}</span></div>
            <div className="ipo-card-cta">Details, GMP & ask <ArrowRight size={14} /></div>
          </button>
        ))}
      </div>
      {data.total > data.items.length && <div className="ipo-more"><button type="button" className="button" onClick={() => setLimit((l) => l + PAGE)} disabled={loading}>{loading && <Loader2 size={15} className="spin" />} Show more</button></div>}
    </>}
  </div>;
}

const SUGGESTED = ["What is the latest GMP?", "What was the listing gain?", "How many times was it subscribed?", "What are its revenue and profit?", "What do analysts say - apply or avoid?"];

function NseAskPanel({ symbol }: { symbol: string }) {
  const [question, setQuestion] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [thread, setThread] = useState<NseIpoAnswer[]>([]);

  const ask = async (text = question) => {
    const trimmed = text.trim();
    if (!trimmed || loading) return;
    setLoading(true); setError(""); setQuestion(trimmed);
    try {
      const res = await ipoApi.nseAsk(symbol, trimmed);
      setThread((t) => [res, ...t]);
      setQuestion("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally { setLoading(false); }
  };

  return <div className="ipo-ask">
    <div className="ipo-ask-label"><Sparkles size={15} /><label htmlFor="nse-ask-input">Ask anything about this IPO</label></div>
    <div className="ipo-ask-row">
      <input id="nse-ask-input" value={question} placeholder="e.g. What is the GMP today?" disabled={loading}
        onChange={(e) => setQuestion(e.target.value)} onKeyDown={(e) => e.key === "Enter" && ask()} />
      <button type="button" className="button button-primary" onClick={() => ask()} disabled={loading || !question.trim()}>
        {loading ? <><Loader2 size={15} className="spin" /> Thinking</> : <><Send size={15} /> Ask</>}
      </button>
    </div>
    <div className="example-chips">{SUGGESTED.map((s) => <button type="button" key={s} onClick={() => ask(s)} disabled={loading}>{s}</button>)}</div>
    {error && <div className="error-panel" style={{ marginTop: 12 }}><AlertTriangle size={16} /><div><strong>Couldn't answer</strong><span>{error}</span></div></div>}
    {thread.length > 0 && <div className="ipo-thread">
      {thread.map((turn, i) => <div className="ipo-turn" key={thread.length - i}>
        <div className="ipo-turn-q"><span className="ipo-turn-avatar">Q</span>{turn.question}</div>
        <div className="ipo-turn-a">
          <span className="ipo-turn-avatar a">A</span>
          <div>
            <p>{turn.answer}</p>
            {turn.sources.length > 0 && <ol className="ipo-sources">{turn.sources.map((s) => <li key={s.n}>
              <a href={s.url} target="_blank" rel="noreferrer"><span>[{s.n}]</span> {s.title}</a><em>{s.publisher}{s.date ? ` · ${s.date}` : ""}</em>
            </li>)}</ol>}
            <span className="ipo-turn-tag"><ShieldCheck size={11} /> {turn.llm ? "Summarised only from the sources listed" : "AI unavailable - sources shown as they are"} · {turn.cached ? "instant" : `${(turn.elapsed_ms / 1000).toFixed(1)}s`}</span>
          </div>
        </div>
      </div>)}
    </div>}
  </div>;
}

const ISSUE_LABELS: Record<string, string> = {
  issue_size: "Issue size", issue_type: "Issue type", price_range: "Price range", discount: "Discount", face_value: "Face value",
  bid_lot: "Bid lot", min_order: "Minimum order", retail_max: "Max retail application", lead_managers: "Lead managers",
  registrar: "Registrar", sponsor_bank: "Sponsor bank",
};

export function NseIpoView({ symbol, onBack, onOpenReport }: { symbol: string; onBack: () => void; onOpenReport: (ipoId: string) => void }) {
  const [ipo, setIpo] = useState<NseIpoDetail | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    ipoApi.nseDetail(symbol).then((d) => { if (!cancelled) setIpo(d); })
      .catch((cause) => { if (!cancelled) setError(cause instanceof Error ? cause.message : String(cause)); });
    return () => { cancelled = true; };
  }, [symbol]);

  const back = <button type="button" className="ipo-back" onClick={onBack}><ChevronRight size={14} style={{ transform: "rotate(180deg)" }} /> All IPOs</button>;
  if (error) return <div className="view-anim">{back}<div className="error-panel"><AlertTriangle size={18} /><div><strong>Could not load this IPO</strong><span>{error}</span></div></div></div>;
  if (!ipo) return <div className="view-anim">{back}<div className="ipo-card skeleton" style={{ maxWidth: 640 }} /></div>;

  const issue = ipo.issue ?? {};
  const subscription = ipo.subscription ?? [];
  const links = ipo.links ?? [];
  const total = subscription.find((r) => r.category.toLowerCase() === "total");
  const fin = ipo.financials;
  const lot = (issue.bid_lot || issue.min_order || "").replace(/Equity Shares.*/i, "").trim();

  return <div className="view-anim">
    {back}
    <section className="ipo-detail-head">
      <span className="ipo-detail-mono" aria-hidden="true">{ipo.company_name.slice(0, 1).toUpperCase()}</span>
      <div>
        <h1>{ipo.company_name}</h1>
        <div className="ipo-detail-meta">
          <span className="ipo-symbol">{ipo.symbol}</span><span>NSE</span>
          <span className="ipo-board">{ipo.board === "sme" ? "SME" : "Mainboard"}</span>
          <StatusPill status={ipo.status} />
        </div>
        <p>Open {formatDate(ipo.open_date)} · Close {formatDate(ipo.close_date)} · Listing {formatDate(ipo.listing_date)}</p>
      </div>
      {ipo.stored_id && <button type="button" className="button" onClick={() => onOpenReport(ipo.stored_id!)}><FileText size={15} /> Full report</button>}
    </section>

    <div className="metrics-strip ipo-metrics">
      <div className="metric"><span className="eyebrow">Price band</span><strong>{nsePrice(ipo)}</strong><span className="metric-detail">{ipo.issue_price ? `issue price ${rupees(ipo.issue_price)}` : "per share"}</span></div>
      <div className="metric"><span className="eyebrow">Lot size</span><strong>{lot || DASH}</strong><span className="metric-detail">shares / lot</span></div>
      <div className="metric"><span className="eyebrow">Subscribed</span><strong>{total ? `${total.times}x` : ipo.subscription_times != null ? `${ipo.subscription_times}x` : DASH}</strong><span className="metric-detail">overall</span></div>
      <div className="metric"><span className="eyebrow">Face value</span><strong>{(issue.face_value || DASH).replace(/per Equity Share/i, "").trim()}</strong><span className="metric-detail">{issue.registrar || "per share"}</span></div>
    </div>

    <div className="result-panel"><NseAskPanel symbol={ipo.symbol} /></div>

    {fin && <div className="result-panel">
      <h2 className="ipo-h2"><TrendingUp size={16} /> Results since listing</h2>
      <div className="ipo-kv">
        <div><span>Revenue, last 4 quarters</span><strong>{crore(fin.revenue_ttm_cr)}</strong></div>
        <div><span>Net profit, last 4 quarters</span><strong>{crore(fin.net_income_ttm_cr)}</strong></div>
        <div><span>Operating margin</span><strong>{fin.operating_margin_pct != null ? `${fin.operating_margin_pct}%` : DASH}</strong></div>
        <div><span>Net margin</span><strong>{fin.net_margin_pct != null ? `${fin.net_margin_pct}%` : DASH}</strong></div>
      </div>
      <div className="table-wrap" style={{ marginTop: 12 }}><table><thead><tr><th>Quarter ended</th><th>Revenue</th><th>Net profit</th></tr></thead>
        <tbody>{fin.quarters.map((q) => <tr key={q.period_end}><td>{formatDate(q.period_end)}</td><td>{crore(q.revenue_cr)}</td><td>{crore(q.net_income_cr)}</td></tr>)}</tbody></table></div>
    </div>}

    {subscription.length > 0 && <div className="result-panel">
      <h2 className="ipo-h2"><Users size={16} /> Subscription by category</h2>
      <div className="table-wrap"><table><thead><tr><th>Category</th><th>Times subscribed</th></tr></thead>
        <tbody>{subscription.map((r, i) => <tr key={i} className={r.category.toLowerCase() === "total" ? "ipo-total" : ""}><td>{r.category}</td><td>{r.times}x</td></tr>)}</tbody></table></div>
    </div>}

    {(Object.keys(issue).length > 0 || links.length > 0) && <div className="result-panel">
      <h2 className="ipo-h2"><Layers size={16} /> Issue details</h2>
      <div className="ipo-kv">{Object.entries(issue).map(([k, v]) => <div key={k} className={v.length > 80 ? "wide" : ""}><span>{ISSUE_LABELS[k] ?? humanizeKey(k)}</span><strong>{v}</strong></div>)}</div>
      <div className="ipo-links">{links.map((l) => <a key={l.url} href={l.url} target="_blank" rel="noreferrer"><FileText size={13} /> {l.label}</a>)}
        <a href={ipo.nse_url} target="_blank" rel="noreferrer"><ArrowRight size={13} /> NSE issue page</a></div>
    </div>}
  </div>;
}

type DetailTab = string;

const SECTION_META: { key: string; label: string; icon: ReactNode }[] = [
  { key: "financials", label: "Financials", icon: <TrendingUp size={15} /> },
  { key: "balance_sheet", label: "Balance sheet", icon: <Landmark size={15} /> },
  { key: "cash_flow", label: "Cash flow", icon: <Banknote size={15} /> },
  { key: "order_book", label: "Order book", icon: <ListOrdered size={15} /> },
  { key: "segments", label: "Revenue by segment", icon: <PieChart size={15} /> },
  { key: "valuation", label: "Valuation", icon: <CircleDollarSign size={15} /> },
  { key: "subscription", label: "Subscription", icon: <Users size={15} /> },
  { key: "objects_of_issue", label: "Objects of the issue", icon: <Layers size={15} /> },
  { key: "strengths", label: "Strengths", icon: <ThumbsUp size={15} /> },
  { key: "concerns", label: "Concerns", icon: <ThumbsDown size={15} /> },
  { key: "risk_factors", label: "Risk factors", icon: <AlertTriangle size={15} /> },
  { key: "verdict", label: "Verdict", icon: <Scale size={15} /> },
];

function humanizeKey(key: string): string {
  return key.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

function PayloadSection({ data }: { data: unknown }) {
  if (data == null) return null;
  if (Array.isArray(data)) {
    if (data.length === 0) return null;
    if (typeof data[0] === "object" && data[0] !== null) {
      const columns = Object.keys(data[0] as Record<string, unknown>);
      return <div className="table-wrap"><table><thead><tr>{columns.map((c) => <th key={c}>{humanizeKey(c)}</th>)}</tr></thead>
        <tbody>{(data as Record<string, unknown>[]).map((row, i) => <tr key={i}>{columns.map((c) => <td key={c}>{String(row[c] ?? DASH)}</td>)}</tr>)}</tbody></table></div>;
    }
    return <ul className="ipo-list">{data.map((item, i) => <li key={i}>{String(item)}</li>)}</ul>;
  }
  if (typeof data === "object") {
    return <div className="ipo-kv">{Object.entries(data as Record<string, unknown>).map(([k, v]) => <div key={k}><span>{humanizeKey(k)}</span><strong>{String(v)}</strong></div>)}</div>;
  }
  return <p>{String(data)}</p>;
}

function AskPanel({ ipoId, hasReport }: { ipoId: string; hasReport: boolean }) {
  const [question, setQuestion] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [thread, setThread] = useState<{ question: string; answer: string; grounded: boolean }[]>([]);

  const ask = async () => {
    const trimmed = question.trim();
    if (!trimmed || loading) return;
    setLoading(true); setError("");
    try {
      const res = await ipoApi.ask(ipoId, trimmed);
      setThread((t) => [...t, { question: trimmed, answer: res.answer, grounded: res.grounded }]);
      setQuestion("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally { setLoading(false); }
  };

  return <div className="ipo-ask">
    <div className="ipo-ask-label"><Search size={15} /><label htmlFor="ipo-ask-input">Ask anything about this IPO's report</label></div>
    <div className="ipo-ask-row">
      <input id="ipo-ask-input" value={question} placeholder={hasReport ? "e.g. What is the company's revenue growth over the last 3 years?" : "No report stored yet"}
        disabled={!hasReport || loading} onChange={(e) => setQuestion(e.target.value)} onKeyDown={(e) => e.key === "Enter" && ask()} />
      <button type="button" className="button button-primary" onClick={ask} disabled={!hasReport || loading || !question.trim()}>
        {loading ? <><Loader2 size={15} className="spin" /> Thinking</> : <><Send size={15} /> Ask</>}
      </button>
    </div>
    {!hasReport && <p className="ipo-ask-hint">The official report for this IPO hasn't been added yet, so there's nothing to search.</p>}
    {error && <div className="error-panel" style={{ marginTop: 12 }}><AlertTriangle size={16} /><div><strong>Couldn't answer</strong><span>{error}</span></div></div>}
    {thread.length > 0 && <div className="ipo-thread">
      {thread.map((turn, i) => <div className="ipo-turn" key={i}>
        <div className="ipo-turn-q"><span className="ipo-turn-avatar">Q</span>{turn.question}</div>
        <div className="ipo-turn-a">
          <span className="ipo-turn-avatar a">A</span>
          <div><p>{turn.answer}</p><span className="ipo-turn-tag"><ShieldCheck size={11} /> {turn.grounded ? "From the stored report" : "Most relevant excerpt"}</span></div>
        </div>
      </div>)}
    </div>}
  </div>;
}

export function IpoDetailView({ ipoId, onBack }: { ipoId: string; onBack: () => void }) {
  const [ipo, setIpo] = useState<IpoDetail | null>(null);
  const [error, setError] = useState("");
  const [tab, setTab] = useState<DetailTab>("ask");

  useEffect(() => {
    let cancelled = false;
    setIpo(null); setError("");
    ipoApi.get(ipoId).then((data) => { if (!cancelled) setIpo(data); })
      .catch((cause) => { if (!cancelled) setError(cause instanceof Error ? cause.message : String(cause)); });
    return () => { cancelled = true; };
  }, [ipoId]);

  const sections = useMemo(() => {
    if (!ipo) return [] as { id: DetailTab; label: string; icon: ReactNode; render: () => ReactNode }[];
    const payload = ipo.payload ?? {};
    const has = (k: string) => Array.isArray(payload[k]) ? (payload[k] as unknown[]).length > 0 : payload[k] != null && payload[k] !== "";
    const list: { id: DetailTab; label: string; icon: ReactNode; render: () => ReactNode }[] = [
      { id: "ask", label: "Ask", icon: <Search size={15} />, render: () => <AskPanel ipoId={ipo.ipo_id} hasReport={ipo.has_report} /> },
    ];
    if (ipo.about || has("overview")) list.push({ id: "overview", label: "Overview", icon: <FileText size={15} />, render: () => <article className="report-text"><p>{ipo.about}</p><PayloadSection data={payload.overview} /></article> });
    const known = new Set(SECTION_META.map((m) => m.key));
    for (const meta of SECTION_META) {
      if (has(meta.key)) list.push({ id: meta.key, label: meta.label, icon: meta.icon, render: () => <article className="report-text"><PayloadSection data={payload[meta.key]} /></article> });
    }
    for (const key of Object.keys(payload)) {
      if (key === "overview" || known.has(key) || !has(key)) continue;
      list.push({ id: key, label: humanizeKey(key), icon: <Sparkles size={15} />, render: () => <article className="report-text"><PayloadSection data={payload[key]} /></article> });
    }
    return list;
  }, [ipo]);

  if (error) return <div className="view-anim"><div className="error-panel"><AlertTriangle size={18} /><div><strong>Could not load this IPO</strong><span>{error}</span></div></div></div>;
  if (!ipo) return <div className="view-anim"><div className="ipo-card skeleton" style={{ maxWidth: 640 }} /></div>;

  const activeSection = sections.find((s) => s.id === tab) ?? sections[0];

  return <div className="view-anim">
    <button type="button" className="ipo-back" onClick={onBack}><ChevronRight size={14} style={{ transform: "rotate(180deg)" }} /> All IPOs</button>
    <section className="ipo-detail-head">
      <span className="ipo-detail-mono" aria-hidden="true">{ipo.company_name.slice(0, 1).toUpperCase()}</span>
      <div>
        <h1>{ipo.company_name}</h1>
        <div className="ipo-detail-meta">
          <span className="ipo-symbol">{ipo.symbol}</span>
          <span>{ipo.exchange}</span>
          <span className="ipo-board">Mainboard</span>
          <StatusPill status={ipo.status} />
        </div>
        <p>Open {formatDate(ipo.open_date)} · Close {formatDate(ipo.close_date)} · Listing {formatDate(ipo.listing_date)}</p>
      </div>
    </section>

    <div className="metrics-strip ipo-metrics">
      <div className="metric"><span className="eyebrow">Price band</span><strong>{priceBand(ipo)}</strong><span className="metric-detail">per share</span></div>
      <div className="metric"><span className="eyebrow">Lot size</span><strong>{ipo.lot_size ?? DASH}</strong><span className="metric-detail">shares / lot</span></div>
      <div className="metric"><span className="eyebrow">Issue size</span><strong>{crore(ipo.issue_size_cr)}</strong><span className="metric-detail">{ipo.fresh_issue_cr != null && ipo.ofs_cr != null ? `${crore(ipo.fresh_issue_cr)} fresh + ${crore(ipo.ofs_cr)} OFS` : "total"}</span></div>
      <div className="metric"><span className="eyebrow">Face value</span><strong>{rupees(ipo.face_value)}</strong><span className="metric-detail">{ipo.registrar || "—"}</span></div>
    </div>

    {!ipo.has_report && <div className="notice-strip"><Database size={15} /><span>Listing details are in - the full report hasn't been added yet, so the Ask box has nothing to search.</span></div>}

    {sections.length > 0 && <div className="ipo-detail-tabs"><Tabs label="IPO detail sections" active={tab} onChange={setTab} tabs={sections.map(({ id, label, icon }) => ({ id, label, icon }))} /></div>}
    <div className="result-panel panel-anim" key={tab}>{activeSection?.render()}</div>
  </div>;
}
