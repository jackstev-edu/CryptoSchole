import { useMutation, useQuery } from "@tanstack/react-query";
import { ExternalLink, Pause, Play } from "lucide-react";
import { Link } from "react-router";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { ChartTip, axisProps, timeTick, useChartTheme } from "@/components/charts";
import { Badge, Button, Card, CardBody, CardHeader, Countdown, Delta, DeltaCents, DeltaPill, Dot, Empty, Legend, Metric, More, PageTitle, Spinner, StatusBadge, TableWrap, Td, Th, TimeAgo, Tip } from "@/components/ui";
import { type State, type StrategyView, api } from "@/lib/api";
import { cents, num, nyDateTime, nyTime, pct, usd } from "@/lib/format";
import { queryClient, useAppState } from "@/lib/live";

const VENUE_LABEL: Record<string, string> = { total: "All accounts", kalshi: "Kalshi", kraken_spot: "Kraken spot", kraken_futures: "Kraken futures" };

function EquityCard({ state }: { state: State }) {
  const theme = useChartTheme();
  const { data } = useQuery({ queryKey: ["equity"], queryFn: () => api.get<{ series: Record<string, [number, number][]>; start: Record<string, number | null> }>("/equity?hours=24"), refetchInterval: 30000 });
  // One axis: every curve is P&L since its own starting balance, so venues of different size compare directly.
  const rows = new Map<number, Record<string, number>>();
  for (const [venue, points] of Object.entries(data?.series ?? {})) {
    const start = data?.start[venue];
    if (start === null || start === undefined) continue;
    for (const [ts, equity] of points) {
      const key = Math.round(ts / 60) * 60;
      rows.set(key, { ...(rows.get(key) ?? { ts: key }), [venue]: equity - start });
    }
  }
  const chart = [...rows.values()].sort((a, b) => a.ts - b.ts);
  const colors: Record<string, string> = { total: theme.neutral, kalshi: theme.s1, kraken_spot: theme.s2, kraken_futures: theme.s3 };
  const venues = ["total", "kalshi", "kraken_spot", "kraken_futures"];
  return (
    <Card className="lg:col-span-2">
      <CardHeader
        title="How the practice money is doing"
        hint="Each line is one practice account: how much it has gained or lost since it started. Above zero is profit, below zero is loss. The dashed All accounts line adds the three together."
        action={<Legend items={venues.map((v) => ({ label: VENUE_LABEL[v], color: colors[v], shape: v === "total" ? "dash" : "line" }))} />}
      />
      <CardBody>
        <div className="mb-3 grid grid-cols-2 gap-3 sm:grid-cols-4">
          {venues.map((v) => {
            const e = state.equity[v];
            return (
              <Metric key={v} label={VENUE_LABEL[v]} hint={v === "total" ? "Sum of the three paper accounts." : v === "kalshi" ? "Kalshi paper bankroll: cash plus open positions marked at the bid." : "Reported by Kraken's paper engine, marked at live prices."} sub={e?.equity != null && e.start != null ? <Delta value={e.equity - e.start} /> : "waiting for data"}>
                {usd(e?.equity)}
              </Metric>
            );
          })}
        </div>
        {chart.length < 3 ? (
          <Empty title="The equity curve starts after a couple of minutes">A point is recorded every minute. Leave the app running and the curves will fill in.</Empty>
        ) : (
          <div className="h-52">
            <ResponsiveContainer>
              <LineChart data={chart} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
                <CartesianGrid stroke={theme.grid} vertical={false} />
                <XAxis dataKey="ts" type="number" domain={["dataMin", "dataMax"]} tickFormatter={timeTick} {...axisProps(theme)} minTickGap={50} />
                <YAxis width={76} tickFormatter={(v: number) => `${v < 0 ? "-" : ""}$${Math.abs(v).toFixed(0)}`} {...axisProps(theme)} />
                <Tooltip content={<ChartTip title={(l) => nyDateTime(Number(l))} format={(v) => `${v >= 0 ? "+" : "−"}$${Math.abs(v).toFixed(2)}`} />} />
                {venues.map((v) => (
                  <Line key={v} dataKey={v} name={VENUE_LABEL[v]} stroke={colors[v]} strokeWidth={2} strokeDasharray={v === "total" ? "5 4" : undefined} dot={false} isAnimationActive={false} connectNulls />
                ))}
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}
      </CardBody>
    </Card>
  );
}

function TodayCard({ state }: { state: State }) {
  const limit = Number((state.risk.limits as { max_daily_loss_usd?: number }).max_daily_loss_usd ?? 0);
  const used = limit > 0 ? Math.min(1, Math.max(0, -state.day_pnl / limit)) : 0;
  return (
    <Card>
      <CardHeader title="Today" hint="Profit or loss since the day began (midnight UTC, which is the evening in New York). It counts finished trades and trades still open." />
      <CardBody className="space-y-4">
        <Metric label="Profit or loss today" hint="P&L: finished trades plus the current value of open ones, since the UTC day began.">
          <DeltaPill value={state.day_pnl} className="mt-1 text-3xl" />
        </Metric>
        <div>
          <div className="mb-1 flex justify-between text-xs text-ink-3">
            <span>Daily safety limit used</span>
            <span className="num">
              {pct(used, 0)} of {usd(limit, 0)}
            </span>
          </div>
          <div className="h-1.5 overflow-hidden rounded-full bg-surface-3" role="meter" aria-valuenow={Math.round(used * 100)} aria-valuemin={0} aria-valuemax={100} aria-label="Daily loss limit used">
            <div className={used > 0.75 ? "h-full bg-critical" : "h-full bg-accent"} style={{ width: `${used * 100}%` }} />
          </div>
        </div>
        <More label="the numbers behind this" id="overview-today">
          <div className="grid grid-cols-2 gap-3">
            <Metric label="Kalshi cash" hint="Practice money not tied up in open bets.">{usd(state.kalshi.cash)}</Metric>
            <Metric label="Money at stake" hint="What was paid for the open Kalshi bets: the most that can still be lost on them.">{usd(state.kalshi.exposure)}</Metric>
            <Metric label="Fees paid" hint="All Kalshi trading fees so far (0.07 × price × (1 − price) per contract, rounded up to the cent per order).">{usd(state.kalshi.fees)}</Metric>
            <Metric label="Orders, last minute" hint="A safety rule blocks new orders above a per-minute limit.">{state.risk.orders_last_minute}</Metric>
          </div>
        </More>
        {state.risk.cooldown_remaining_s > 0 ? (
          <Badge tone="warn">Cooling down {state.risk.cooldown_remaining_s}s: {state.risk.cooldown_reason}</Badge>
        ) : null}
      </CardBody>
    </Card>
  );
}

export function StrategyCard({ s }: { s: StrategyView }) {
  const action = useMutation({ mutationFn: (a: string) => api.post(`/strategies/${s.id}/${a}`), onSettled: () => void queryClient.invalidateQueries() });
  const scan = s.state.last_scan as { markets?: number; candidates?: number; best_edge?: number | null; best_market?: string | null } | undefined;
  const view = s.state.view as Record<string, { kalshi_delta: number; target: number; current: number }> | undefined;
  return (
    <div className="rounded-md border border-line bg-surface-2 p-2.5">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <Link to="/strategies" className="block truncate text-[0.95rem] font-semibold text-ink hover:underline">
            {s.name}
          </Link>
          <div className="truncate text-xs text-ink-3">{s.label}</div>
        </div>
        <StatusBadge status={s.status} />
      </div>
      <div className="mt-2 min-h-8 text-sm leading-snug text-ink-2">
        {s.note ? <span className="text-warning">{s.note}</span> : null}
        {!s.note && s.type === "kalshi_edge" && scan?.markets !== undefined ? (
          <span>
            Scanning {scan.markets} markets. Best edge right now: <DeltaCents value={scan.best_edge} />
            {scan.best_market ? <span className="text-ink-3"> ({scan.best_market.split("-").slice(-1)[0]})</span> : null}
          </span>
        ) : null}
        {!s.note && s.type === "kalshi_delta_hedge" && view
          ? Object.entries(view).map(([asset, v]) => (
              <span key={asset} className="num mr-3">
                {asset}: Δ {v.kalshi_delta.toFixed(4)}, hedge {v.current.toFixed(4)}
              </span>
            ))
          : null}
        {!s.note && s.type === "replicator" && s.state.strike !== undefined ? (
          <span className="num">
            K ${num(Number(s.state.strike), 0)}, held {Number(s.state.held ?? 0).toFixed(4)}, hedging error <Delta value={Number(s.state.hedge_error ?? 0)} />
          </span>
        ) : null}
        {!s.note && s.status === "stopped" && !scan && !view && s.state.strike === undefined ? <span className="text-ink-3">Not started.</span> : null}
      </div>
      <div className="mt-2 flex gap-1.5">
        {s.status === "running" ? (
          <Button size="sm" disabled={action.isPending} onClick={() => action.mutate("pause")} aria-label={`Pause ${s.name}`}>
            <Pause size={12} aria-hidden /> Pause
          </Button>
        ) : (
          <Button size="sm" variant="success" disabled={action.isPending} onClick={() => action.mutate("start")} aria-label={`Start ${s.name}`}>
            <Play size={12} aria-hidden /> Start
          </Button>
        )}
      </div>
      {action.error ? <div className="mt-1 text-xs text-critical">{action.error.message}</div> : null}
    </div>
  );
}

export function SentimentMark({ sentiment }: { sentiment: string | null }) {
  if (!sentiment) return null;
  const map: Record<string, { glyph: string; cls: string }> = { bullish: { glyph: "▲", cls: "text-up" }, bearish: { glyph: "▼", cls: "text-down" }, neutral: { glyph: "●", cls: "text-ink-3" } };
  const m = map[sentiment] ?? map.neutral;
  return (
    <Tip text={`Tagged ${sentiment} by the optional LLM sentiment tagger.`}>
      <span className={`text-xs ${m.cls}`} aria-label={sentiment}>
        {m.glyph}
      </span>
    </Tip>
  );
}

export default function Overview() {
  const { data: state, isLoading } = useAppState();
  if (isLoading || !state) return <Spinner label="Connecting to the engine" />;
  const engine = state.health.engine;
  return (
    <div className="space-y-4">
      <PageTitle
        title="Overview"
        sub={
          <>
            Your practice-trading scoreboard. The prices are real; the money is pretend. Trading is{" "}
            <b>{engine.kill_switch.engaged ? "blocked by the emergency stop" : engine.running ? "on" : "off"}</b>.
          </>
        }
        explain={
          <>
            <p>CryptoSchole watches real Bitcoin and Ethereum prices and makes <b>practice trades with pretend money</b>, so you can see how a pricing model behaves without risking anything.</p>
            <p><span className="font-semibold text-up">▲ Green</span> means up or profit. <span className="font-semibold text-down">▼ Red</span> means down or loss.</p>
            <p>Every card has a <b>What is this?</b> button with a short explanation. Cards with a <b>Show</b> button hold extra detail you can open when you want it.</p>
            <p className="text-ink-2">Under the hood: Kalshi runs in {engine.kalshi_mode} mode and Kraken on the {engine.kraken_engine === "simulator" ? "built-in simulator" : "kraken-cli paper engine"}.</p>
          </>
        }
      />

      <div className="grid items-start gap-4 lg:grid-cols-3">
        <EquityCard state={state} />
        <TodayCard state={state} />
      </div>

      <div className="grid items-start gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader title="Open bets on Kalshi" hint="Each row is a practice bet that has not finished yet. Entry is the price paid, Mark is what it could be sold for right now, and Unrealized is the profit or loss if it were sold now. Nothing was really bought." action={<Link className="text-sm text-accent hover:underline" to="/kalshi">Kalshi Desk →</Link>} />
          {state.positions.length === 0 ? (
            <Empty title="No open positions">
              {engine.running ? "The engine is looking. It only places a practice bet when its model disagrees with the market price by more than the fees plus a safety margin, so quiet stretches are normal." : "Press Start trading (top bar) and start a strategy to begin."}
            </Empty>
          ) : (
            <TableWrap maxHeight={260}>
              <thead>
                <tr>
                  <Th>Market</Th>
                  <Th>Side</Th>
                  <Th className="text-right">Qty</Th>
                  <Th className="text-right" hint="Average price paid per contract.">Entry</Th>
                  <Th className="text-right" hint="Current bid: what one contract could be sold for now.">Mark</Th>
                  <Th className="text-right" hint="Mark value minus cost, before settlement.">Unrealized</Th>
                  <Th className="text-right" hint="Model edge per contract at entry, after fees and slippage buffer.">Edge in</Th>
                  <Th className="text-right">Expires</Th>
                </tr>
              </thead>
              <tbody>
                {state.positions.map((p) => (
                  <tr key={p.id}>
                    <Td>
                      <Link to={`/kalshi?event=${p.event}`} className="hover:underline">
                        <span className="font-medium">{p.asset}</span> <span className="text-ink-2">{p.subtitle || p.symbol}</span>
                      </Link>
                    </Td>
                    <Td>
                      <Badge tone={p.side === "yes" ? "accent" : "outline"}>{p.side.toUpperCase()}</Badge>
                    </Td>
                    <Td className="text-right">{num(p.qty, 2)}</Td>
                    <Td className="text-right">{cents(p.avg_price)}</Td>
                    <Td className="text-right">{cents(p.mark)}</Td>
                    <Td className="text-right">
                      <Delta value={p.unrealized} />
                    </Td>
                    <Td className="text-right">
                      <DeltaCents value={p.entry_edge} />
                    </Td>
                    <Td className="text-right">
                      <Countdown to={p.close_ts} />
                    </Td>
                  </tr>
                ))}
              </tbody>
            </TableWrap>
          )}
        </Card>

        <Card>
          <CardHeader title="Strategies" hint="A strategy is a set of rules that decides when to trade. Pause one and it stops placing new trades but keeps what it already holds." action={<Link className="text-sm text-accent hover:underline" to="/strategies">Manage →</Link>} />
          <CardBody className="space-y-2">
            {state.strategies.length === 0 ? <Empty title="No strategies yet">Create one on the Strategies page.</Empty> : state.strategies.map((s) => <StrategyCard key={s.id} s={s} />)}
          </CardBody>
        </Card>
      </div>

      <div className="grid items-start gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader title="What the engine just did, and why" hint="Every trade the engine tried, newest first, each with its reason in a sentence. The Decision Log page has the full history and the exact numbers behind each one." action={<Link className="text-sm text-accent hover:underline" to="/log">Decision Log →</Link>} />
          {state.decisions.length === 0 ? (
            <Empty title="Nothing decided yet">Decisions appear here as soon as a strategy sends its first order.</Empty>
          ) : (
            <ul className="max-h-72 divide-y divide-line/60 overflow-y-auto">
              {state.decisions.map((d) => (
                <li key={d.id} className="flex items-start gap-2 px-3 py-2">
                  <StatusBadge status={d.status} />
                  <div className="min-w-0 flex-1">
                    <div className="text-[0.95rem] leading-snug text-ink">{d.why}</div>
                    <div className="num mt-0.5 text-xs text-ink-3">
                      {nyTime(d.ts)} · {d.venue} · {d.symbol || "system"}
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <div className="space-y-4">
          <Card fold="overview-health">
            <CardHeader title="Are the data feeds working?" hint="The engine needs fresh prices. Green means fresh, amber means delayed, red means nothing recent. It refuses to trade on old data." />
            <CardBody className="space-y-1.5">
              {Object.entries(state.health.venues).map(([key, v]) => (
                <div key={key} className="flex items-center justify-between gap-2 text-sm">
                  <span className="flex items-center gap-2 text-ink">
                    <Dot level={v.status} />
                    {v.label}
                  </span>
                  <span className="num truncate text-ink-3">
                    {v.age === null ? "no data yet" : `${v.age.toFixed(0)} s ago`} · {v.detail}
                  </span>
                </div>
              ))}
              {state.kraken.error ? <div className="text-sm text-warning">Kraken: {state.kraken.error}</div> : null}
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="Next contracts to finish" hint="Kalshi contracts end at a set time (the expiry). These are the next ones, with a countdown." />
            <CardBody className="space-y-1.5">
              {state.next_events.length === 0 ? (
                <div className="text-sm text-ink-3">Looking for the next Kalshi events…</div>
              ) : (
                state.next_events.slice(0, 4).map((e) => (
                  <Link key={e.event_ticker} to={`/kalshi?event=${e.event_ticker}`} className="flex items-center justify-between gap-2 text-sm hover:underline">
                    <span className="truncate text-ink">{e.label}</span>
                    <Countdown to={e.close_ts} className="text-ink-2" />
                  </Link>
                ))
              )}
            </CardBody>
          </Card>
        </div>
      </div>

      <Card>
        <CardHeader title="News" hint="Headlines only, from news sites' public feeds. Click one to read the article on the publisher's own site." action={<Link className="text-sm text-accent hover:underline" to="/news">All headlines →</Link>} />
        {state.news.length === 0 ? (
          <Empty title="No headlines yet">Feeds are polled every few minutes. If this stays empty, check the feed status in Settings.</Empty>
        ) : (
          <div className="flex gap-2 overflow-x-auto p-3">
            {state.news.map((n) => (
              <a key={n.id} href={n.link} target="_blank" rel="noreferrer noopener" className="group w-64 shrink-0 rounded-md border border-line bg-surface-2 p-2.5 hover:border-line-strong">
                <div className="line-clamp-2 text-[0.95rem] font-medium leading-snug text-ink group-hover:underline">{n.title}</div>
                <div className="mt-1.5 flex items-center gap-1.5 text-xs text-ink-3">
                  <SentimentMark sentiment={n.sentiment} />
                  {n.source} · <TimeAgo ts={n.published_ts} />
                  {n.tags.slice(0, 2).map((t) => (
                    <Badge key={t}>{t}</Badge>
                  ))}
                  <ExternalLink size={11} className="ml-auto" aria-hidden />
                </div>
              </a>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}
