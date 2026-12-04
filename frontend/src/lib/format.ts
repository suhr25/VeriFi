const DASH = "—";

export function inr(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return DASH;
  const sign = value < 0 ? "−" : "";
  const abs = Math.abs(value);
  if (abs >= 1e12) return `${sign}₹${(abs / 1e12).toFixed(2)} L Cr`;
  if (abs >= 1e7) return `${sign}₹${(abs / 1e7).toLocaleString("en-IN", { maximumFractionDigits: 0 })} Cr`;
  if (abs >= 1e5) return `${sign}₹${(abs / 1e5).toFixed(1)} L`;
  return `${sign}₹${abs.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}

export function pct(value: number | null | undefined, digits = 1, signed = false): string {
  if (value == null || !Number.isFinite(value)) return DASH;
  const s = (value * 100).toFixed(digits);
  return `${signed && value > 0 ? "+" : value < 0 ? "−" : ""}${s.replace("-", "")}%`;
}

export function times(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return DASH;
  return `${value.toFixed(1)}×`;
}

export function plain(value: number | null | undefined, digits = 2): string {
  if (value == null || !Number.isFinite(value)) return DASH;
  return value.toFixed(digits);
}

export function count(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return DASH;
  return value.toLocaleString("en-IN");
}

export function ago(iso: string, now = Date.now()): string {
  const seconds = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  if (seconds < 60) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  return new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}


// Reporting periods. Indian companies report on a fiscal year running April to
// March, so the quarter ending 30 Sep 2026 is Q2 of FY27 (FY 2026-27).
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function ym(periodEnd: string): [number, number] {
  const [y, m] = periodEnd.slice(0, 10).split("-").map(Number);
  return [y, m];
}

/** "2026-09-30" -> "Q2 FY27". */
export function fiscalQuarter(periodEnd: string): string {
  const [y, m] = ym(periodEnd);
  const q = m >= 4 ? Math.ceil((m - 3) / 3) : 4;
  return `Q${q} FY${String(m >= 4 ? y + 1 : y).slice(-2)}`;
}

/** First month of the three-month quarter ending at periodEnd, as [year, month]. */
function quarterStart(periodEnd: string): [number, number] {
  const [y, m] = ym(periodEnd);
  return m > 2 ? [y, m - 2] : [y - 1, m + 10];
}

function monthRange(from: [number, number], to: [number, number]): string {
  const [fy, fm] = from, [ty, tm] = to;
  return fy === ty ? `${MONTHS[fm - 1]}–${MONTHS[tm - 1]} ${ty}` : `${MONTHS[fm - 1]} ${fy}–${MONTHS[tm - 1]} ${ty}`;
}

/** "2026-09-30" -> "Jul–Sep 2026". */
export function quarterMonths(periodEnd: string): string {
  return monthRange(quarterStart(periodEnd), ym(periodEnd));
}

/** Twelve months covered by four quarter ends (newest first): "Oct 2025–Sep 2026". */
export function ttmMonths(quarterEnds: string[]): string | null {
  if (quarterEnds.length < 4) return null;
  return monthRange(quarterStart(quarterEnds[quarterEnds.length - 1]), ym(quarterEnds[0]));
}
