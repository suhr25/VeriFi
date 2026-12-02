import { createContext, useContext } from "react";
import type { CompanyMetrics, IndustryProfile } from "../services/api";
import { inr, pct } from "../lib/format";

export type MetricKey =
  | "revenue_ttm" | "revenue_share" | "net_income_ttm" | "revenue_growth_yoy" | "earnings_growth_yoy"
  | "operating_margin" | "profit_margin" | "eps_ttm"
  | "net_interest_income_ttm" | "cost_to_income" | "gross_npa_pct" | "net_npa_pct"
  | "solvency_ratio" | "expense_ratio";

export interface MetricDef {
  key: MetricKey;
  label: string;
  short: string;
  format: (v: number | null | undefined) => string;
  better: boolean | null;
  help: string;
}

/** The metrics one sector is compared on, labelled in that sector's own terms. */
export interface MetricSet {
  profile: IndustryProfile;
  defs: Record<MetricKey, MetricDef>;
  table: MetricKey[];
  positioning: MetricKey[];
  detail: MetricKey[];
  /** What the sector calls its top line: "Revenue", "Total income", "Net premium". */
  revenue: string;
}

const rupees = (v: number | null | undefined) => (v == null ? "—" : "₹" + v.toFixed(2));
const times = (v: number | null | undefined) => (v == null ? "—" : v.toFixed(2) + "x");

const REVENUE: Record<IndustryProfile, { label: string; help: string }> = {
  general: { label: "Revenue", help: "Revenue from operations" },
  lender: { label: "Revenue", help: "Revenue from operations (mostly interest income)" },
  bank: { label: "Total income", help: "Total income - interest earned plus other income" },
  insurer: { label: "Net premium", help: "Net premium income (premiums written less reinsurance ceded)" },
};

const OPERATING: Record<IndustryProfile, { label: string; short: string; help: string }> = {
  general: { label: "Operating margin", short: "Op. margin", help: "(Profit before exceptional items and tax + finance costs - other income) / revenue, over the last four quarters." },
  lender: { label: "Pre-tax margin", short: "Pre-tax margin", help: "Profit before exceptional items and tax / revenue, over the last four quarters. Interest paid is a lender's cost of business, so it is not added back." },
  bank: { label: "Pre-provision operating margin", short: "PPOP margin", help: "Operating profit before provisions and contingencies / total income, over the last four quarters." },
  insurer: { label: "Operating margin", short: "Op. margin", help: "Not reported in insurers' results format." },
};

function definitions(profile: IndustryProfile): Record<MetricKey, MetricDef> {
  const rev = REVENUE[profile];
  const op = OPERATING[profile];
  const revLower = rev.label.toLowerCase();
  return {
    revenue_ttm: { key: "revenue_ttm", label: `${rev.label} (TTM)`, short: rev.label, format: inr, better: null, help: `${rev.help}, summed over the last four quarterly results (consolidated), as reported by the company.` },
    revenue_share: { key: "revenue_share", label: `Share of industry ${revLower}`, short: "Share", format: (v) => pct(v, 1), better: null, help: `The company's ${revLower} as a share of the group's combined ${revLower}.` },
    net_income_ttm: { key: "net_income_ttm", label: "Net profit (TTM)", short: "Net profit", format: inr, better: null, help: "Profit attributable to shareholders, summed over the last four reported quarters." },
    revenue_growth_yoy: { key: "revenue_growth_yoy", label: `${rev.label} growth (YoY)`, short: "Growth", format: (v) => pct(v, 1, true), better: true, help: `Latest reported quarter's ${revLower} vs. the same quarter a year earlier.` },
    earnings_growth_yoy: { key: "earnings_growth_yoy", label: "Profit growth (YoY)", short: "Profit growth", format: (v) => pct(v, 1, true), better: true, help: "Latest quarter's net profit vs. the same quarter a year earlier." },
    operating_margin: { key: "operating_margin", label: op.label, short: op.short, format: (v) => pct(v), better: true, help: op.help },
    profit_margin: { key: "profit_margin", label: "Net margin", short: "Net margin", format: (v) => pct(v), better: true, help: `Net profit / ${revLower}, over the last four quarters.` },
    eps_ttm: { key: "eps_ttm", label: "EPS (TTM, diluted)", short: "EPS", format: rupees, better: null, help: "Diluted earnings per share, summed over the last four reported quarters." },
    net_interest_income_ttm: { key: "net_interest_income_ttm", label: "Net interest income (TTM)", short: "NII", format: inr, better: null, help: "Interest earned - interest expended, summed over the last four quarters." },
    cost_to_income: { key: "cost_to_income", label: "Cost-to-income", short: "Cost/income", format: (v) => pct(v), better: false, help: "Operating expenses / (net interest income + other income), over the last four quarters. Lower is leaner." },
    gross_npa_pct: { key: "gross_npa_pct", label: "Gross NPA", short: "Gross NPA", format: (v) => pct(v, 2), better: false, help: "Gross non-performing assets as a % of gross advances, latest quarter that reports it. Many banks state it only in standalone results." },
    net_npa_pct: { key: "net_npa_pct", label: "Net NPA", short: "Net NPA", format: (v) => pct(v, 2), better: false, help: "Non-performing assets net of provisions, as a % of net advances." },
    solvency_ratio: { key: "solvency_ratio", label: "Solvency ratio", short: "Solvency", format: times, better: true, help: "Available solvency margin / required margin, as reported. IRDAI's minimum is 1.5x." },
    expense_ratio: { key: "expense_ratio", label: "Expense of management ratio", short: "Expense ratio", format: (v) => pct(v), better: false, help: "Expenses of management / gross premium, latest quarter, as reported." },
  };
}

const LAYOUT: Record<IndustryProfile, Pick<MetricSet, "table" | "positioning" | "detail">> = {
  general: {
    table: ["revenue_ttm", "revenue_share", "revenue_growth_yoy", "net_income_ttm", "earnings_growth_yoy", "operating_margin", "profit_margin", "eps_ttm"],
    positioning: ["revenue_growth_yoy", "earnings_growth_yoy", "operating_margin", "profit_margin"],
    detail: ["revenue_ttm", "net_income_ttm", "revenue_growth_yoy", "earnings_growth_yoy", "operating_margin", "profit_margin", "eps_ttm", "revenue_share"],
  },
  lender: {
    table: ["revenue_ttm", "revenue_share", "revenue_growth_yoy", "net_income_ttm", "earnings_growth_yoy", "operating_margin", "profit_margin", "eps_ttm"],
    positioning: ["revenue_growth_yoy", "earnings_growth_yoy", "operating_margin", "profit_margin"],
    detail: ["revenue_ttm", "net_income_ttm", "revenue_growth_yoy", "earnings_growth_yoy", "operating_margin", "profit_margin", "eps_ttm", "revenue_share"],
  },
  bank: {
    table: ["revenue_ttm", "revenue_share", "revenue_growth_yoy", "net_interest_income_ttm", "net_income_ttm", "earnings_growth_yoy", "operating_margin", "cost_to_income", "profit_margin", "gross_npa_pct", "eps_ttm"],
    positioning: ["revenue_growth_yoy", "earnings_growth_yoy", "cost_to_income", "operating_margin", "profit_margin", "gross_npa_pct"],
    detail: ["revenue_ttm", "net_interest_income_ttm", "net_income_ttm", "revenue_growth_yoy", "earnings_growth_yoy", "operating_margin", "cost_to_income", "profit_margin", "gross_npa_pct", "net_npa_pct", "eps_ttm", "revenue_share"],
  },
  insurer: {
    table: ["revenue_ttm", "revenue_share", "revenue_growth_yoy", "net_income_ttm", "earnings_growth_yoy", "profit_margin", "solvency_ratio", "expense_ratio", "eps_ttm"],
    positioning: ["revenue_growth_yoy", "earnings_growth_yoy", "profit_margin", "solvency_ratio", "expense_ratio"],
    detail: ["revenue_ttm", "net_income_ttm", "revenue_growth_yoy", "earnings_growth_yoy", "profit_margin", "solvency_ratio", "expense_ratio", "eps_ttm", "revenue_share"],
  },
};

export function metricSet(profile: IndustryProfile = "general"): MetricSet {
  const p = LAYOUT[profile] ? profile : "general";
  return { profile: p, defs: definitions(p), ...LAYOUT[p], revenue: REVENUE[p].label };
}

export const MetricsContext = createContext<MetricSet>(metricSet("general"));
export const useMetrics = () => useContext(MetricsContext);

/** Default (general-sector) definitions, for code outside an industry view. */
export const METRICS = metricSet("general").defs;

export const value = (c: CompanyMetrics, key: MetricKey): number | null => {
  const v = c[key];
  return typeof v === "number" && Number.isFinite(v) ? v : null;
};

/** Keeps only metrics at least one company reports, so a sector never shows an all-blank column. */
export const reported = (keys: MetricKey[], companies: CompanyMetrics[]) =>
  keys.filter((k) => companies.some((c) => value(c, k) !== null));

export function median(values: number[]): number | null {
  if (!values.length) return null;
  const s = [...values].sort((a, b) => a - b);
  const mid = Math.floor(s.length / 2);
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
}

export function rank(companies: CompanyMetrics[], c: CompanyMetrics, key: MetricKey, defs: Record<MetricKey, MetricDef> = METRICS): { rank: number; of: number } | null {
  const def = defs[key];
  const own = value(c, key);
  if (def.better === null || own === null) return null;
  const vals = companies.map((x) => value(x, key)).filter((v): v is number => v !== null);
  const better = vals.filter((v) => (def.better ? v > own : v < own)).length;
  return { rank: better + 1, of: vals.length };
}
