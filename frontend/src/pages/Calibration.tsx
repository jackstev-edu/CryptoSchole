import { useMutation, useQuery } from "@tanstack/react-query";
import { FlaskConical } from "lucide-react";
import { useState } from "react";
import { CartesianGrid, ComposedChart, ErrorBar, Line, LineChart, ReferenceLine, ResponsiveContainer, Scatter, Tooltip, XAxis, YAxis } from "recharts";
import { ChartTip, axisProps, timeTick, useChartTheme } from "@/components/charts";
import { Badge, Button, Card, CardBody, CardHeader, Delta, DeltaCents, Empty, ErrorNote, Legend, Metric, PageTitle, Segmented, Select, Spinner, TableWrap, Td, Th } from "@/components/ui";
import { type BacktestRun, type Report, type ScoreGroup, api, qs } from "@/lib/api";
import { num, nyDateTime, pct, usd } from "@/lib/format";
import { queryClient } from "@/lib/live";
import { cn } from "@/lib/utils";

type ModelKey = "lognormal" | "student_t";
const MODEL_NAME: Record<string, string> = { lognormal: "Lognormal", student_t: "Student-t", market: "Market mid" };

function VerdictCard({ verdict }: { verdict: Report["verdict"] }) {
  const tone = { good: "border-good/50 bg-good/10", bad: "border-critical/50 bg-critical/10", neutral: "border-line-strong bg-surface-2" }[verdict.tone];
  const glyph = { good: "✓", bad: "✗", neutral: "•" }[verdict.tone];
  return (
    <div data-testid="verdict" className={cn("rounded-lg border p-3.5", tone)}>
      <div className="flex items-start gap-2.5">
        <span aria-hidden className="mt-0.5 text-lg font-bold text-ink">{glyph}</span>
        <div>
          <p className="text-lg font-semibold leading-snug text-ink">{verdict.headline}</p>
          <p className="mt-1 text-base leading-relaxed text-ink-2">{verdict.detail}</p>
        </div>
      </div>
    </div>
  );
}

const signed = (v: number | null) => (v === null ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(3)}`);

function ScoreTable({ title, groups, model, hint }: { title: string; groups: [string, ScoreGroup][]; model: ModelKey; hint: string }) {
  const f = (v: number | null) => (v === null ? "—" : v.toFixed(4));
  return (
    <Card fold={`cal-${title}`}>
      <CardHeader title={title} hint={hint} />
      {groups.every(([, g]) => g.n === 0) ? (
        <Empty title="Nothing scored yet">Scores appear after the first tracked market settles.</Empty>
      ) : (
        <TableWrap>
          <thead>
            <tr>
              <Th>Group</Th>
              <Th className="text-right" hint="Checkpoints with both a model value and a market mid: the rows the comparison uses.">N</Th>
              <Th className="text-right" hint="Brier score: mean squared error of the probability. 0 is perfect; 0.25 is what always saying 50% scores. Lower is better.">Brier model</Th>
              <Th className="text-right" hint="The same score for the market's mid price. This is the baseline to beat.">Brier market</Th>
              <Th hint="Which forecaster had the lower Brier score in this group.">Better</Th>
              <Th className="text-right" hint="Log loss: penalizes confident mistakes much harder than Brier does. Lower is better.">Log loss model</Th>
              <Th className="text-right">Log loss market</Th>
            </tr>
          </thead>
          <tbody>
            {groups.map(([name, g]) => {
              const bm = g[model].brier;
              const bk = g.market.brier;
              const better = bm === null || bk === null || g.n === 0 ? null : Math.abs(bm - bk) < 0.0005 ? "tie" : bm < bk ? "model" : "market";
              return (
                <tr key={name}>
                  <Td className="font-medium">{name}</Td>
                  <Td className="text-right text-ink-2">{g.n}</Td>
                  <Td className="text-right">{f(bm)}</Td>
                  <Td className="text-right">{f(bk)}</Td>
                  <Td>{better === null ? <span className="text-ink-3">—</span> : <Badge tone={better === "model" ? "good" : better === "market" ? "bad" : "neutral"}>{better === "model" ? "✓ model" : better === "market" ? "✗ market" : "= tie"}</Badge>}</Td>
                  <Td className="text-right text-ink-2">{f(g[model].log_loss)}</Td>
                  <Td className="text-right text-ink-2">{f(g.market.log_loss)}</Td>
                </tr>
              );
            })}
          </tbody>
        </TableWrap>
      )}
    </Card>
  );
}

function Reliability({ report, model }: { report: Report; model: ModelKey }) {
  const theme = useChartTheme();
  const bins = report.calibration.reliability.model.filter((b) => b.n > 0);
  const market = report.calibration.reliability.market.filter((b) => b.n > 0);
  // 95% Wilson interval drawn as an error bar on each point: [distance below, distance above]
  const data = bins.map((b) => ({ predicted: b.predicted as number, realized: b.realized as number, band: [(b.realized as number) - (b.ci_low as number), (b.ci_high as number) - (b.realized as number)] as [number, number], n: b.n }));
  const marketData = market.map((b) => ({ predicted: b.predicted as number, market: b.realized as number, n: b.n }));
  return (
    <Card>
      <CardHeader title="When the model says 70%, does it happen 70% of the time?" hint="Forecasts are grouped by the chance they gave (10 groups). For each group the chart shows how often YES really happened. A well-calibrated forecaster sits on the diagonal line. This is called a reliability diagram. Tall bars mean too few cases to be sure." />
      <CardBody>
        {data.length === 0 ? (
          <Empty title="No settled checkpoints yet">The engine logs model and market probabilities at fixed times before each expiry and scores them when Kalshi publishes the result. The first points arrive a few minutes after the next hourly settlement.</Empty>
        ) : (
          <>
            <div className="mb-2">
              <Legend items={[{ label: `${MODEL_NAME[model]} model`, color: theme.s1 }, { label: "95% interval (model), shown as bars", color: theme.s1, shape: "band" }, { label: "Market mid", color: theme.s2, shape: "dot" }, { label: "Perfect calibration", color: theme.neutral, shape: "dash" }]} />
            </div>
            <div className="h-72">
              <ResponsiveContainer>
                <ComposedChart margin={{ top: 6, right: 12, bottom: 4, left: 0 }}>
                  <CartesianGrid stroke={theme.grid} />
                  <XAxis dataKey="predicted" type="number" domain={[0, 1]} ticks={[0, 0.2, 0.4, 0.6, 0.8, 1]} tickFormatter={(v: number) => pct(v, 0)} allowDuplicatedCategory={false} {...axisProps(theme)} label={{ value: "predicted probability", position: "insideBottom", offset: -2, fill: theme.axis, fontSize: 11 }} />
                  <YAxis type="number" domain={[0, 1]} ticks={[0, 0.2, 0.4, 0.6, 0.8, 1]} tickFormatter={(v: number) => pct(v, 0)} width={44} {...axisProps(theme)} />
                  <ReferenceLine segment={[{ x: 0, y: 0 }, { x: 1, y: 1 }]} stroke={theme.neutral} strokeDasharray="5 4" />
                  <Tooltip content={<ChartTip hide={["band"]} title={(l, p) => `Predicted ${pct(Number(l), 0)} · n = ${String(p[0]?.payload?.n ?? "")}`} format={(v) => pct(v, 1)} />} />
                  <Line data={data} dataKey="realized" name="Model: realized frequency" stroke={theme.s1} strokeWidth={2} dot={{ r: 4, fill: theme.s1, stroke: theme.surface, strokeWidth: 2 }} isAnimationActive={false}>
                    <ErrorBar dataKey="band" direction="y" width={6} stroke={theme.s1} strokeWidth={1.5} strokeOpacity={0.55} />
                  </Line>
                  <Scatter data={marketData} dataKey="market" name="Market: realized frequency" fill={theme.s2} stroke={theme.surface} strokeWidth={2} isAnimationActive={false} />
                </ComposedChart>
              </ResponsiveContainer>
            </div>
            <p className="mt-1 text-sm text-ink-2">Points above the diagonal: the event happened more often than forecast (the forecaster was too low). Below: too high.</p>
          </>
        )}
      </CardBody>
    </Card>
  );
}

function TradesSection({ report, title }: { report: Report; title?: string }) {
  const theme = useChartTheme();
  const t = report.trades;
  const skips = Object.entries(t.skips);
  return (
    <div className="grid items-start gap-4 lg:grid-cols-3">
      <Card className="lg:col-span-2">
        <CardHeader title={title ?? "Practice bets: profit and loss after fees"} hint="The running total of profit and loss from practice bets that have finished, after fees. Each step is one bet settling." />
        <CardBody>
          <div className="mb-3 grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4">
            <Metric label="P&L after fees" hint="Total settled profit and loss, net of Kalshi fees.">
              <Delta value={t.pnl} />
            </Metric>
            <Metric label="Hit rate" hint="Share of settled trades that paid out. A strategy buying cheap contracts can be profitable with a low hit rate, and vice versa." sub={`${t.n} settled trades`}>{pct(t.hit_rate, 0)}</Metric>
            <Metric label="Edge at entry" hint="Average edge per contract the model believed it had when entering, after fees and slippage buffer." sub={<span>realized <DeltaCents value={t.avg_realized_per_contract} /> / contract</span>}>
              <DeltaCents value={t.avg_edge_at_entry} />
            </Metric>
            <Metric label="Max drawdown" hint="Largest peak-to-trough fall of the cumulative P&L curve." sub={t.sharpe_daily === null ? `Sharpe needs ≥ 2 days (${t.days} so far)` : `daily Sharpe ${t.sharpe_daily.toFixed(2)}`}>{usd(t.max_drawdown)}</Metric>
          </div>
          {t.curve.length < 2 ? (
            <Empty title={t.n === 0 ? "No settled trades yet" : "One settled trade so far"}>The curve needs at least two settled trades.</Empty>
          ) : (
            <div className="h-52">
              <ResponsiveContainer>
                <LineChart data={t.curve} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
                  <CartesianGrid stroke={theme.grid} vertical={false} />
                  <XAxis dataKey="ts" type="number" domain={["dataMin", "dataMax"]} tickFormatter={timeTick} {...axisProps(theme)} minTickGap={50} />
                  <YAxis width={70} tickFormatter={(v: number) => `${v < 0 ? "-" : ""}$${Math.abs(v).toFixed(0)}`} {...axisProps(theme)} />
                  <ReferenceLine y={0} stroke={theme.line} />
                  <Tooltip content={<ChartTip hide={["pnl"]} title={(l) => nyDateTime(Number(l))} format={(v) => `${v >= 0 ? "+" : "−"}$${Math.abs(v).toFixed(2)}`} />} />
                  <Line dataKey="equity" name="Cumulative P&L" type="stepAfter" stroke={theme.s1} strokeWidth={2} dot={false} isAnimationActive={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          )}
        </CardBody>
      </Card>
      <Card fold="cal-skips">
        <CardHeader title="Trades not taken, and why" hint="Each time the engine looked at a contract and decided not to bet, it recorded why. This counts those reasons (at most once a minute per contract)." />
        {skips.length === 0 ? (
          <Empty title="No skips recorded yet" />
        ) : (
          <TableWrap maxHeight={330}>
            <thead>
              <tr>
                <Th>Reason</Th>
                <Th className="text-right">Count</Th>
                <Th className="text-right">Share</Th>
              </tr>
            </thead>
            <tbody>
              {skips.map(([reason, count]) => (
                <tr key={reason}>
                  <Td className="whitespace-normal">{reason}</Td>
                  <Td className="text-right">{num(count, 0)}</Td>
                  <Td className="text-right text-ink-2">{pct(count / Math.max(1, t.skipped_total), 0)}</Td>
                </tr>
              ))}
            </tbody>
          </TableWrap>
        )}
      </Card>
    </div>
  );
}

function Backtest({ model }: { model: ModelKey }) {
  const theme = useChartTheme();
  const [kind, setKind] = useState<"kalshi_edge" | "replicator">("kalshi_edge");
  const [series, setSeries] = useState("KXBTCD");
  const [events, setEvents] = useState(4);
  const [selected, setSelected] = useState<number | null>(null);
  const runs = useQuery({ queryKey: ["backtests"], queryFn: () => api.get<{ runs: BacktestRun[] }>("/backtest"), refetchInterval: (q) => ((q.state.data?.runs ?? []).some((r) => r.status === "running") ? 2500 : 30000) });
  const start = useMutation({
    mutationFn: () => api.post<{ id: number }>("/backtest", kind === "kalshi_edge" ? { kind, series, events, strikes_per_event: 6, params: { model } } : { kind, params: { expiry_hours: 8, quantity: 0.05 } }),
    onSuccess: (d) => {
      setSelected(d.id);
      void queryClient.invalidateQueries({ queryKey: ["backtests"] });
    },
  });
  const list = runs.data?.runs ?? [];
  const current = selected ?? list[0]?.id ?? null;
  const detail = useQuery({ queryKey: ["backtests", "detail", current], queryFn: () => api.get<BacktestRun>(`/backtest/${current}`), enabled: current !== null, refetchInterval: (q) => (q.state.data?.status === "running" ? 2500 : false) });
  const d = detail.data;
  return (
    <Card fold="cal-backtest" defaultOpen>
      <CardHeader
        title="Backtest"
        hint="Replays recent history through the same engine, strategy, risk checks and fill logic as live, in a separate process with a simulated clock."
        action={
          <>
            <Select aria-label="Backtest type" value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}>
              <option value="kalshi_edge">Kalshi edge strategy</option>
              <option value="replicator">Option replicator</option>
            </Select>
            {kind === "kalshi_edge" ? (
              <>
                <Select aria-label="Series" value={series} onChange={(e) => setSeries(e.target.value)}>
                  {["KXBTCD", "KXETHD", "KXBTC", "KXETH"].map((s) => (
                    <option key={s}>{s}</option>
                  ))}
                </Select>
                <Select aria-label="Events" value={events} onChange={(e) => setEvents(Number(e.target.value))}>
                  {[2, 4, 6, 8].map((n) => (
                    <option key={n} value={n}>
                      last {n} hours
                    </option>
                  ))}
                </Select>
              </>
            ) : null}
            <Button variant="default" size="sm" disabled={start.isPending} onClick={() => start.mutate()} data-testid="run-backtest">
              <FlaskConical size={13} aria-hidden /> Run
            </Button>
          </>
        }
      />
      <CardBody className="space-y-4">
        <div className="rounded-md border border-warning/40 bg-warning-bg px-3 py-2 text-sm leading-relaxed text-ink">
          <b>Bar data, optimistic fills.</b> Backtests use 1-minute bars: one synthetic book level at each minute's closing bid/ask with an assumed depth, no moves inside the minute, Kraken alone as the spot proxy. Treat results as an upper bound, and only as a sanity check on parameters before paper running.
        </div>
        <ErrorNote error={start.error} />
        {list.length === 0 && !start.isPending ? <Empty title="No backtests yet">Pick a type and press Run. A Kalshi backtest downloads candlesticks for the last few settled events and takes up to a minute.</Empty> : null}
        {list.length > 0 ? (
          <div className="flex flex-wrap gap-1.5">
            {list.slice(0, 8).map((r) => (
              <button key={r.id} type="button" onClick={() => setSelected(r.id)} className={cn("num cursor-pointer rounded border px-2 py-1 text-sm", r.id === current ? "border-accent bg-accent/10 text-ink" : "border-line text-ink-2 hover:border-line-strong")}>
                #{r.id} · {String(r.params.kind) === "replicator" ? "replicator" : String(r.params.series)} · {r.status === "running" ? "running…" : r.status}
              </button>
            ))}
          </div>
        ) : null}
        {d?.status === "running" ? <Spinner label="Replaying history through the engine" /> : null}
        {d?.status === "error" ? <ErrorNote error={d.error ?? "The backtest failed."} /> : null}
        {d?.status === "done" && d.kind === "kalshi_edge" && d.report ? (
          <div className="space-y-4">
            <VerdictCard verdict={d.report.verdict} />
            <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4 lg:grid-cols-6">
              <Metric label="Events replayed">{String(d.summary?.events ?? "—")}</Metric>
              <Metric label="Checkpoints scored">{String(d.summary?.checkpoints ?? "—")}</Metric>
              <Metric label="Brier model" hint="Lower is better.">{d.summary?.brier_model == null ? "—" : Number(d.summary.brier_model).toFixed(4)}</Metric>
              <Metric label="Brier market">{d.summary?.brier_market == null ? "—" : Number(d.summary.brier_market).toFixed(4)}</Metric>
              <Metric label="Trades">{String(d.summary?.trades ?? 0)}</Metric>
              <Metric label="P&L after fees">
                <Delta value={Number(d.summary?.pnl ?? 0)} />
              </Metric>
            </div>
            <TradesSection report={d.report} title="Backtest: would-be trade P&L (bar data, optimistic fills)" />
          </div>
        ) : null}
        {d?.status === "done" && d.kind === "replicator" && d.points ? (
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4 lg:grid-cols-7">
              <Metric label="Premium">{usd(Number(d.summary?.premium ?? 0))}</Metric>
              <Metric label="Payoff">{usd(Number(d.summary?.payoff ?? 0))}</Metric>
              <Metric label="Hedging error">
                <Delta value={Number(d.summary?.hedge_error ?? 0)} />
              </Metric>
              <Metric label="Gamma P&L">
                <Delta value={Number(d.summary?.gamma_pnl ?? 0)} />
              </Metric>
              <Metric label="Fees">{usd(Number(d.summary?.fees ?? 0))}</Metric>
              <Metric label="Implied σ">{pct(Number(d.summary?.implied_sigma ?? 0), 0)}</Metric>
              <Metric label="Realized σ">{pct(Number(d.summary?.realized_sigma ?? 0), 0)}</Metric>
            </div>
            <Legend items={[{ label: "Option value", color: theme.s1 }, { label: "Replica value", color: theme.s2 }]} />
            <div className="h-52">
              <ResponsiveContainer>
                <LineChart data={d.points} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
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
        ) : null}
      </CardBody>
    </Card>
  );
}

export default function Calibration() {
  const [model, setModel] = useState<ModelKey>("lognormal");
  const [series, setSeries] = useState("");
  const [minutes, setMinutes] = useState("");
  const report = useQuery({ queryKey: ["calibration", model, series, minutes], queryFn: () => api.get<Report>(`/calibration${qs({ model, series, minutes })}`), refetchInterval: 30000 });
  const r = report.data;
  return (
    <div className="space-y-4">
      <PageTitle title="Calibration & Results" sub="Is the model any good? After each contract finishes we check who was closer to what really happened: our model, or the market's own price. Covers the last 30 days."
        explain={
          <>
            <p>At set times before each contract ends (50, 30, 15, 5 and 1 minutes) the engine writes down two guesses: the model's chance and the market's price. These are <b>checkpoints</b>.</p>
            <p>When the result is known, each guess gets a <b>Brier score</b>: the squared gap between the guess and what happened. 0 is perfect, 0.25 is a coin flip, and <b>lower is better</b>.</p>
            <p>Guesses about the same moment rise and fall together, so 100 checkpoints are not 100 separate tests. The verdict counts <b>settlement times</b> instead, and only says better or worse when the difference is too large to be luck (its 95% interval excludes zero).</p>
          </>
        }>
        <Select aria-label="Series" value={series} onChange={(e) => setSeries(e.target.value)}>
          <option value="">All series</option>
          {(r?.series ?? []).map((s) => (
            <option key={s}>{s}</option>
          ))}
        </Select>
        <Select aria-label="Time to expiry" value={minutes} onChange={(e) => setMinutes(e.target.value)}>
          <option value="">All checkpoints</option>
          {(r?.checkpoint_marks ?? [50, 30, 15, 5, 1]).map((m) => (
            <option key={m} value={m}>
              T−{m} min
            </option>
          ))}
        </Select>
        <Segmented label="Model" value={model} options={[{ value: "lognormal", label: "Lognormal" }, { value: "student_t", label: "Student-t" }]} onChange={setModel} />
      </PageTitle>
      <ErrorNote error={report.error} />
      {!r ? (
        <Spinner label="Scoring" />
      ) : (
        <>
          <VerdictCard verdict={r.verdict} />
          <div className="grid items-start gap-4 lg:grid-cols-2">
            <Reliability report={r} model={model} />
            <div className="space-y-4">
              <Card>
                <CardHeader title="The scores" hint="Model and market are scored on exactly the same checkpoints. Lower Brier is better. The interval shows how sure we can be about the difference: if it includes zero, the gap could be luck." />
                <CardBody className="grid grid-cols-2 gap-x-6 gap-y-4">
                  <Metric label={`Brier · ${MODEL_NAME[model]}`} hint="Average squared gap between the model's chance and what happened. Lower is better; 0 is perfect and 0.25 is a coin flip.">{r.calibration.overall[model].brier?.toFixed(4) ?? "—"}</Metric>
                  <Metric label="Brier · market" hint="The same score for the market mid: the baseline.">{r.calibration.overall.market.brier?.toFixed(4) ?? "—"}</Metric>
                  <Metric label="Settlement times" hint="Separate moments at which contracts finished. Checkpoints that settle together move together, so this is the honest count of independent tests. A verdict needs at least 20." sub={`${r.calibration.overall.n} checkpoints · ${r.pending_checkpoints ?? 0} waiting`}>
                    {r.calibration.significance.settlements}
                  </Metric>
                  <Metric
                    label="Model − market"
                    hint="Difference in Brier score; negative means the model was better. The range is a 95% interval from resampling whole settlement times (a bootstrap). If it includes zero, the gap could be luck."
                    sub={r.calibration.significance.ci_low === null ? "interval needs 2+ settlement times" : `95%: ${signed(r.calibration.significance.ci_low)} to ${signed(r.calibration.significance.ci_high)}`}
                  >
                    {r.calibration.significance.diff === null ? "—" : signed(r.calibration.significance.diff)}
                  </Metric>
                </CardBody>
              </Card>
              <Card fold="cal-basis">
                <CardHeader title="Our price vs the official price" hint="Kalshi settles on an official index (CF Benchmarks). The engine cannot see that index live, so it uses the middle price of four exchanges instead. This measures how far apart the two were at each settlement (the basis)." />
                <CardBody className="grid grid-cols-3 gap-3">
                  <Metric label="Mean basis" hint="Average signed difference. A persistent bias here biases every model probability.">{r.basis.mean === null ? "—" : <Delta value={r.basis.mean} />}</Metric>
                  <Metric label="Mean |basis|" hint="Typical size of the proxy error, in dollars of the coin.">{r.basis.mean_abs === null ? "—" : usd(r.basis.mean_abs)}</Metric>
                  <Metric label="Events measured">{r.basis.n}</Metric>
                </CardBody>
              </Card>
            </div>
          </div>
          <div className="grid items-start gap-4 xl:grid-cols-2">
            <ScoreTable title="By time to expiry" hint="Scores at each checkpoint before expiry. Forecasts get easier (lower Brier) as expiry approaches; what matters is model versus market in the same row." model={model} groups={Object.entries(r.calibration.by_minutes).map(([m, g]) => [`T−${m} min`, g])} />
            <ScoreTable title="By series" hint="Scores per Kalshi series." model={model} groups={Object.entries(r.calibration.by_series)} />
          </div>
          <TradesSection report={r} />
        </>
      )}
      <Backtest model={model} />
    </div>
  );
}
