import { useEffect, useMemo, useState } from "react";
import "./industry.css";
import { useDialogFocus } from "../lib/useDialogFocus";
import { AlertTriangle, ArrowDown, ArrowUp, BadgeCheck, Building2, CircleHelp, LoaderCircle, RefreshCw } from "lucide-react";
import { companyApi, type CompanyDetail, type CompanyDirectory, type DirectoryRow } from "../services/api";
import { inr, pct } from "../lib/format";
import { CompanyPanel } from "./IndustryView";
import { MetricsContext, metricSet } from "./metrics";

type SortKey = "name" | "revenue_ttm" | "revenue_growth_yoy" | "net_income_ttm" | "earnings_growth_yoy" | "profit_margin";
const PAGE = 50;
const NO_SECTOR = "__none__";

const COLUMNS: { key: Exclude<SortKey, "name">; label: string; help: string; fmt: (r: DirectoryRow) => string }[] = [
  { key: "revenue_ttm", label: "Revenue (TTM)", help: "Last four quarters. Banks: total income; insurers: net premium.", fmt: (r) => inr(r.revenue_ttm) },
  { key: "revenue_growth_yoy", label: "Growth", help: "Latest quarter vs. the same quarter a year earlier.", fmt: (r) => pct(r.revenue_growth_yoy, 1, true) },
  { key: "net_income_ttm", label: "Net profit (TTM)", help: "Profit attributable to shareholders, last four quarters.", fmt: (r) => inr(r.net_income_ttm) },
  { key: "earnings_growth_yoy", label: "Profit growth", help: "Latest quarter's net profit vs. a year earlier.", fmt: (r) => pct(r.earnings_growth_yoy, 1, true) },
  { key: "profit_margin", label: "Net margin", help: "Net profit / revenue over the last four quarters.", fmt: (r) => pct(r.profit_margin) },
];

/** Every NSE-listed company, from its own stored filings. */
export function DirectoryView({ onOpenSector, onDeepDive, initialSymbol }: { initialSymbol?: string; onOpenSector: (sectorId: string, symbol: string) => void; onDeepDive: (q: string) => void }) {
  const [dir, setDir] = useState<CompanyDirectory | null>(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [sector, setSector] = useState("");
  const [withResults, setWithResults] = useState(true);
  const [sortKey, setSortKey] = useState<SortKey>("revenue_ttm");
  const [desc, setDesc] = useState(true);
  const [hint, setHint] = useState("");
  const [expanded, setExpanded] = useState(false);
  const [limit, setLimit] = useState(PAGE);
  const [open, setOpen] = useState<{ symbol: string; detail: CompanyDetail | null; error: string } | null>(null);

  const load = () => { setError(""); companyApi.directory().then(data => {setDir(data); setWithResults(data.with_results > 0);}).catch((e) => setError(e instanceof Error ? e.message : String(e))); };
  useEffect(load, []);

  const sectors = useMemo(() => {
    const names = new Map<string, string>();
    dir?.companies.forEach((c) => c.sector_id && c.sector && names.set(c.sector_id, c.sector));
    return [...names.entries()].sort((a, b) => a[1].localeCompare(b[1]));
  }, [dir]);

  const rows = useMemo(() => {
    if (!dir) return [];
    const q = query.trim().toLowerCase();
    const list = dir.companies.filter((c) =>
      (!withResults || c.available)
      && (!sector || (sector === NO_SECTOR ? !c.sector_id : c.sector_id === sector))
      && (!q || c.name.toLowerCase().includes(q) || c.symbol.toLowerCase().includes(q)));
    return list.sort((a, b) => {
      if (sortKey === "name") return desc ? b.name.localeCompare(a.name) : a.name.localeCompare(b.name);
      const av = a[sortKey], bv = b[sortKey];
      if (av == null) return bv == null ? 0 : 1;
      if (bv == null) return -1;
      return desc ? bv - av : av - bv;
    });
  }, [dir, query, sector, withResults, sortKey, desc]);

  const sortBy = (key: SortKey) => { if (key === sortKey) setDesc(!desc); else { setSortKey(key); setDesc(key !== "name"); } setLimit(PAGE); };

  const openCompany = (symbol: string) => {
    setOpen({ symbol, detail: null, error: "" });
    companyApi.detail(symbol)
      .then((detail) => setOpen((cur) => (cur?.symbol === symbol ? { symbol, detail, error: "" } : cur)))
      .catch((e) => setOpen((cur) => (cur?.symbol === symbol ? { symbol, detail: null, error: e instanceof Error ? e.message : String(e) } : cur)));
  };

  useEffect(() => { if (initialSymbol) openCompany(initialSymbol); else setOpen(null); }, [initialSymbol]);
  const dismiss = () => {
    setOpen(null);
    if (initialSymbol) location.hash = "companies";
  };
  const pendingRef = useDialogFocus<HTMLElement>(!!dir && !!open && !open.detail, dismiss);
  const reset = () => {setQuery(""); setSector(""); setWithResults(false); setLimit(PAGE);};
  if (!dir) {
    return error
      ? <div className="error-panel"><AlertTriangle size={18} /><div><strong>The company list could not be loaded</strong><span>{error}</span></div><button type="button" onClick={load} aria-label="Retry"><RefreshCw size={16} /></button></div>
      : <div className="industry" aria-busy="true"><div className="skel skel-title" /><div className="skel skel-line" />{Array.from({length:10}, (_,i)=><div className="skel dir-skeleton" key={i}/>)}</div>;
  }

  const shown = rows.slice(0, limit);
  return (
    <div className="industry">
      <section className="ind-hero">
        <div>
          <div className="hero-kicker"><Building2 size={14} /> ALL COMPANIES · NSE</div>
          <h1>Company directory</h1>
          <p>Compare financial results across {dir.total.toLocaleString("en-IN")} NSE listings. {dir.with_results.toLocaleString("en-IN")} have readable filings.</p>
        </div>
      </section>

      <div className="dir-tools">
        <input type="search" className="peer-search" placeholder="Search by name or NSE symbol" aria-label="Search companies"
          value={query} onChange={(e) => { setQuery(e.target.value); setLimit(PAGE); }} />
        <select className="focus-select" aria-label="Sector" value={sector} onChange={(e) => { setSector(e.target.value); setLimit(PAGE); }}>
          <option value="">All sectors</option>
          {sectors.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
          <option value={NO_SECTOR}>No NSE sector</option>
        </select>
        <label className="dir-check"><input type="checkbox" checked={withResults} onChange={(e) => { setWithResults(e.target.checked); setLimit(PAGE); }} /> Only companies with results</label>
        {(query || sector || withResults) && <button className="link-button" onClick={reset}>Reset filters</button>}
        <span aria-live="polite" className="source-count">{rows.length.toLocaleString("en-IN")} companies</span>
      </div>

      <button className="dir-expand workspace-action" aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}>{expanded?"Show key metrics":"Show all metrics"}</button>
      <div role="status" className="directory-hint">{hint}</div>
      <div onFocus={e=>setHint((e.target as HTMLElement).closest<HTMLElement>("[title]")?.title ?? "")}
        onBlur={()=>setHint("")} className={"result-panel directory-panel "+(expanded?"expanded":"")}>
        <div className="table-wrap peer-wrap">
          <table className="peer-table dir-table">
            <thead>
              <tr>
                <th className="sticky-col" aria-sort={sortKey === "name" ? (desc ? "descending" : "ascending") : "none"}>
                  <button type="button" onClick={() => sortBy("name")}>Company{sortKey === "name" ? (desc ? <ArrowDown size={11} /> : <ArrowUp size={11} />) : " ↕"}</button>
                </th>
                {COLUMNS.map((col) => (
                  <th key={col.key} className="num" aria-sort={sortKey === col.key ? (desc ? "descending" : "ascending") : "none"}>
                    <button type="button" onClick={() => sortBy(col.key)} title={col.help}><span>{col.label}</span>{sortKey === col.key ? (desc ? <ArrowDown size={11} /> : <ArrowUp size={11} />) : " ↕"}</button>
                  </th>
                ))}
                <th className="num">Latest quarter</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((r) => (
                <tr key={r.symbol} tabIndex={0} onClick={() => openCompany(r.symbol)} onKeyDown={(e) => e.key === "Enter" && openCompany(r.symbol)}
                  className={open?.symbol === r.symbol ? "selected" : ""}>
                  <td className="sticky-col">
                    <div className="co-cell">
                      <span className="co-mono">{r.name.slice(0, 2).toUpperCase()}</span>
                      <div><strong>{r.name}</strong><small>{r.symbol}<span className="co-classification">{r.sector ? ` · ${r.sector}` : ""}{r.tier ? ` · ${r.tier}` : ""}</span></small></div>
                      {r.available && (r.verification_status === "verified"
                        ? <span tabIndex={0} className="vbadge ok" title="Every cross-check passed"><BadgeCheck size={13} /></span>
                        : r.verification_status === "mismatch"
                          ? <span tabIndex={0} className="vbadge bad" title="At least one figure disagrees with reported statements"><AlertTriangle size={13} /></span>
                          : <span tabIndex={0} className="vbadge na" title="Not enough reported data to cross-check"><CircleHelp size={13} /></span>)}
                    </div>
                  </td>
                  {COLUMNS.map((col) => <td key={col.key} className={`num ${col.key.includes("growth") && r[col.key]!=null ? (r[col.key]!<0?"loss":"gain"):""}`}>
                    {r.available && r[col.key]!=null ? col.fmt(r) : <span tabIndex={0} title="This metric is unavailable in the readable filings">N/A</span>}</td>)}
                  <td className="num">{r.latest_quarter ? new Date(r.latest_quarter+"T00:00:00").toLocaleDateString("en-IN",{day:"numeric",month:"short",year:"numeric"}) : "No filing"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!rows.length && <p className="directory-empty">No companies match these filters. <button className="link-button" onClick={reset}>Reset filters</button></p>}
        {rows.length > shown.length && (
          <div className="peer-more">
            <button type="button" className="button button-secondary" onClick={() => setLimit(limit + PAGE)}>Show {Math.min(PAGE, rows.length - shown.length)} more</button>
            <span className="source-count">Showing {shown.length.toLocaleString("en-IN")} of {rows.length.toLocaleString("en-IN")}</span>
          </div>
        )}
      </div>

      <p className="ind-footnote">
        Figures come from each company's quarterly results as filed with NSE (consolidated where the company files them).
        Companies without readable results file in a format VeriFi doesn't read yet, or haven't filed integrated results. Not investment advice.
      </p>

      {open && !open.detail && (
        <>
          <div className="drawer-overlay" onClick={dismiss} />
          <aside ref={pendingRef} className="drawer" role="dialog" aria-modal="true" aria-label="Company detail">
            <div className="drawer-body"><button className="workspace-action" onClick={dismiss}>Close</button>
              {open.error
                ? <div className="error-panel"><AlertTriangle size={18} /><div><strong>{open.symbol} could not be loaded</strong><span>{open.error}</span></div></div>
                : <p className="source-count"><LoaderCircle size={14} className="spin" /> Loading {open.symbol} - fetching its filings from NSE if VeriFi has none yet…</p>}
            </div>
          </aside>
        </>
      )}
      {open?.detail && (
        <MetricsContext.Provider value={metricSet(open.detail.company.profile ?? "general")}>
          <CompanyPanel company={open.detail.company} companies={[open.detail.company]} onClose={dismiss} onDeepDive={onDeepDive}
            sectorName={open.detail.sector?.name ?? null}
            onOpenSector={open.detail.sector ? () => onOpenSector(open.detail!.sector!.id, open.detail!.company.symbol) : undefined} />
        </MetricsContext.Provider>
      )}
    </div>
  );
}
