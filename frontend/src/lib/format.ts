/** Number and time formatting. Meaning never depends on colour alone: signed values carry ▲/▼. */

const NY = "America/New_York";

export const DASH = "—";

function finite(n: number | null | undefined): n is number {
  return typeof n === "number" && Number.isFinite(n);
}

export function usd(n: number | null | undefined, digits = 2): string {
  if (!finite(n)) return DASH;
  const sign = n < 0 ? "-" : "";
  return `${sign}$${Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

/** Signed dollars with a direction glyph: "▲ $12.34", "▼ $5.00", "$0.00". */
export function signedUsd(n: number | null | undefined, digits = 2): string {
  if (!finite(n)) return DASH;
  const rounded = Number(n.toFixed(digits));
  if (rounded === 0) return usd(0, digits);
  return `${rounded > 0 ? "▲" : "▼"} ${usd(Math.abs(rounded), digits)}`;
}

export function direction(n: number | null | undefined): "up" | "down" | "flat" {
  if (!finite(n) || n === 0) return "flat";
  return n > 0 ? "up" : "down";
}

/** A 0..1 contract price in cents: 0.41 → "41¢", 0.021 → "2.1¢". */
export function cents(n: number | null | undefined, maxDigits = 1): string {
  if (!finite(n)) return DASH;
  const c = n * 100;
  const digits = Number.isInteger(Number(c.toFixed(6))) ? 0 : maxDigits;
  return `${c.toFixed(digits)}¢`;
}

/** Signed edge in cents with a glyph: 0.043 → "▲ 4.3¢". */
export function signedCents(n: number | null | undefined, digits = 1): string {
  if (!finite(n)) return DASH;
  const c = Number((n * 100).toFixed(digits));
  if (c === 0) return `0.${"0".repeat(digits)}¢`;
  return `${c > 0 ? "▲" : "▼"} ${Math.abs(c).toFixed(digits)}¢`;
}

export function pct(n: number | null | undefined, digits = 1): string {
  if (!finite(n)) return DASH;
  return `${(n * 100).toFixed(digits)}%`;
}

export function num(n: number | null | undefined, digits = 2): string {
  if (!finite(n)) return DASH;
  return n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/** Compact magnitude: 1234 → "1.2k", 2500000 → "2.5M". */
export function compact(n: number | null | undefined): string {
  if (!finite(n)) return DASH;
  const a = Math.abs(n);
  if (a >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
  if (a >= 1e3) return `${(n / 1e3).toFixed(1)}k`;
  return a >= 100 || Number.isInteger(n) ? n.toFixed(0) : n.toFixed(1);
}

/** Small numbers (Greeks) without losing them to rounding: 0.00127 → "1.27e-3". */
export function sci(n: number | null | undefined, digits = 3): string {
  if (!finite(n)) return DASH;
  if (n === 0) return "0";
  const a = Math.abs(n);
  if (a >= 0.01 && a < 1e5) return n.toFixed(Math.max(0, digits - Math.floor(Math.log10(a)) - 1)).replace(/\.?0+$/, "") || "0";
  return n.toExponential(digits - 1);
}

/** Countdown: 3725 → "1:02:05", 65 → "1:05", ≤0 → "0:00". */
export function countdown(seconds: number | null | undefined): string {
  if (!finite(seconds)) return DASH;
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  const pad = (v: number) => String(v).padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(sec)}` : `${m}:${pad(sec)}`;
}

/** "5s ago", "12m ago", "3h ago", "2d ago". `now` and `ts` in Unix seconds. */
export function timeAgo(ts: number | null | undefined, now: number = Date.now() / 1000): string {
  if (!finite(ts)) return DASH;
  const d = Math.max(0, now - ts);
  if (d < 60) return `${Math.floor(d)}s ago`;
  if (d < 3600) return `${Math.floor(d / 60)}m ago`;
  if (d < 86400) return `${Math.floor(d / 3600)}h ago`;
  return `${Math.floor(d / 86400)}d ago`;
}

/** Wall-clock time in New York, e.g. "8:00:05 AM". */
export function nyTime(ts: number | null | undefined, withSeconds = true): string {
  if (!finite(ts)) return DASH;
  return new Date(ts * 1000).toLocaleTimeString("en-US", {
    timeZone: NY,
    hour: "numeric",
    minute: "2-digit",
    ...(withSeconds ? { second: "2-digit" } : {}),
  });
}

/** Date and time in New York, e.g. "Nov 28, 8:00 AM ET". */
export function nyDateTime(ts: number | null | undefined): string {
  if (!finite(ts)) return DASH;
  const d = new Date(ts * 1000);
  const date = d.toLocaleDateString("en-US", { timeZone: NY, month: "short", day: "numeric" });
  return `${date}, ${nyTime(ts, false)} ET`;
}

/** Health colour from the age of the last update. */
export function freshness(ageSeconds: number | null | undefined, warn = 10, bad = 30): "ok" | "warn" | "bad" {
  if (!finite(ageSeconds)) return "bad";
  if (ageSeconds <= warn) return "ok";
  return ageSeconds <= bad ? "warn" : "bad";
}
