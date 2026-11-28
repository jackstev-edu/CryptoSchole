import { useInfiniteQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, Search } from "lucide-react";
import { Fragment, useEffect, useState } from "react";
import { Badge, Button, Card, CardHeader, Empty, ErrorNote, Input, PageTitle, Select, Spinner, StatusBadge, TableWrap, Td, Th } from "@/components/ui";
import { type DecisionRow, type Dict, api, qs } from "@/lib/api";
import { nyDateTime, num } from "@/lib/format";

/** Human names and one-line meanings for the inputs stored with each decision. */
const FIELD: Record<string, [string, string]> = {
  S: ["Spot S", "Coin price used (median of exchanges)"],
  K_lo: ["Strike (lower)", "YES pays if the settlement value is at or above this"],
  K_hi: ["Strike (upper)", "…and below this (range contracts)"],
  K: ["Strike K", "Strike of the virtual option"],
  tau_s: ["Time to expiry τ", "seconds"],
  sigma: ["Vol σ used", "Annualized volatility fed to the model"],
  sigma_source: ["Vol source", "blend / implied / realized / manual"],
  sigma_implied: ["Implied vol (DVOL)", "Deribit's 30-day implied-vol index"],
  sigma_realized: ["Realized vol", "Weighted mix of EWMA, Parkinson, Garman–Klass"],
  sigma_implied_weight: ["Weight on implied", "Fades to 0 as expiry approaches"],
  averaging_window_s: ["Averaging window", "Settlement averages this many seconds"],
  obs_mean: ["Observed average so far", "Inside the final window only"],
  model: ["Model", "lognormal or Student-t"],
  p_model: ["Model P(YES)", "The chosen model's probability"],
  p_side: ["Model P(this side pays)", "Probability for the side bought"],
  p_lognormal: ["Lognormal P(YES)", ""],
  p_student_t: ["Student-t P(YES)", ""],
  p_market_mid: ["Market mid", "Mid of best YES bid and ask"],
  yes_bid: ["Best YES bid", ""],
  yes_ask: ["Best YES ask", "= 1 − best NO bid"],
  no_bid: ["Best NO bid", ""],
  no_ask: ["Best NO ask", "= 1 − best YES bid"],
  ask: ["Ask paid", ""],
  limit: ["Limit price", "Deepest price the order may walk to"],
  qty: ["Quantity", "contracts"],
  fee_per_contract: ["Fee per contract", "dollars"],
  slippage_buffer: ["Slippage buffer", "dollars per contract"],
  edge: ["Edge after costs", "p − price − fee − slippage"],
  min_edge: ["Minimum edge", "Strategy threshold"],
  kelly_fraction: ["Kelly fraction", "Share of the Kelly-optimal stake"],
  bankroll: ["Bankroll", "Paper cash available for sizing"],
  fill_qty: ["Filled quantity", ""],
  fill_price: ["Average fill price", ""],
  fill_fee: ["Fee charged", "dollars, rounded up to the cent per order"],
  delta: ["Delta", "per contract, dollars per $1 move"],
  spot_age_s: ["Spot age", "seconds"],
  quote_age_s: ["Book age", "seconds"],
  kalshi_delta: ["Kalshi book delta", "coins"],
  target: ["Target", ""],
  held: ["Held", ""],
  current: ["Holding now", ""],
  band: ["Rebalance band", ""],
  hedge_error: ["Hedging error", "replica − option"],
  option_value: ["Option value", ""],
  replica_value: ["Replica value", ""],
};
const ORDER = Object.keys(FIELD);

function show(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number") return Math.abs(value) >= 1000 ? num(value, 2) : Number.isInteger(value) ? String(value) : value.toPrecision(5).replace(/\.?0+$/, "");
  if (Array.isArray(value)) return value.flat(3).map((v) => show(v)).join(" · ");
  if (typeof value === "object") {
    return Object.entries(value as Dict)
      .map(([k, v]) => `${k.replace(/_/g, " ")} ${show(v)}`)
      .join(", ");
  }
  return String(value);
}

function Snapshot({ d }: { d: DecisionRow }) {
  const snap = (d.snapshot ?? {}) as Dict;
  const keys = Object.keys(snap).sort((a, b) => (ORDER.indexOf(a) === -1 ? 999 : ORDER.indexOf(a)) - (ORDER.indexOf(b) === -1 ? 999 : ORDER.indexOf(b)));
  const checks = d.risk?.checks ?? {};
  return (
    <div className="grid gap-4 bg-surface-2 p-3 lg:grid-cols-3">
      <div className="lg:col-span-2">
        <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-ink-3">Inputs at the moment of the decision</h3>
        {keys.length === 0 ? (
          <div className="text-sm text-ink-3">No input snapshot for this entry.</div>
        ) : (
          <dl className="grid grid-cols-1 gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
            {keys.map((k) => (
              <div key={k} className="flex items-baseline justify-between gap-3 border-b border-line/50 py-0.5" title={FIELD[k]?.[1] ?? ""}>
                <dt className="truncate text-ink-2">{FIELD[k]?.[0] ?? k.replace(/_/g, " ")}</dt>
                <dd className="num max-w-[60%] truncate text-right font-medium text-ink">{show(snap[k])}</dd>
              </div>
            ))}
          </dl>
        )}
      </div>
      <div>
        <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-ink-3">Risk manager</h3>
        {d.risk ? (
          <div className="space-y-1.5 text-sm">
            <Badge tone={d.risk.approved ? "good" : "warn"}>{d.risk.approved ? "✓ approved" : "⊘ blocked"}</Badge>
            {d.risk.reasons.map((r) => (
              <div key={r} className="text-warning">{r}</div>
            ))}
            <dl className="mt-1 space-y-0.5">
              {Object.entries(checks).map(([k, v]) => (
                <div key={k} className="flex justify-between gap-3">
                  <dt className="text-ink-2">{k.replace(/_/g, " ")}</dt>
                  <dd className="num text-ink">{show(v)}</dd>
                </div>
              ))}
            </dl>
          </div>
        ) : (
          <div className="text-sm text-ink-3">Not an order (no risk check applied).</div>
        )}
        <div className="num mt-3 text-xs text-ink-3">
          Decision #{d.id} · {d.mode || "system"} · {d.strategy_id || "engine"}
        </div>
      </div>
    </div>
  );
}

export default function DecisionLog() {
  const [text, setText] = useState("");
  const [q, setQ] = useState("");
  const [venue, setVenue] = useState("");
  const [status, setStatus] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  useEffect(() => {
    const id = setTimeout(() => setQ(text), 300);
    return () => clearTimeout(id);
  }, [text]);

  const query = useInfiniteQuery({
    queryKey: ["decisions", q, venue, status],
    queryFn: ({ pageParam }) => api.get<{ decisions: DecisionRow[]; next_before_id: number | null }>(`/decisions${qs({ q, venue, status, limit: 60, before_id: pageParam })}`),
    initialPageParam: null as number | null,
    getNextPageParam: (last) => last.next_before_id,
    refetchInterval: 8000,
  });
  const rows = query.data?.pages.flatMap((p) => p.decisions) ?? [];
  const filtered = !!(q || venue || status);
  return (
    <div className="space-y-4">
      <PageTitle title="Decision Log" sub="A diary of everything the engine did and why: each trade it tried, each one the safety rules refused, and each result. Click a row to see the exact numbers it used."
        explain={
          <>
            <p><b>filled</b>: the practice trade happened. <b>rejected</b>: a safety rule said no (the reason is given). <b>settled</b>: the contract finished and paid out or expired.</p>
            <p>Opening a row shows the inputs at that moment: the price, the volatility, the model's chance, the fee and the edge. With those you can redo the calculation by hand.</p>
          </>
        }>
        <div className="relative">
          <Search size={13} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-3" aria-hidden />
          <Input aria-label="Search decisions" placeholder="Search reason, market, strategy…" value={text} onChange={(e) => setText(e.target.value)} className="w-64 pl-8" />
        </div>
        <Select aria-label="Venue" value={venue} onChange={(e) => setVenue(e.target.value)}>
          <option value="">All venues</option>
          <option value="kalshi">Kalshi</option>
          <option value="kraken_spot">Kraken spot</option>
          <option value="kraken_futures">Kraken futures</option>
          <option value="system">System</option>
        </Select>
        <Select aria-label="Status" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">Any outcome</option>
          {["filled", "partial", "placed", "unfilled", "rejected", "settled", "error", "info"].map((s) => (
            <option key={s}>{s}</option>
          ))}
        </Select>
      </PageTitle>
      <ErrorNote error={query.error} />
      <Card>
        <CardHeader title={`${rows.length}${query.hasNextPage ? "+" : ""} entries${filtered ? " matching" : ""}`} hint="Newest first. Identical risk refusals are logged at most once a minute so the log stays readable." />
        {query.isLoading ? <Spinner /> : null}
        {!query.isLoading && rows.length === 0 ? (
          <Empty title={filtered ? "Nothing matches" : "The log is empty"}>{filtered ? "Try a shorter search or clear the filters." : "Entries appear as soon as the engine makes its first decision. Make sure the engine and at least one strategy are running."}</Empty>
        ) : (
          <TableWrap>
            <thead>
              <tr>
                <Th className="w-8" />
                <Th>Time (ET)</Th>
                <Th>Outcome</Th>
                <Th>Why</Th>
                <Th>Market</Th>
                <Th>Strategy</Th>
              </tr>
            </thead>
            <tbody>
              {rows.map((d) => (
                <Fragment key={d.id}>
                  <tr className="cursor-pointer hover:bg-surface-2" onClick={() => setOpen(open === d.id ? null : d.id)} data-testid="decision-row">
                    <Td>
                      <button type="button" aria-expanded={open === d.id} aria-label={open === d.id ? "Hide inputs" : "Show inputs"} className="cursor-pointer text-ink-3">
                        {open === d.id ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                      </button>
                    </Td>
                    <Td className="text-ink-2">{nyDateTime(d.ts).replace(" ET", "")}</Td>
                    <Td>
                      <StatusBadge status={d.status} />
                    </Td>
                    <Td className="min-w-72 max-w-2xl whitespace-normal text-[0.95rem] leading-snug">{d.why}</Td>
                    <Td className="max-w-52 truncate text-ink-2">{d.symbol || "—"}</Td>
                    <Td className="text-ink-2">{d.strategy_id || "—"}</Td>
                  </tr>
                  {open === d.id ? (
                    <tr>
                      <td colSpan={6} className="border-b border-line p-0">
                        <Snapshot d={d} />
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              ))}
            </tbody>
          </TableWrap>
        )}
        {query.hasNextPage ? (
          <div className="flex justify-center p-3">
            <Button disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
              {query.isFetchingNextPage ? "Loading…" : "Load older entries"}
            </Button>
          </div>
        ) : null}
      </Card>
    </div>
  );
}
