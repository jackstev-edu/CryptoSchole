import { useMutation, useQuery } from "@tanstack/react-query";
import { Pause, Play } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { type Candle, type ChartMarker, ChartTip, PriceChart, axisProps, timeTick, useChartTheme } from "@/components/charts";
import { Badge, Button, Card, CardBody, CardHeader, Countdown, Delta, Empty, ErrorNote, Legend, Metric, PageTitle, Segmented, Select, Spinner, StatusBadge, TableWrap, Td, Th } from "@/components/ui";
import { type FillRow, type KrakenStatus, type NewsRow, type ReplicatorPoint, type StrategyView, api } from "@/lib/api";
import { num, nyDateTime, nyTime, pct, sci, usd } from "@/lib/format";
import { queryClient, useAppState } from "@/lib/live";
import { cn } from "@/lib/utils";

function StrategyButton({ s }: { s: StrategyView }) {
  const action = useMutation({ mutationFn: (a: string) => api.post(`/strategies/${s.id}/${a}`), onSettled: () => void queryClient.invalidateQueries() });
  return (
    <span className="inline-flex items-center gap-2">
      <StatusBadge status={s.status} />
      {s.status === "running" ? (
        <Button size="sm" disabled={action.isPending} onClick={() => action.mutate("stop")}>
          <Pause size={12} aria-hidden /> Stop and flatten
        </Button>
      ) : (
        <Button size="sm" variant="success" disabled={action.isPending} onClick={() => action.mutate("start")} data-testid={`start-${s.type}`}>
          <Play size={12} aria-hidden /> Start
        </Button>
      )}
      {action.error ? <span className="text-xs text-critical">{action.error.message}</span> : null}
    </span>
  );
}

// ------------------------------------------------------------------ accounts

function Accounts({ kraken }: { kraken: KrakenStatus }) {
  const spot = kraken.spot;
  const fut = kraken.futures;
  const balances = Object.entries(spot.balances ?? {});
  return (
    <div className="grid items-start gap-4 lg:grid-cols-2">
      <Card>
        <CardHeader title="Spot paper account" hint="A practice account for buying and selling the coins themselves at live prices. Each trade pays a 0.26% fee, as it would on the real exchange. The replicator trades here." />
        <CardBody className="space-y-4">
          <div className="grid grid-cols-3 gap-3">
            <Metric label="Value" hint="All balances marked at live prices.">{usd(spot.current_value)}</Metric>
            <Metric label="P&L since start" hint="Value minus the starting balance.">
              <Delta value={spot.current_value != null && spot.starting_balance != null ? spot.current_value - spot.starting_balance : null} />
            </Metric>
            <Metric label="Trades" hint="Filled paper trades in this account.">{spot.total_trades ?? 0}</Metric>
          </div>
          {balances.length === 0 ? (
            <div className="text-sm text-ink-3">Waiting for the paper engine to report balances…</div>
          ) : (
            <TableWrap>
              <thead>
                <tr>
                  <Th>Asset</Th>
                  <Th className="text-right">Total</Th>
                  <Th className="text-right" hint="Not reserved by a resting order.">Available</Th>
                  <Th className="text-right">Value</Th>
                </tr>
              </thead>
              <tbody>
                {balances.map(([asset, b]) => {
                  const price = asset === "USD" ? 1 : (kraken.prices[asset] ?? null);
                  return (
                    <tr key={asset}>
                      <Td className="font-medium">{asset}</Td>
                      <Td className="text-right">{asset === "USD" ? usd(b.total) : num(b.total, 6)}</Td>
                      <Td className="text-right text-ink-2">{asset === "USD" ? usd(b.available) : num(b.available, 6)}</Td>
                      <Td className="text-right">{price === null ? "—" : usd(b.total * price)}</Td>
                    </tr>
                  );
                })}
              </tbody>
            </TableWrap>
          )}
          {(spot.open_orders ?? []).length ? <div className="text-sm text-ink-2">{spot.open_orders.length} resting limit order(s). They fill when the paper engine is polled and the price has crossed.</div> : null}
        </CardBody>
      </Card>
      <Card fold="kraken-futures">
        <CardHeader title="Futures paper account" hint="A practice account for futures: contracts that follow a coin's price and can be held long (profit if it rises) or short (profit if it falls). Fees are 0.05%. The Kalshi delta hedge trades here." />
        <CardBody className="space-y-4">
          <div className="grid grid-cols-3 gap-3">
            <Metric label="Equity" hint="Collateral plus unrealized P&L.">{usd(fut.equity)}</Metric>
            <Metric label="P&L since start">
              <Delta value={fut.equity != null && fut.starting_collateral != null ? fut.equity - fut.starting_collateral : null} />
            </Metric>
            <Metric label="Unrealized">
              <Delta value={fut.unrealized_pnl} />
            </Metric>
          </div>
          {(fut.positions ?? []).length === 0 ? (
            <div className="text-sm text-ink-3">No futures positions. The delta hedge opens one when it is running and the Kalshi book has delta to offset.</div>
          ) : (
            <TableWrap>
              <thead>
                <tr>
                  <Th>Contract</Th>
                  <Th>Side</Th>
                  <Th className="text-right" hint="One PF_XBTUSD contract is 1 BTC.">Size</Th>
                  <Th className="text-right">Entry</Th>
                  <Th className="text-right">Mark</Th>
                  <Th className="text-right">Unrealized</Th>
                </tr>
              </thead>
              <tbody>
                {fut.positions.map((p) => (
                  <tr key={p.symbol}>
                    <Td className="font-medium">{p.symbol}</Td>
                    <Td>
                      <Badge tone={p.side === "long" ? "good" : "outline"}>{p.side === "long" ? "▲ long" : "▼ short"}</Badge>
                    </Td>
                    <Td className="text-right">{num(p.size, 4)}</Td>
                    <Td className="text-right">{usd(p.entry_price)}</Td>
                    <Td className="text-right">{usd(p.mark_price)}</Td>
                    <Td className="text-right">
                      <Delta value={p.unrealized_pnl} />
                    </Td>
                  </tr>
                ))}
              </tbody>
            </TableWrap>
          )}
        </CardBody>
      </Card>
    </div>
  );
}

// ------------------------------------------------------------------ replicator

interface RepState {
  strike?: number; expiry_ts?: number; target?: number; held?: number; band?: number; option_value?: number; replica_value?: number; hedge_error?: number;
  gamma_pnl?: number; theta_pnl?: number; fees?: number; trades?: number; sigma?: number; realized_sigma?: number | null; premium?: number; delta?: number;
  gamma?: number; spot?: number; quantity?: number; asset?: string; option_type?: string; done?: boolean; payoff?: number | null;
  pde?: { theta: number; carry: number; gamma_term: number; discount: number; residual: number };
}

function PdeTerms({ pde }: { pde: NonNullable<RepState["pde"]> }) {
  const terms = [
    { key: "θ", name: "Theta (time decay)", value: pde.theta, hint: "∂V/∂t: what the option loses per year just by time passing." },
    { key: "rSΔ", name: "Carry on the hedge", value: pde.carry, hint: "r·S·Δ: financing of the coins held as the hedge. Zero when r = 0." },
    { key: "½σ²S²Γ", name: "Gamma (convexity)", value: pde.gamma_term, hint: "½σ²S²Γ: what the curvature earns per year if the coin moves with volatility σ." },
    { key: "−rV", name: "Discounting", value: pde.discount, hint: "−r·V: interest on the option's own value. Zero when r = 0." },
  ];
  const scale = Math.max(...terms.map((t) => Math.abs(t.value)), 1e-9);
  return (
    <div>
      <div className="space-y-1.5">
        {terms.map((t) => (
          <div key={t.key} className="grid grid-cols-[10.5rem_1fr_6.5rem] items-center gap-2 text-sm" title={t.hint}>
            <span className="truncate text-ink-2">
              <span className="num font-semibold text-ink">{t.key}</span> {t.name}
            </span>
            <span className="relative h-3 rounded-sm bg-surface-3">
              <span className="absolute left-1/2 top-0 h-full w-px bg-line-strong" />
              <span
                className={cn("absolute top-0 h-full rounded-sm", t.value >= 0 ? "bg-up" : "bg-down")}
                style={{ width: `${(Math.abs(t.value) / scale) * 50}%`, left: t.value >= 0 ? "50%" : `${50 - (Math.abs(t.value) / scale) * 50}%` }}
              />
            </span>
            <span className="num text-right text-ink">{Math.abs(t.value) < 0.5 ? "" : t.value > 0 ? "▲ " : "▼ "}{usd(Math.abs(t.value), 0)}/yr</span>
          </div>
        ))}
      </div>
      <div className="num mt-2 flex items-center justify-between border-t border-line pt-2 text-sm">
        <span className="text-ink-2">Sum of the four terms (the PDE says 0)</span>
        <span className="font-semibold text-ink">{usd(pde.residual, 4)}/yr</span>
      </div>
    </div>
  );
}

function Replicator({ strategies }: { strategies: StrategyView[] }) {
  const theme = useChartTheme();
  const reps = strategies.filter((s) => s.type === "replicator");
  const [chosen, setChosen] = useState<string | null>(null);
  const active = reps.find((s) => s.id === chosen) ?? reps.find((s) => s.status === "running") ?? reps[0];
  const series = useQuery({
    queryKey: ["replicator", active?.id],
    queryFn: () => api.get<{ points: ReplicatorPoint[] }>(`/replicator/${active?.id}/series?hours=48`),
    enabled: !!active,
    refetchInterval: 15000,
  });
  if (!active) {
    return (
      <Card fold="kraken-replicator">
        <CardHeader title="Synthetic option replicator" hint="An experiment from the textbook: an option's payoff can be copied by holding a changing amount of the coin itself (delta hedging). If Black–Scholes is right, the cost of doing so lands close to the option's price. The gap is the hedging error." />
        <Empty title="No replicator strategy yet">
          Create one on the <Link className="text-accent hover:underline" to="/strategies">Strategies</Link> page (type “Synthetic option replicator”).
        </Empty>
      </Card>
    );
  }
  const st = active.state as RepState;
  const started = st.strike !== undefined;
  const points = series.data?.points ?? [];
  const q = Number(st.quantity ?? active.params.quantity ?? 0);
  const targetPct = q > 0 && st.target !== undefined ? st.target / q : 0;
  const heldPct = q > 0 && st.held !== undefined ? st.held / q : 0;
  const bandPct = q > 0 && st.band !== undefined ? st.band / q : 0;
  return (
    <Card>
      <CardHeader
        title="Synthetic option replicator"
        hint="Holds Q·N(d₁) of the coin and rebalances inside a band, so that cash plus coin tracks a virtual option. The Black–Scholes hedging argument, run live."
        action={
          <>
            {reps.length > 1 ? (
              <Select aria-label="Replicator" value={active.id} onChange={(e) => setChosen(e.target.value)}>
                {reps.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name}
                  </option>
                ))}
              </Select>
            ) : null}
            <StrategyButton s={active} />
          </>
        }
      />
      {!started ? (
        <Empty title={`“${active.name}” has not been started`}>
          Press <b>Start</b> to write a virtual {String(active.params.option_type) === "protective_put" ? "protective put" : "call"} on {String(active.params.quantity)} {String(active.params.asset)} with {String(active.params.expiry_hours)} hours to expiry. The engine will buy the hedge on the Kraken spot paper account and keep it in line with delta. Change the terms on the{" "}
          <Link className="text-accent hover:underline" to="/strategies">Strategies</Link> page.
        </Empty>
      ) : (
        <CardBody className="space-y-4">
          <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4 lg:grid-cols-8">
            <Metric label="Strike K" hint="Strike of the virtual option.">${num(st.strike, 0)}</Metric>
            <Metric label="Expires in" hint="Time left on the virtual option.">{st.done ? "expired" : <Countdown to={st.expiry_ts} />}</Metric>
            <Metric label="Implied σ" hint="The volatility the hedge assumes (DVOL or manual)." sub={st.realized_sigma ? `realized so far ${pct(st.realized_sigma, 0)}` : undefined}>{pct(st.sigma, 1)}</Metric>
            <Metric label="Option value" hint="Black–Scholes value of the virtual option now (times Q).">{usd(st.option_value)}</Metric>
            <Metric label="Replica value" hint="Cash plus coins held, starting from the option's premium. Should track the option value.">{usd(st.replica_value)}</Metric>
            <Metric label="Hedging error" hint="Replica minus option. Negative means replication has cost more than the model said: usually fees, or realized vol above implied.">
              <Delta value={st.hedge_error} />
            </Metric>
            <Metric label="Fees paid" hint="Trading fees on the paper account. Every rebalance pays the taker fee." sub={`${st.trades ?? 0} trades`}>{usd(st.fees)}</Metric>
            <Metric label="Gamma P&L" hint="Σ ½·Γ·S²·(σ²realized − σ²implied)·dt. Positive when the coin moved more than the implied vol priced in. The replica falls short by about this much.">
              <Delta value={st.gamma_pnl} />
            </Metric>
          </div>

          <div>
            <div className="mb-1 flex items-center justify-between text-sm text-ink-2">
              <span>
                Delta: target <b className="num text-ink">{num(st.target, 5)}</b> vs held <b className="num text-ink">{num(st.held, 5)}</b> {String(st.asset ?? "")}
              </span>
              <span className="num text-ink-3">rebalance band ±{num(st.band, 5)}</span>
            </div>
            <div className="relative h-4 rounded bg-surface-3" role="img" aria-label={`Target delta ${pct(targetPct, 0)}, held ${pct(heldPct, 0)} of Q`}>
              <div className="absolute top-0 h-full rounded-sm bg-s1/25" style={{ left: `${Math.max(0, targetPct - bandPct) * 100}%`, width: `${Math.min(1, 2 * bandPct) * 100}%` }} />
              <div className="absolute top-0 h-full w-0.5 bg-s1" style={{ left: `${Math.min(1, targetPct) * 100}%` }} />
              <div className="absolute top-1/2 h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-surface bg-s2" style={{ left: `${Math.min(1, Math.max(0, heldPct)) * 100}%` }} />
            </div>
            <div className="mt-1">
              <Legend items={[{ label: "target Q·N(d₁)", color: theme.s1 }, { label: "no-trade band", color: theme.s1, shape: "band" }, { label: "held", color: theme.s2, shape: "dot" }]} />
            </div>
          </div>

          {points.length < 3 ? (
            <div className="rounded-md border border-line bg-surface-2 px-3 py-4 text-center text-sm text-ink-2">Charts fill in after about a minute (a point is recorded every 15 seconds).</div>
          ) : (
            <div className="grid items-start gap-4 lg:grid-cols-2">
              <div>
                <div className="mb-1 flex items-center justify-between">
                  <h3 className="text-sm font-semibold text-ink">Option value vs replicating portfolio</h3>
                  <Legend items={[{ label: "Option (theory)", color: theme.s1 }, { label: "Replica (cash + coin)", color: theme.s2 }]} />
                </div>
                <div className="h-48">
                  <ResponsiveContainer>
                    <LineChart data={points} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
                      <CartesianGrid stroke={theme.grid} vertical={false} />
                      <XAxis dataKey="ts" type="number" domain={["dataMin", "dataMax"]} tickFormatter={timeTick} {...axisProps(theme)} minTickGap={50} />
                      <YAxis width={70} domain={["auto", "auto"]} tickFormatter={(v: number) => `$${num(v, 0)}`} {...axisProps(theme)} />
                      <Tooltip content={<ChartTip title={(l) => nyDateTime(Number(l))} format={(v) => usd(v)} />} />
                      <Line dataKey="option_value" name="Option value" stroke={theme.s1} strokeWidth={2} dot={false} isAnimationActive={false} />
                      <Line dataKey="replica_value" name="Replica value" stroke={theme.s2} strokeWidth={2} dot={false} isAnimationActive={false} />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              </div>
              <div>
                <div className="mb-1 flex items-center justify-between">
                  <h3 className="text-sm font-semibold text-ink">Why the replica drifts: attribution</h3>
                  <Legend items={[{ label: "Hedging error", color: theme.neutral }, { label: "− Gamma P&L", color: theme.s1 }, { label: "− Fees", color: theme.s2 }]} />
                </div>
                <div className="h-48">
                  <ResponsiveContainer>
                    <LineChart data={points.map((p) => ({ ts: p.ts, hedge_error: p.hedge_error, neg_gamma: -p.gamma_pnl, neg_fees: -p.fees }))} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
                      <CartesianGrid stroke={theme.grid} vertical={false} />
                      <XAxis dataKey="ts" type="number" domain={["dataMin", "dataMax"]} tickFormatter={timeTick} {...axisProps(theme)} minTickGap={50} />
                      <YAxis width={70} tickFormatter={(v: number) => `${v < 0 ? "-" : ""}$${Math.abs(v).toFixed(0)}`} {...axisProps(theme)} />
                      <ReferenceLine y={0} stroke={theme.line} />
                      <Tooltip content={<ChartTip title={(l) => nyDateTime(Number(l))} format={(v) => `${v >= 0 ? "+" : "−"}$${Math.abs(v).toFixed(2)}`} />} />
                      <Line dataKey="neg_gamma" name="− Gamma P&L" stroke={theme.s1} strokeWidth={2} dot={false} isAnimationActive={false} />
                      <Line dataKey="neg_fees" name="− Fees" stroke={theme.s2} strokeWidth={2} dot={false} isAnimationActive={false} />
                      <Line dataKey="hedge_error" name="Hedging error" stroke={theme.neutral} strokeWidth={2} strokeDasharray="5 4" dot={false} isAnimationActive={false} />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              </div>
            </div>
          )}

          <div className="grid items-start gap-4 lg:grid-cols-2">
            <div>
              <h3 className="mb-2 text-sm font-semibold text-ink">The Black–Scholes PDE, term by term, for this option right now</h3>
              {st.pde ? <PdeTerms pde={st.pde} /> : <div className="text-sm text-ink-3">Available while the option is live.</div>}
            </div>
            <p className="text-sm leading-relaxed text-ink-2">
              <b className="text-ink">Reading this panel.</b> The PDE θ + rSΔ + ½σ²S²Γ − rV = 0 is an energy balance: the time decay you pay (θ, red) is exactly what the convexity is expected to earn (the gamma term, green) if the coin really moves with volatility σ. Delta hedging removes the first-order exposure, so what is left is that trade-off. When realized volatility comes in above the implied σ, gamma earns more than θ costs and the true option beats the replica: the hedging error goes negative by the accumulated <i>gamma P&L</i>. Fees push it further down each time the hedge is rebalanced; a wider band trades less but tracks less tightly.
            </p>
          </div>
        </CardBody>
      )}
    </Card>
  );
}

// ------------------------------------------------------------------ delta hedge

function HedgePanel({ strategies }: { strategies: StrategyView[] }) {
  const hedge = strategies.find((s) => s.type === "kalshi_delta_hedge");
  if (!hedge) {
    return (
      <Card fold="kraken-hedge">
        <CardHeader title="Kalshi delta hedge" hint="Kalshi bets gain or lose as the coin moves. This strategy holds the opposite position in futures so the two roughly cancel. It is off by default: the hedge needed is large and its fees usually cost more than it saves." />
        <Empty title="No delta-hedge strategy">Create one on the Strategies page to offset the Kalshi book's exposure with futures.</Empty>
      </Card>
    );
  }
  const view = (hedge.state.view ?? {}) as Record<string, { symbol: string; kalshi_delta: number; target: number; current: number; diff: number; band: number; spot: number; notional: number }>;
  const rows = Object.entries(view);
  return (
    <Card>
      <CardHeader
        title="Kalshi delta hedge"
        hint="Adds up the delta of every open Kalshi position and holds the opposite amount of perpetual futures, inside a band so it does not churn."
        action={<StrategyButton s={hedge} />}
      />
      <CardBody>
        {rows.length === 0 ? (
          <p className="text-sm leading-relaxed text-ink-2">
            {hedge.status === "running" ? "Waiting for the first evaluation…" : "Off by default."} A binary's delta is how many dollars its value moves per $1 move in the coin. Summed over the Kalshi book it is an exposure you did not ask for; this strategy shorts (or buys) that many coins of PF_XBTUSD / PF_ETHUSD on the futures paper account. Note the scale: a 15-minute contract near the money has a large delta, so hedging a $25 position can need thousands of dollars of futures, and the round-trip fee can exceed the trade's edge.
          </p>
        ) : (
          <TableWrap>
            <thead>
              <tr>
                <Th>Coin</Th>
                <Th className="text-right" hint="Σ contracts × binary delta over open Kalshi positions, in coins. Positive means the book gains when the coin rises.">Kalshi delta</Th>
                <Th className="text-right" hint="−delta × hedge ratio, capped by the notional limit and rounded to the contract's minimum size.">Hedge target</Th>
                <Th className="text-right" hint="Signed futures position now. Negative is short.">Holding</Th>
                <Th className="text-right" hint="Target minus holding. An order is sent only when this exceeds the band.">Off by</Th>
                <Th className="text-right" hint="Hysteresis band, in coins.">Band</Th>
                <Th className="text-right">Notional</Th>
              </tr>
            </thead>
            <tbody>
              {rows.map(([asset, v]) => (
                <tr key={asset}>
                  <Td className="font-medium">
                    {asset} <span className="text-ink-3">{v.symbol}</span>
                  </Td>
                  <Td className="text-right">{sci(v.kalshi_delta, 4)}</Td>
                  <Td className="text-right">{num(v.target, 4)}</Td>
                  <Td className="text-right">{num(v.current, 4)}</Td>
                  <Td className={cn("text-right", Math.abs(v.diff) >= v.band ? "text-warning" : "text-ink-2")}>{num(v.diff, 4)}</Td>
                  <Td className="text-right text-ink-2">±{num(v.band, 4)}</Td>
                  <Td className="text-right">{usd(v.notional, 0)}</Td>
                </tr>
              ))}
            </tbody>
          </TableWrap>
        )}
      </CardBody>
    </Card>
  );
}

// ------------------------------------------------------------------ page

export default function KrakenDesk() {
  const [asset, setAsset] = useState<"BTC" | "ETH">("BTC");
  const { data: state } = useAppState();
  const kraken = useQuery({ queryKey: ["kraken"], queryFn: () => api.get<KrakenStatus>("/kraken"), refetchInterval: 5000 });
  const bars = useQuery({ queryKey: ["bars", asset], queryFn: () => api.get<{ bars: Candle[] }>(`/spot/${asset}/bars?n=720`), refetchInterval: 10000 });
  const fills = useQuery({ queryKey: ["kraken-fills"], queryFn: () => api.get<{ fills: FillRow[] }>("/kraken/fills?limit=200"), refetchInterval: 15000 });
  const news = useQuery({ queryKey: ["news", asset, "markers"], queryFn: () => api.get<{ news: NewsRow[] }>(`/news?tag=${asset}&limit=40`), refetchInterval: 120000 });

  const symbols = useMemo(() => {
    const k = kraken.data;
    return k ? [k.pairs[asset], k.futures_symbols[asset]] : [];
  }, [kraken.data, asset]);
  const markers: ChartMarker[] = useMemo(() => {
    const out: ChartMarker[] = [];
    for (const f of fills.data?.fills ?? []) {
      if (symbols.includes(f.symbol)) out.push({ time: f.ts, kind: f.action === "buy" ? "buy" : "sell", text: `${f.venue === "kraken_futures" ? "F " : ""}${num(f.qty, 4)}` });
    }
    for (const n of news.data?.news ?? []) out.push({ time: n.published_ts, kind: "news" });
    return out;
  }, [fills.data, news.data, symbols]);

  const engineName = kraken.data?.engine === "simulator" ? "built-in simulator (kraken-cli is not installed on this machine)" : `kraken-cli ${kraken.data?.version?.replace("kraken ", "") ?? ""} paper engine`;
  return (
    <div className="space-y-4">
      <PageTitle
        title="Kraken Desk"
        sub="Kraken is a crypto exchange. This is its practice mode: real live prices, pretend money."
        explain={
          <>
            <p><b>Spot</b> means buying and selling the coin itself. <b>Futures</b> are contracts that follow the coin's price and can also profit when it falls.</p>
            <p>Two experiments run here. The <b>replicator</b> tries to copy an option's payoff just by buying and selling the coin in small steps. The <b>delta hedge</b> uses futures to cancel out the price risk of the Kalshi bets.</p>
            <p className="text-ink-2">Orders are handled by: {engineName}.</p>
          </>
        }
      >
        <Segmented label="Asset" value={asset} options={[{ value: "BTC", label: "BTC" }, { value: "ETH", label: "ETH" }]} onChange={setAsset} />
      </PageTitle>
      <ErrorNote error={kraken.error} />
      {kraken.data?.error ? <ErrorNote error={`Kraken paper engine: ${kraken.data.error}`} /> : null}

      <Card>
        <CardHeader
          title={`${asset} / USD · 1-minute`}
          hint="The spot proxy (median of four exchanges), seeded with Kraken's history. ▲ and ▼ mark this engine's paper fills; dots mark headlines tagged with this coin."
          action={<span className="hidden text-xs text-ink-3 sm:inline">▲ buy fill · ▼ sell fill · ● headline</span>}
        />
        <CardBody>{bars.data?.bars.length ? <PriceChart candles={bars.data.bars} markers={markers} /> : <Spinner label="Loading price history" />}</CardBody>
      </Card>

      {kraken.data ? <Accounts kraken={kraken.data} /> : <Spinner label="Asking the paper engine for balances" />}
      {state ? <Replicator strategies={state.strategies} /> : null}
      {state ? <HedgePanel strategies={state.strategies} /> : null}

      <Card fold="kraken-fills">
        <CardHeader title="Practice trades on Kraken" hint="Every practice trade the Kraken paper engine filled, newest first." />
        {(fills.data?.fills ?? []).length === 0 ? (
          <Empty title="No Kraken paper fills yet">Start the replicator above (or the delta hedge) and its orders will appear here and on the chart.</Empty>
        ) : (
          <TableWrap maxHeight={280}>
            <thead>
              <tr>
                <Th>Time (ET)</Th>
                <Th>Account</Th>
                <Th>Symbol</Th>
                <Th>Side</Th>
                <Th className="text-right">Size</Th>
                <Th className="text-right">Price</Th>
                <Th className="text-right">Fee</Th>
                <Th>Strategy</Th>
              </tr>
            </thead>
            <tbody>
              {(fills.data?.fills ?? []).map((f) => (
                <tr key={f.id}>
                  <Td className="text-ink-2">{nyTime(f.ts)}</Td>
                  <Td className="text-ink-2">{f.venue === "kraken_futures" ? "futures" : "spot"}</Td>
                  <Td>{f.symbol}</Td>
                  <Td>
                    <Badge tone={f.action === "buy" ? "good" : "outline"}>{f.action === "buy" ? "▲ buy" : "▼ sell"}</Badge>
                  </Td>
                  <Td className="text-right">{num(f.qty, 5)}</Td>
                  <Td className="text-right">{usd(f.price)}</Td>
                  <Td className="text-right text-ink-2">{usd(f.fee)}</Td>
                  <Td className="text-ink-2">{f.strategy_id || "—"}</Td>
                </tr>
              ))}
            </tbody>
          </TableWrap>
        )}
      </Card>
    </div>
  );
}
