import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { Link, useSearchParams } from "react-router";
import { CartesianGrid, ComposedChart, ErrorBar, Line, ReferenceArea, ReferenceLine, ResponsiveContainer, Scatter, Tooltip, XAxis, YAxis } from "recharts";
import { ChartTip, axisProps, useChartTheme } from "@/components/charts";
import { Badge, Card, CardBody, CardHeader, Countdown, Delta, DeltaCents, Empty, ErrorNote, Legend, Metric, PageTitle, Segmented, Select, Spinner, StatusBadge, TableWrap, Td, Th, TimeAgo, Tip } from "@/components/ui";
import { type EventRow, type FillRow, type Ladder, type LadderRow, api, qs } from "@/lib/api";
import { cents, compact, num, nyDateTime, nyTime, pct, usd } from "@/lib/format";
import { cn } from "@/lib/utils";

type ModelKey = "lognormal" | "student_t" | "market";
const MODEL_OPTIONS: { value: ModelKey; label: string }[] = [
  { value: "lognormal", label: "Lognormal" },
  { value: "student_t", label: "Student-t" },
  { value: "market", label: "Market mid" },
];

function SignalChip({ row }: { row: LadderRow }) {
  const reason = row.signal_reason || "No model value yet.";
  if (row.signal === "buy_yes" || row.signal === "buy_no") {
    const yes = row.signal === "buy_yes";
    return (
      <Tip text={reason}>
        <span className={cn("inline-flex cursor-help items-center gap-1 rounded px-1.5 py-0.5 text-xs font-bold", yes ? "bg-good/20 text-ink" : "bg-s2/25 text-ink")}>
          <span aria-hidden>{yes ? "▲" : "▼"}</span>BUY {yes ? "YES" : "NO"}
        </span>
      </Tip>
    );
  }
  return (
    <Tip text={reason}>
      <span className="inline-flex cursor-help items-center rounded px-1.5 py-0.5 text-xs text-ink-3">— pass</span>
    </Tip>
  );
}

/** Hero chart: model probability across strikes vs what the market is quoting, with spot and ±1σ. */
function ProbabilityCurve({ ladder, model }: { ladder: Ladder; model: ModelKey }) {
  const theme = useChartTheme();
  const above = ladder.rows.filter((r) => r.kind === "above" && r.strike !== null);
  const market = above
    .filter((r) => r.mid !== null || r.yes_bid !== null || r.yes_ask !== null)
    .map((r) => {
      const bid = r.yes_bid ?? 0;
      const ask = r.yes_ask ?? 1;
      const mid = r.mid ?? (bid + ask) / 2;
      return { strike: r.strike as number, market: mid, range: [mid - bid, ask - mid] as [number, number], bid: r.yes_bid, ask: r.yes_ask, model: r.p_model ?? null, label: r.label };
    });
  if (ladder.curve.length < 2 || !ladder.spot) {
    return (
      <Empty title={ladder.event.kind === "above" ? "Waiting for prices" : "The probability curve is drawn for above / below events"}>
        {ladder.event.kind === "above" ? "The curve appears once spot and at least two strikes are available." : "Range and 15-minute contracts are listed in the ladder below. Pick the hourly above / below event to see the curve."}
      </Empty>
    );
  }
  const spot = ladder.spot;
  const move = ladder.sigma_move ?? 0;
  const lo = ladder.curve[0].strike;
  const hi = ladder.curve[ladder.curve.length - 1].strike;
  const key = model === "student_t" ? "p_student_t" : "p_lognormal";
  return (
    <div>
      <div className="mb-2">
        <Legend
          items={[
            { label: model === "student_t" ? "Model: Student-t" : "Model: lognormal N(d₂)", color: theme.s1 },
            ...(model !== "student_t" ? [] : [{ label: "Lognormal (for comparison)", color: theme.s3, shape: "dash" as const }]),
            { label: "Market mid, with bid–ask bar", color: theme.s2, shape: "dot" as const },
            { label: "Spot", color: theme.neutral, shape: "dash" as const },
            { label: "±1σ move by expiry", color: theme.neutral, shape: "band" as const },
          ]}
        />
      </div>
      <div className="h-72">
        <ResponsiveContainer>
          <ComposedChart margin={{ top: 20, right: 16, bottom: 4, left: 0 }}>
            <CartesianGrid stroke={theme.grid} vertical={false} />
            <XAxis dataKey="strike" type="number" domain={[lo, hi]} allowDuplicatedCategory={false} tickFormatter={(v: number) => `$${num(v, 0)}`} {...axisProps(theme)} minTickGap={40} />
            <YAxis domain={[0, 1]} ticks={[0, 0.25, 0.5, 0.75, 1]} tickFormatter={(v: number) => pct(v, 0)} width={60} {...axisProps(theme)} />
            {move > 0 ? <ReferenceArea x1={Math.max(lo, spot - move)} x2={Math.min(hi, spot + move)} fill={theme.neutral} fillOpacity={0.08} stroke="none" ifOverflow="hidden" /> : null}
            {spot >= lo && spot <= hi ? <ReferenceLine x={spot} stroke={theme.neutral} strokeDasharray="4 4" label={{ value: `spot $${num(spot, 0)}`, position: "top", fill: theme.text, fontSize: 11 }} /> : null}
            <Tooltip
              cursor={{ stroke: theme.line }}
              content={<ChartTip hide={["range"]} title={(l) => `Strike $${num(Number(l), 2)}`} format={(v) => pct(v, 1)} />}
            />
            {model === "student_t" ? <Line data={ladder.curve} dataKey="p_lognormal" name="Lognormal" stroke={theme.s3} strokeWidth={1.5} strokeDasharray="5 4" dot={false} isAnimationActive={false} /> : null}
            <Line data={ladder.curve} dataKey={key} name="Model P(above)" stroke={theme.s1} strokeWidth={2} dot={false} isAnimationActive={false} />
            <Scatter data={market} dataKey="market" name="Market mid" fill={theme.s2} stroke={theme.surface} strokeWidth={2} isAnimationActive={false}>
              <ErrorBar dataKey="range" direction="y" width={5} stroke={theme.s2} strokeWidth={1.5} />
            </Scatter>
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <p className="mt-1.5 text-sm leading-relaxed text-ink-2">
        Each dot is a strike. The line is the model's probability that the settlement average finishes above that strike. Where a dot sits <b>below</b> the line the market is cheaper than the model (a candidate to buy YES); <b>above</b>, it is richer (buy NO). A gap only becomes a trade if it survives fees and the safety margin.
      </p>
    </div>
  );
}

function LadderTable({ ladder }: { ladder: Ladder }) {
  if (!ladder.rows.length) return <Empty title="No strikes tracked for this event yet">Strikes near spot are selected automatically; give it a few seconds.</Empty>;
  const spot = ladder.spot ?? 0;
  const rows = [...ladder.rows].sort((a, b) => (b.strike ?? 0) - (a.strike ?? 0));
  const nearest = rows.reduce((best, r) => (Math.abs((r.strike ?? 0) - spot) < Math.abs((best.strike ?? 0) - spot) ? r : best), rows[0]);
  return (
    <TableWrap maxHeight={520}>
      <thead>
        <tr>
          <Th hint="The contract's condition. YES pays $1 if the 60-second average of the index at expiry satisfies it.">Strike</Th>
          <Th className="text-right" hint="Best price someone will pay for YES right now.">YES bid</Th>
          <Th className="text-right" hint="Cheapest YES on offer. Kalshi only shows bids, so this is 1 − the best NO bid.">YES ask</Th>
          <Th className="text-right" hint="The model's probability that YES pays: N(d₂) with the averaging adjustment. A fair price before fees.">Model fair</Th>
          <Th className="text-right" hint="Model minus the price you would pay, minus the fee per contract and the slippage buffer. Shown for the better side (YES or NO).">Edge</Th>
          <Th hint="BUY when the edge is at least the strategy's minimum and timing rules allow. Hover a chip for the reason.">Signal</Th>
          <Th className="text-right" hint="Contracts available at the best ask, YES side / NO side. Shadow fills cannot exceed what is really resting here.">Depth</Th>
          <Th className="text-right" hint="Dollars of payout change per $1 move in the coin, per contract (the binary's delta).">Delta</Th>
          <Th className="text-right" hint="Contracts this engine currently holds in this market (would-be position).">Held</Th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.ticker} className={cn(r.ticker === nearest.ticker && "bg-surface-2")}>
            <Td>
              <span className="font-medium">{r.label || r.ticker}</span>
              {r.ticker === nearest.ticker ? <Badge className="ml-2">nearest spot</Badge> : null}
              {r.strike_state && r.strike_state !== "known" ? <Badge tone="warn" className="ml-2">strike {r.strike_state}</Badge> : null}
              {r.result ? <Badge tone="accent" className="ml-2">settled {r.result.toUpperCase()}</Badge> : null}
            </Td>
            <Td className="text-right">{cents(r.yes_bid)}</Td>
            <Td className="text-right">{cents(r.yes_ask)}</Td>
            <Td className="text-right font-medium">{r.p_model == null ? "—" : cents(r.p_model)}</Td>
            <Td className="text-right">
              <DeltaCents value={r.best_edge} />
              {r.best_side ? <span className="ml-1 text-xs text-ink-3">{r.best_side.toUpperCase()}</span> : null}
            </Td>
            <Td>
              <SignalChip row={r} />
            </Td>
            <Td className="text-right text-ink-2">
              {compact(r.depth_yes)} / {compact(r.depth_no)}
            </Td>
            <Td className="text-right text-ink-2">{r.delta == null ? "—" : r.delta.toExponential(1)}</Td>
            <Td className="text-right">
              {r.position.length ? r.position.map((p) => `${num(p.qty, 0)} ${p.side.toUpperCase()} @ ${cents(p.avg_price)}`).join(", ") : <span className="text-ink-3">—</span>}
            </Td>
          </tr>
        ))}
      </tbody>
    </TableWrap>
  );
}

function Blotter({ event }: { event?: string }) {
  const { data } = useQuery({ queryKey: ["kalshi-trades", event ?? "all"], queryFn: () => api.get<{ trades: FillRow[] }>(`/kalshi/trades${qs({ limit: 60 })}`), refetchInterval: 10000 });
  const trades = data?.trades ?? [];
  if (!trades.length) return <Empty title="No would-be trades yet">When the model beats the ask by more than costs, the simulated fill and its reason appear here.</Empty>;
  return (
    <TableWrap maxHeight={300}>
      <thead>
        <tr>
          <Th>Time (ET)</Th>
          <Th>Market</Th>
          <Th>Trade</Th>
          <Th className="text-right">Price</Th>
          <Th className="text-right" hint="Kalshi's trading fee for this order.">Fee</Th>
          <Th hint="taker = filled against resting orders in the real book; maker = our resting bid was hit by a later trade.">Fill</Th>
          <Th>Why</Th>
        </tr>
      </thead>
      <tbody>
        {trades.map((t) => (
          <tr key={t.id}>
            <Td className="text-ink-2">{nyTime(t.ts)}</Td>
            <Td className="max-w-48 truncate">{t.symbol}</Td>
            <Td>
              <Badge tone={t.action === "buy" ? "good" : "outline"}>
                {t.action === "buy" ? "▲ BUY" : "▼ SELL"} {num(t.qty, 2)} {t.side.toUpperCase()}
              </Badge>
            </Td>
            <Td className="text-right">{cents(t.price)}</Td>
            <Td className="text-right text-ink-2">{usd(t.fee)}</Td>
            <Td className="text-ink-2">{t.liquidity}</Td>
            <Td className="min-w-72 max-w-md whitespace-normal text-sm leading-snug text-ink-2">{t.why}</Td>
          </tr>
        ))}
      </tbody>
    </TableWrap>
  );
}

interface SettlementRow { event: string; series: string; asset: string; close_ts: number; official: number | null; proxy: number | null; basis: number | null; markets: number; yes: number; pnl: number; trades: number; won: number }

function Settlements() {
  const { data } = useQuery({ queryKey: ["settlements"], queryFn: () => api.get<{ settlements: SettlementRow[] }>("/kalshi/settlements?limit=30"), refetchInterval: 30000 });
  const rows = data?.settlements ?? [];
  if (!rows.length) return <Empty title="No settled events yet">Hourly contracts settle on the hour. Results show up here a few minutes later, and feed the Calibration page.</Empty>;
  return (
    <TableWrap maxHeight={300}>
      <thead>
        <tr>
          <Th>Expired (ET)</Th>
          <Th>Event</Th>
          <Th className="text-right" hint="Kalshi's official settlement value: the 60-second average of the CF Benchmarks index.">Official</Th>
          <Th className="text-right" hint="Our own 60-second average of the spot proxy over the same minute.">Our proxy</Th>
          <Th className="text-right" hint="Proxy minus official. This is the error our spot proxy introduces into every model price.">Basis</Th>
          <Th className="text-right" hint="Would-be trades that settled in this event, and how many won.">Trades</Th>
          <Th className="text-right">P&L</Th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.event}>
            <Td className="text-ink-2">{nyDateTime(r.close_ts)}</Td>
            <Td>{r.event}</Td>
            <Td className="text-right">{r.official == null ? "—" : `$${num(r.official, 2)}`}</Td>
            <Td className="text-right text-ink-2">{r.proxy == null ? "—" : `$${num(r.proxy, 2)}`}</Td>
            <Td className="text-right">{r.basis == null ? "—" : <Delta value={r.basis} />}</Td>
            <Td className="text-right text-ink-2">{r.trades ? `${r.won}/${r.trades} won` : "—"}</Td>
            <Td className="text-right">{r.trades ? <Delta value={r.pnl} /> : <span className="text-ink-3">—</span>}</Td>
          </tr>
        ))}
      </tbody>
    </TableWrap>
  );
}

export default function KalshiDesk() {
  const [params, setParams] = useSearchParams();
  const events = useQuery({ queryKey: ["kalshi-events"], queryFn: () => api.get<{ events: EventRow[]; default: string | null }>("/kalshi/events"), refetchInterval: 15000 });
  const list = useMemo(() => events.data?.events ?? [], [events.data]);
  const requested = params.get("event");
  const selected = (requested && list.some((e) => e.event_ticker === requested) ? requested : null) ?? events.data?.default ?? null;
  const model = (params.get("model") as ModelKey | null) ?? null;
  const ladder = useQuery({
    queryKey: ["ladder", selected, model],
    queryFn: () => api.get<Ladder>(`/kalshi/events/${selected}/ladder${qs({ model })}`),
    enabled: !!selected,
    refetchInterval: 2500,
    placeholderData: (prev) => (prev && prev.event.event_ticker === selected ? prev : undefined),
  });
  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    next.set(key, value);
    setParams(next, { replace: true });
  };
  const data = ladder.data;
  const activeModel = (model ?? (data?.model as ModelKey | undefined) ?? "lognormal") as ModelKey;

  return (
    <div className="space-y-4">
      <PageTitle title="Kalshi Desk" sub="Kalshi sells yes-or-no contracts, such as: will Bitcoin be above $68,750 at 5 pm? A contract pays $1 for yes and $0 for no, so its price is the market's guess at the chance. This page compares that guess with our model's."
        explain={
          <>
            <p><b>Strike</b>: the price level in the question (the $68,750 above).</p>
            <p><b>Market price</b>: what people are paying. 40¢ means the market thinks there is about a 40% chance.</p>
            <p><b>Model</b>: our own estimate of the chance, from the Black–Scholes formula (the N(d₂) term), adjusted because Kalshi settles on the average price over the final 60 seconds.</p>
            <p><b>Edge</b>: model chance minus the price, after fees. The engine only places a practice bet when the edge is big enough, and it never sends anything to Kalshi.</p>
          </>
        }>
        <Select aria-label="Event" value={selected ?? ""} onChange={(e) => set("event", e.target.value)} className="w-72">
          {list.length === 0 ? <option value="">Looking for events…</option> : null}
          {list.map((e) => (
            <option key={e.event_ticker} value={e.event_ticker}>
              {e.label}
              {e.state !== "open" ? " (awaiting result)" : ""}
            </option>
          ))}
        </Select>
        <Segmented label="Model" value={activeModel} options={MODEL_OPTIONS} onChange={(v) => set("model", v)} />
      </PageTitle>

      {events.isLoading ? <Spinner label="Finding the next Kalshi events" /> : null}
      {!events.isLoading && list.length === 0 ? (
        <Card>
          <Empty title="No open crypto events found right now">Kalshi lists hourly and 15-minute BTC and ETH contracts around the clock; the next one should appear within a minute. If this persists, check Kalshi's health dot in the top bar.</Empty>
        </Card>
      ) : null}
      <ErrorNote error={ladder.error} />

      {data ? (
        <>
          <Card>
            <CardBody className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3 lg:grid-cols-6">
              <Metric label="Time left" hint="Time until the contract ends (its expiry) and the result is decided." sub={nyDateTime(data.event.close_ts)}>
                <Countdown to={data.event.close_ts} />
              </Metric>
              <Metric label={`${data.event.asset} price now`} hint="Median of four exchanges: our stand-in for the CF Benchmarks index Kalshi settles on.">
                {data.spot ? `$${num(data.spot, 2)}` : "—"}
              </Metric>
              <Metric label="Volatility (σ)" hint="How jumpy the price is, as a yearly percentage. This is the number fed to the model: Deribit's implied-vol index blended with our realized estimates, weighted toward realized as expiry nears." sub={data.sigma ? (data.sigma.source === "blend" ? `DVOL ${pct(data.sigma.implied, 0)} × ${pct(data.sigma.implied_weight, 0)} + realized ${pct(data.sigma.realized, 0)}` : data.sigma.source) : undefined}>
                {data.sigma ? pct(data.sigma.sigma, 1) : "—"}
              </Metric>
              <Metric label="Typical move by expiry" hint="A typical size for the coin's move between now and expiry (one standard deviation: S·σ·√τ). About two times in three it moves less than this.">
                {data.sigma_move ? `±$${num(data.sigma_move, 0)}` : "—"}
              </Metric>
              <Metric label="Smallest edge to trade" hint="The engine only places a practice bet when the model's chance beats the price by at least this much, after the fee and a safety margin." sub={data.params.strategy_id ? <span>strategy <StatusBadge status={data.params.status ?? "stopped"} /></span> : "no edge strategy"}>
                {cents(data.params.min_edge)}
              </Metric>
              <Metric label="Fee type" hint="Kalshi's fee per order: 0.07 × multiplier × contracts × price × (1 − price), rounded up to the cent." sub={`multiplier ${data.event.fee_multiplier ?? 1}`}>
                {data.event.fee_type ?? "quadratic"}
              </Metric>
            </CardBody>
          </Card>

          <Card>
            <CardHeader title="Model vs market: the chance of finishing above each price" hint="The blue line is our model's chance that the coin finishes at or above each price. The orange marks are what the market charges for the same bet. Where they are far apart, the model and the market disagree." />
            <CardBody>
              <ProbabilityCurve ladder={data} model={activeModel} />
            </CardBody>
          </Card>

          <Card fold="kalshi-ladder">
            <CardHeader
              title={`Strike ladder · ${data.event.label}`}
              hint="One row per contract in this event: the market's buy and sell prices, the model's chance, the edge after fees, and how sensitive the contract is to price moves (the Greeks). This is the full detail behind the chart above."
              action={<span className="num text-xs text-ink-3">updated <TimeAgo ts={data.ts} /></span>}
            />
            <LadderTable ladder={data} />
          </Card>
        </>
      ) : selected && ladder.isLoading ? (
        <Spinner label="Loading the ladder" />
      ) : null}

      <div className="grid items-start gap-4 xl:grid-cols-2">
        <Card fold="kalshi-trades" defaultOpen>
          <CardHeader title="Practice trades" hint="Bets the engine would have made, filled against Kalshi's real order book. Nothing was sent to Kalshi. The Why column gives the reason in a sentence." />
          <Blotter />
        </Card>
        <Card fold="kalshi-settled">
          <CardHeader title="How finished events turned out" hint="For each event that has ended: the official final price and how the practice bets on it paid." action={<Link className="text-sm text-accent hover:underline" to="/calibration">Is the model any good? →</Link>} />
          <Settlements />
        </Card>
      </div>
    </div>
  );
}
