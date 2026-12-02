import { useEffect, useState } from "react";
import { AlertTriangle, ArrowUpRight, BadgeCheck, CircleHelp, Database, FileText, Globe2, Layers, LoaderCircle, Newspaper, ScanSearch, Trophy, Zap } from "lucide-react";
import { api, type Brief, type CompanyMetrics, type ComparisonRow, type DatabaseAnswer as Answer } from "../services/api";
import { ago, inr, pct } from "../lib/format";
import { QuarterBars } from "../industry/charts";
import "./answer.css";

const fmtDate = (iso: string) => new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });

function fmt(kind: ComparisonRow["kind"], v: number | null | undefined): string {
  if (v == null) return "—";
  if (kind === "inr") return inr(v);
  if (kind === "pct") return pct(v);
  if (kind === "pct_signed") return pct(v, 1, true);
  return "₹" + v.toFixed(2);
}

export function DatabaseAnswer({ answer, researching = false, onRunResearch, onOpenIndustry }: {
  answer: Answer;
  researching?: boolean;
  onRunResearch: () => void;
  onOpenIndustry: () => void;
}) {
  // News/risks/outlook from the web: loaded straight away when the question
  // asks for them, otherwise on request (each brief spends web searches).
  const [brief, setBrief] = useState<{ state: "idle" | "loading" | "done" | "error"; data?: Brief; error?: string }>({ state: "idle" });
  const loadBrief = () => {
    setBrief({ state: "loading" });
    api.brief(answer.query)
      .then((data) => setBrief({ state: "done", data }))
      .catch((e) => setBrief({ state: "error", error: e instanceof Error ? e.message : String(e) }));
  };
  useEffect(() => {
    setBrief({ state: "idle" });
    if (answer.wants_qualitative) loadBrief();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [answer.query]);

  const cos = answer.companies.filter((c) => c.available);
  const title = cos.map((c) => c.short_name).join(" vs ");
  const focus = new Set(answer.focus_metrics);
  const rows = [...answer.comparison].sort((a, b) => Number(focus.has(b.metric)) - Number(focus.has(a.metric)));
  const sharedMax = Math.max(...cos.flatMap((c) => c.quarters.map((q) => q.revenue ?? 0)), 1);
  const synced = answer.synced_at ? ago(answer.synced_at.endsWith("Z") ? answer.synced_at : answer.synced_at + "Z") : null;

  return (
    <section className="dba" aria-label="Answer">
      <header className="dba-head">
        <div>
          <div className="dba-source"><Database size={13} /> Answered from stored filings <span className="dba-speed"><Zap size={12} /> {answer.elapsed_ms} ms</span></div>
          <h2>{answer.intent === "comparison" ? title : `${cos[0]?.name ?? title}`}</h2>
          <p>
            {answer.intent === "comparison" ? "Side-by-side, from each company's own reported results" : "From the company's own reported results"}
            {" · "}{answer.coverage}{synced ? ` · checked against the source ${synced}` : ""}
          </p>
        </div>
        <span className="dba-verified"><BadgeCheck size={15} /> Checked figures</span>
      </header>

      {answer.warnings.length > 0 && <div className="warn-strip"><AlertTriangle size={14} /><span>{answer.warnings.join(" · ")}</span></div>}

      <ol className="dba-summary">
        {answer.summary.map((line, i) => <li key={i} style={{ ["--i" as string]: i }}>{line}</li>)}
      </ol>

      {brief.state !== "idle" && <BriefBlock brief={brief} />}

      {answer.period_label && (
        <PeriodBlock answer={answer} companies={cos} />
      )}

      {answer.intent === "comparison" ? (
        <ComparisonTable rows={rows} companies={cos} focus={focus} />
      ) : (
        <MetricGrid rows={rows} company={cos[0]} focus={focus} />
      )}

      <section className="dba-block">
        <div className="section-title"><span className="eyebrow">Quarterly revenue · as filed{cos.length > 1 ? " · same scale" : ""}</span></div>
        <div className={`dba-trends n${cos.length}`}>
          {cos.map((c) => (
            <div className="dba-trend" key={c.nse}>
              <strong>{c.short_name}</strong>
              <QuarterBars quarters={c.quarters} scaleMax={cos.length > 1 ? sharedMax : undefined} />
            </div>
          ))}
        </div>
      </section>

      <section className="dba-block">
        <div className="section-title"><span className="eyebrow">Sources and checks</span></div>
        <div className={`dba-proof n${cos.length}`}>
          {cos.map((c) => <Proof key={c.nse} company={c} />)}
        </div>
      </section>

      <div className="dba-next">
        <div>
          <strong>{brief.state === "idle" ? "Need news, risks or outlook?" : "Want every claim checked against its source?"}</strong>
          <p>{brief.state === "idle"
            ? "A quick brief summarises the latest web coverage in a few seconds. The verified report goes further: it reads each article and checks every claim against the passage it came from, which takes a few minutes."
            : "The verified report reads each article and checks every claim against the passage it came from. It takes a few minutes the first time; the same question again is instant."}</p>
        </div>
        <div className="dba-next-actions">
          {brief.state === "idle" && <button type="button" className="button button-primary" onClick={loadBrief}><Newspaper size={15} /> News &amp; risks (seconds)</button>}
          <button type="button" className={`button ${brief.state === "idle" ? "button-secondary" : "button-primary"}`} onClick={onRunResearch} disabled={researching}>
            {researching ? <><LoaderCircle size={15} className="spin" /> Verifying…</> : <><ScanSearch size={15} /> Verified report (minutes)</>}
          </button>
          <button type="button" className="button button-secondary" onClick={onOpenIndustry}><Layers size={15} /> Industry view</button>
        </div>
      </div>
    </section>
  );
}

function BriefBlock({ brief }: { brief: { state: string; data?: Brief; error?: string } }) {
  const d = brief.data;
  return (
    <section className="dba-block dba-brief" aria-live="polite">
      <div className="section-title">
        <span className="eyebrow"><Globe2 size={12} /> News, risks and outlook · from the web</span>
        {d && <span className="dba-speed"><Zap size={12} /> {(d.elapsed_ms / 1000).toFixed(1)} s{d.cached ? " · recent" : ""}</span>}
      </div>
      {brief.state === "loading" && <p className="dba-brief-wait"><LoaderCircle size={14} className="spin" /> Reading the latest coverage…</p>}
      {brief.state === "error" && <p className="dba-missing"><AlertTriangle size={14} /> {brief.error}</p>}
      {d && d.points.length === 0 && <p className="dba-missing"><CircleHelp size={14} /> The web search found nothing useful on this. Try the verified report.</p>}
      {d && d.points.length > 0 && <>
        <ul className="dba-brief-points">
          {d.points.map((p, i) => (
            <li key={i}>{p.text}{" "}{p.sources.map((n) => {
              const src = d.sources.find((s) => s.n === n);
              return src ? <a key={n} className="cite" href={src.url} target="_blank" rel="noreferrer" title={`${src.title} - ${src.publisher}`}>{n}</a> : null;
            })}</li>
          ))}
        </ul>
        <ol className="dba-brief-sources">
          {d.sources.map((s) => (
            <li key={s.n} value={s.n}><a href={s.url} target="_blank" rel="noreferrer">{s.title}</a> <span>{s.publisher}{s.date ? ` · ${s.date}` : ""}</span></li>
          ))}
        </ol>
        <p className="dba-note">{d.llm ? "Summarised by AI from search-result excerpts and linked to each source; not checked claim by claim." : "Search-result excerpts as published; the AI summary wasn't available."}</p>
      </>}
    </section>
  );
}

function PeriodBlock({ answer, companies }: { answer: Answer; companies: CompanyMetrics[] }) {
  return (
    <section className="dba-block dba-period">
      <div className="section-title"><span className="eyebrow">The period you asked about</span><h3>{answer.period_label}</h3></div>
      <div className="table-wrap">
        <table className="dba-table">
          <thead><tr><th>Company</th><th className="num">Revenue</th><th className="num">Net profit</th><th className="num">Operating profit</th><th className="num">EPS (diluted)</th><th>Source</th></tr></thead>
          <tbody>
            {companies.map((c) => {
              const pf = answer.period_figures[c.nse];
              if (!pf) return null;
              return pf.found ? (
                <tr key={c.nse}>
                  <td><strong>{c.short_name}</strong></td>
                  <td className="num">{inr(pf.revenue)}</td>
                  <td className="num">{inr(pf.net_income)}</td>
                  <td className="num">{inr(pf.operating_profit)}</td>
                  <td className="num">{pf.eps_diluted != null ? "₹" + pf.eps_diluted.toFixed(2) : "—"}</td>
                  <td>{pf.filing_url ? <a href={pf.filing_url} target="_blank" rel="noreferrer">Filing <ArrowUpRight size={12} /></a> : "—"}</td>
                </tr>
              ) : (
                <tr key={c.nse}><td><strong>{c.short_name}</strong></td><td colSpan={5} className="dba-missing"><CircleHelp size={14} /> {pf.message}</td></tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function ComparisonTable({ rows, companies, focus }: { rows: ComparisonRow[]; companies: CompanyMetrics[]; focus: Set<string> }) {
  return (
    <section className="dba-block">
      <div className="section-title"><span className="eyebrow">Side by side</span></div>
      <div className="table-wrap">
        <table className="dba-table compare">
          <thead>
            <tr>
              <th>Figure</th>
              {companies.map((c) => <th key={c.nse} className="num">{c.short_name}</th>)}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const vals = companies.map((c) => row.values[c.nse]).filter((v): v is number => v != null);
              const max = Math.max(...vals.map(Math.abs), 1e-9);
              return (
                <tr key={row.metric} className={focus.has(row.metric) ? "focus" : ""}>
                  <td>{row.label}</td>
                  {companies.map((c) => {
                    const v = row.values[c.nse];
                    const lead = row.leader === c.nse;
                    return (
                      <td key={c.nse} className={`num ${lead ? "lead" : ""}`}>
                        <span className="dba-val">{lead && <Trophy size={12} aria-label="leads" />}{fmt(row.kind, v)}</span>
                        {(row.kind === "inr" || row.kind === "pct") && v != null && (
                          <span className="dba-bar" aria-hidden="true"><i style={{ width: `${(Math.abs(v) / max) * 100}%` }} /></span>
                        )}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function MetricGrid({ rows, company, focus }: { rows: ComparisonRow[]; company: CompanyMetrics; focus: Set<string> }) {
  return (
    <section className="dba-block">
      <div className="section-title"><span className="eyebrow">Key figures</span></div>
      <div className="dba-grid">
        {rows.map((row) => (
          <div key={row.metric} className={`dba-metric ${focus.has(row.metric) ? "focus" : ""}`}>
            <span>{row.label}</span>
            <strong>{fmt(row.kind, row.values[company.nse])}</strong>
          </div>
        ))}
      </div>
    </section>
  );
}

function Proof({ company: c }: { company: CompanyMetrics }) {
  const [open, setOpen] = useState(false);
  const checks = c.checks.filter((k) => !k.informational);
  const notes = c.checks.filter((k) => k.informational);
  return (
    <div className="dba-proof-card">
      <div className="dba-proof-head">
        <strong>{c.short_name}</strong>
        <span className={`vstat ${c.verification_status}`}>
          {c.verification_status === "verified" ? <BadgeCheck size={13} /> : <AlertTriangle size={13} />}
          {c.verification_status === "verified" ? "All checks pass" : c.verification_status === "mismatch" ? "A check disagrees" : "Not enough data"}
        </span>
      </div>
      <ul className="dba-checks">
        {checks.map((k) => <li key={k.label} className={k.status}><span>{k.label}</span><em>{k.difference_pct != null ? `Δ ${k.difference_pct.toFixed(2)}%` : k.status}</em></li>)}
      </ul>
      {notes.length > 0 && <p className="dba-note"><AlertTriangle size={12} /> {notes.length} correction{notes.length > 1 ? "s" : ""} to the company's own filing tags - shown in the industry view.</p>}
      <button type="button" className="dba-filings-toggle" onClick={() => setOpen(!open)} aria-expanded={open}>
        <FileText size={13} /> {c.quarters.filter((q) => q.filing_url).length} source filings {open ? "▲" : "▼"}
      </button>
      {open && (
        <ul className="dba-filings">
          {[...c.quarters].reverse().map((q) => (
            <li key={q.period_end}>
              <span>Quarter ended {fmtDate(q.period_end)}</span>
              {q.filing_url && <a href={q.filing_url} target="_blank" rel="noreferrer">XBRL <ArrowUpRight size={11} /></a>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
