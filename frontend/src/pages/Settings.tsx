import { useMutation, useQuery } from "@tanstack/react-query";
import { RotateCcw } from "lucide-react";
import { type ReactNode, useState } from "react";
import { Badge, Button, Card, CardBody, CardHeader, Dialog, Dot, ErrorNote, Hint, Input, PageTitle, Segmented, Slider, Spinner, Switch } from "@/components/ui";
import { ApiError, type Dict, type SettingsPayload, api } from "@/lib/api";
import { pct } from "@/lib/format";
import { queryClient } from "@/lib/live";

type Section = "app" | "risk" | "news";

function useSave() {
  return useMutation({
    mutationFn: ({ section, patch }: { section: Section; patch: Dict }) => api.put<{ note: string | null }>(`/settings/${section}`, patch),
    onSuccess: () => void queryClient.invalidateQueries(),
  });
}

function Row({ label, hint, children, error }: { label: string; hint: string; children: ReactNode; error?: string }) {
  return (
    <div className="grid grid-cols-1 items-center gap-1.5 border-b border-line/50 py-2 last:border-b-0 sm:grid-cols-[1fr_minmax(11rem,14rem)]">
      <div className="flex items-center gap-1 text-[0.95rem] text-ink">
        {label} <Hint text={hint} />
      </div>
      <div>
        {children}
        {error ? <div role="alert" className="mt-1 text-xs text-critical">⚠ {error}</div> : null}
      </div>
    </div>
  );
}

/** A number field that saves on blur / Enter and shows the server's validation message inline. */
function NumberSetting({ label, hint, value, section, path, prefix, suffix }: { label: string; hint: string; value: number | null; section: Section; path: string[]; prefix?: string; suffix?: string }) {
  const [text, setText] = useState<string | null>(null);
  const save = useSave();
  const commit = () => {
    if (text === null || text === String(value ?? "")) return setText(null);
    const patch: Dict = {};
    let cursor = patch;
    path.forEach((key, i) => {
      if (i === path.length - 1) cursor[key] = text === "" ? null : Number(text);
      else cursor = cursor[key] = {} as Dict;
    });
    save.mutate({ section, patch }, { onSuccess: () => setText(null) });
  };
  const message = save.error instanceof ApiError ? (save.error.fields[0]?.message ?? save.error.message) : save.error ? String(save.error) : undefined;
  return (
    <Row label={label} hint={hint} error={message}>
      <div className="flex items-center gap-1.5">
        {prefix ? <span className="text-sm text-ink-3">{prefix}</span> : null}
        <Input inputMode="decimal" aria-label={label} value={text ?? String(value ?? "")} onChange={(e) => { setText(e.target.value); save.reset(); }} onBlur={commit} onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()} className={message ? "border-critical" : ""} />
        {suffix ? <span className="whitespace-nowrap text-sm text-ink-3">{suffix}</span> : null}
      </div>
    </Row>
  );
}

function KeyRow({ name, configured, detail }: { name: string; configured: boolean; detail: string }) {
  return (
    <div className="flex items-start justify-between gap-3 border-b border-line/50 py-2 last:border-b-0">
      <div>
        <div className="text-[0.95rem] font-medium text-ink">{name}</div>
        <div className="mt-0.5 text-sm leading-relaxed text-ink-2">{detail}</div>
      </div>
      <Badge tone={configured ? "good" : "neutral"}>{configured ? "configured ✓" : "not set"}</Badge>
    </div>
  );
}

function ResetButton({ which, label, detail }: { which: string; label: string; detail: string }) {
  const [open, setOpen] = useState(false);
  const reset = useMutation({ mutationFn: () => api.post("/paper/reset", { which }), onSuccess: () => { setOpen(false); void queryClient.invalidateQueries(); } });
  return (
    <>
      <Button onClick={() => setOpen(true)}>
        <RotateCcw size={13} aria-hidden /> {label}
      </Button>
      <Dialog open={open} onOpenChange={setOpen} title={`${label}?`} description={detail}>
        <ErrorNote error={reset.error} />
        <div className="mt-3 flex justify-end gap-2">
          <Button onClick={() => setOpen(false)}>Cancel</Button>
          <Button variant="danger" disabled={reset.isPending} onClick={() => reset.mutate()}>Reset</Button>
        </div>
      </Dialog>
    </>
  );
}

export default function SettingsPage() {
  const { data, isLoading, error } = useQuery({ queryKey: ["settings"], queryFn: () => api.get<SettingsPayload>("/settings"), refetchInterval: 20000 });
  const save = useSave();
  if (isLoading || !data) return error ? <ErrorNote error={error} /> : <Spinner />;
  const app = data.app as { kalshi: { mode: string; bankroll_usd: number }; pricing: { model: string; student_t_nu: number; r: number; trimmed_mean_adjustment: boolean; greeks_min_tau_seconds: number }; vol: { implied_weight: number; implied_full_weight_tau_hours: number; ewma_lambda: number; ewma_lambda_1s: number; manual_override: number | null; realized_weights: Record<string, number> }; engine: { tick_seconds: number } };
  const risk = data.risk as { max_daily_loss_usd: number; max_orders_per_minute: number; stale_data_seconds: number; loss_cooldown_trigger_usd: number; loss_cooldown_seconds: number; kalshi: Record<string, number>; kraken_spot: Record<string, number>; kraken_futures: Record<string, number> };
  const news = data.news as { enabled: boolean; poll_seconds: number; feeds: { name: string; url: string; enabled: boolean }[]; sentiment: { enabled: boolean; model: string } };
  const w = app.vol.implied_weight;
  const realizedTotal = Object.values(app.vol.realized_weights).reduce((a, b) => a + b, 0) || 1;
  const saveNote = save.data?.note;

  return (
    <div className="space-y-4">
      <PageTitle title="Settings" sub="Limits, keys and options. Changes are checked, saved and applied straight away; there is no need to restart." />
      {Object.entries(data.errors).map(([section, message]) => (
        <ErrorNote key={section} error={`config/${section}.yaml has an error, so defaults are in use: ${message}`} />
      ))}
      <ErrorNote error={save.error} />
      {saveNote ? <div className="rounded-md border border-warning/40 bg-warning-bg px-3 py-2 text-sm text-ink">{saveNote}</div> : null}

      <div className="grid items-start gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader title="Keys" hint="No keys are needed. If you add an optional one, it stays in the .env file on this computer: this page is only told whether a key exists, never what it is." />
          <CardBody>
            <KeyRow name="No keys required" configured detail="Kalshi shadow mode reads public market data, and Kraken paper trading needs no account. Everything works with nothing below set." />
            <KeyRow name="Kalshi demo exchange key" configured={data.keys.kalshi_demo} detail={data.kalshi.demo_error ?? "Optional. Enables demo mode: real orders on Kalshi's demo exchange with mock funds. Set KALSHI_DEMO_API_KEY_ID and KALSHI_DEMO_PRIVATE_KEY_PATH in .env, then restart."} />
            <KeyRow name="Anthropic API key" configured={data.keys.anthropic} detail="Optional. Only used if you turn on LLM sentiment tags for headlines below. Set ANTHROPIC_API_KEY in .env." />
            <div className="mt-2 rounded-md border border-line bg-surface-2 px-3 py-2 text-sm leading-relaxed text-ink-2">
              <b className="text-ink">Kraken keys are refused.</b> The app will not start if a Kraken API key or secret is present, and production Kalshi credentials are not accepted anywhere. There is no live-trading mode to switch on.
            </div>
          </CardBody>
        </Card>

        <Card fold="settings-model">
          <CardHeader title="Kalshi mode and model" hint="Which probability model the engine trades on, and whether Kalshi orders are only simulated here (shadow) or also sent to Kalshi's separate demo exchange with mock funds." />
          <CardBody>
            <Row label="Execution mode" hint="Shadow: simulated fills against the real production order book (recommended; real liquidity). Demo: real orders on Kalshi's demo exchange, whose markets and liquidity are synthetic. Needs a demo key.">
              <Segmented label="Kalshi mode" value={app.kalshi.mode} options={[{ value: "shadow", label: "Shadow" }, { value: "demo", label: data.kalshi.demo_available ? "Demo" : "Demo (needs key)" }]} onChange={(v) => save.mutate({ section: "app", patch: { kalshi: { mode: v } } })} />
              <div className="mt-1 text-xs text-ink-3">in effect: {data.kalshi.mode}</div>
            </Row>
            <NumberSetting label="Kalshi paper bankroll" hint="Simulated starting capital for Kalshi. Kelly sizing is a fraction of the cash left from this." value={app.kalshi.bankroll_usd} section="app" path={["kalshi", "bankroll_usd"]} prefix="$" />
            <Row label="Default pricing model" hint="Used for trading decisions and the ladder unless a strategy overrides it. Lognormal is Black–Scholes; Student-t has fatter tails; market mid is the do-nothing baseline.">
              <Segmented label="Model" value={app.pricing.model} options={[{ value: "lognormal", label: "Lognormal" }, { value: "student_t", label: "Student-t" }, { value: "market", label: "Market" }]} onChange={(v) => save.mutate({ section: "app", patch: { pricing: { model: v } } })} />
            </Row>
            <NumberSetting label="Student-t degrees of freedom ν" hint="Lower means fatter tails. Must be above 2 so the variance exists; 4 is a common choice for crypto returns." value={app.pricing.student_t_nu} section="app" path={["pricing", "student_t_nu"]} />
            <NumberSetting label="Risk-free rate r" hint="Annualized. Over hours it is negligible, so 0 is the default." value={app.pricing.r} section="app" path={["pricing", "r"]} />
            <Row label="Trimmed-mean adjustment" hint="Some contract terms drop the top and bottom 20% of the 60 values before averaging. When on, the model shaves a little more variance off the final window. An approximation; off by default.">
              <Switch checked={app.pricing.trimmed_mean_adjustment} onChange={(v) => save.mutate({ section: "app", patch: { pricing: { trimmed_mean_adjustment: v } } })} label="Trimmed-mean adjustment" />
            </Row>
          </CardBody>
        </Card>

        <Card fold="settings-vol">
          <CardHeader title="Volatility" hint="Volatility (σ) is how jumpy the price is. The engine mixes two estimates: what options traders expect (implied) and what the price has actually been doing (realized). Close to expiry it trusts the recent, realized number more." />
          <CardBody>
            <Row label={`Weight on implied vol (DVOL): ${pct(w, 0)}`} hint="Weight given to Deribit's implied-vol index when expiry is far away. The rest goes to realized vol.">
              <Slider label="Implied weight" value={w} min={0} max={1} step={0.05} onChange={(v) => save.mutate({ section: "app", patch: { vol: { implied_weight: v } } })} />
              <div className="mt-1 flex justify-between text-xs text-ink-3">
                <span>all realized</span>
                <span>all DVOL</span>
              </div>
            </Row>
            <NumberSetting label="Full implied weight at" hint="At this time to expiry or longer, implied vol gets its full weight. Closer to expiry the weight shrinks in proportion (at a quarter of this horizon, a quarter of the weight)." value={app.vol.implied_full_weight_tau_hours} section="app" path={["vol", "implied_full_weight_tau_hours"]} suffix="hours" />
            <Row label="Realized-vol mix" hint="How the four realized estimators are combined (weights are normalized). EWMA reacts fastest; Parkinson and Garman–Klass use each bar's high–low range and are steadier.">
              <div className="num space-y-0.5 text-sm text-ink-2">
                {Object.entries(app.vol.realized_weights).map(([k, v]) => (
                  <div key={k} className="flex justify-between">
                    <span>{k.replace(/_/g, " ")}</span>
                    <span className="text-ink">{pct(v / realizedTotal, 0)}</span>
                  </div>
                ))}
              </div>
            </Row>
            <NumberSetting label="EWMA decay λ (1-minute returns)" hint="RiskMetrics-style decay. 0.94 remembers roughly the last 16 minutes." value={app.vol.ewma_lambda} section="app" path={["vol", "ewma_lambda"]} />
            <NumberSetting label="Manual vol override" hint="If set, every model uses exactly this annualized volatility (for example 0.55) and ignores the blend. Leave empty to use the blend." value={app.vol.manual_override} section="app" path={["vol", "manual_override"]} />
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="Risk limits (the safety rules)" hint="Every order is checked against these before it is placed. An order that only reduces risk is always allowed through the loss and size limits, but never past the stale-data check or the emergency stop." />
          <CardBody>
            <NumberSetting label="Max daily loss" hint="When realized plus unrealized P&L for the UTC day falls below minus this, every strategy is paused for the rest of the day." value={risk.max_daily_loss_usd} section="risk" path={["max_daily_loss_usd"]} prefix="$" />
            <NumberSetting label="Kalshi: max position per market" hint="Largest cost basis allowed in any one Kalshi contract." value={risk.kalshi.max_position_per_market_usd} section="risk" path={["kalshi", "max_position_per_market_usd"]} prefix="$" />
            <NumberSetting label="Kalshi: max per event" hint="Largest total cost across ALL contracts on one coin that finish at the same time. Many strikes on the same expiry are really one bet, so they share this limit." value={risk.kalshi.max_exposure_per_event_usd ?? 0} section="risk" path={["kalshi", "max_exposure_per_event_usd"]} prefix="$" />
            <NumberSetting label="Kalshi: max total exposure" hint="Largest total cost basis across all open Kalshi positions." value={risk.kalshi.max_total_exposure_usd} section="risk" path={["kalshi", "max_total_exposure_usd"]} prefix="$" />
            <NumberSetting label="Kraken spot: max position per pair" hint="Largest notional held in one coin on the spot paper account." value={risk.kraken_spot.max_position_per_market_usd} section="risk" path={["kraken_spot", "max_position_per_market_usd"]} prefix="$" />
            <NumberSetting label="Kraken futures: max position per contract" hint="Largest futures notional per contract (long or short)." value={risk.kraken_futures.max_position_per_market_usd} section="risk" path={["kraken_futures", "max_position_per_market_usd"]} prefix="$" />
            <NumberSetting label="Max orders per minute" hint="Protection against a runaway loop." value={risk.max_orders_per_minute} section="risk" path={["max_orders_per_minute"]} />
            <NumberSetting label="Stale-data guard" hint="No order is sent if any input it depends on (spot, vol, order book) is older than this." value={risk.stale_data_seconds} section="risk" path={["stale_data_seconds"]} suffix="seconds" />
            <NumberSetting label="Cooldown: loss that triggers it" hint="A single realized loss at least this large pauses new risk-taking for the cooldown period." value={risk.loss_cooldown_trigger_usd} section="risk" path={["loss_cooldown_trigger_usd"]} prefix="$" />
            <NumberSetting label="Cooldown length" hint="How long new risk is blocked after a triggering loss." value={risk.loss_cooldown_seconds} section="risk" path={["loss_cooldown_seconds"]} suffix="seconds" />
          </CardBody>
        </Card>

        <Card fold="settings-news">
          <CardHeader title="News sources" hint="Each feed was checked when this was built. A feed that fails is skipped; the rest carry on." />
          <CardBody>
            <Row label="News feed" hint="Turn headline collection on or off entirely.">
              <Switch checked={news.enabled} onChange={(v) => save.mutate({ section: "news", patch: { enabled: v } })} label="News feed" />
            </Row>
            {data.news_status.feeds.map((f, i) => (
              <div key={f.name} className="flex items-center justify-between gap-3 border-b border-line/50 py-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-2 text-[0.95rem] text-ink">
                    <Dot level={!f.enabled ? "grey" : f.ok === false ? "red" : f.ok ? "green" : "grey"} />
                    {f.name}
                  </div>
                  <div className="truncate text-xs text-ink-3">{f.ok === false ? `failing: ${f.error}` : f.url}</div>
                </div>
                <Switch checked={f.enabled} label={`${f.name} feed`} onChange={(v) => save.mutate({ section: "news", patch: { feeds: news.feeds.map((x, j) => (j === i ? { ...x, enabled: v } : x)) } })} />
              </div>
            ))}
            <Row label="LLM sentiment tags" hint={`Optional. Sends headline text only (never article bodies) to Claude (${news.sentiment.model}) to tag each as bullish, bearish or neutral. Needs ANTHROPIC_API_KEY. Uses paid API calls.`} error={data.news_status.sentiment.enabled && data.news_status.sentiment.error ? data.news_status.sentiment.error : undefined}>
              <Switch checked={news.sentiment.enabled} onChange={(v) => save.mutate({ section: "news", patch: { sentiment: { enabled: v } } })} label="LLM sentiment tags" />
            </Row>
          </CardBody>
        </Card>

        <Card fold="settings-reset">
          <CardHeader title="Start a practice account over" hint="Resets a practice account to its starting balance. The model's scorecard (checkpoints and results) is kept, because it measures the model, not your trading." />
          <CardBody className="space-y-4">
            <div className="text-sm leading-relaxed text-ink-2">
              Kraken paper engine: <b className="text-ink">{data.kraken.engine === "simulator" ? "built-in simulator" : `kraken-cli ${data.kraken.version?.replace("kraken ", "") ?? ""}`}</b>, workspace “{data.kraken.workspace}”. Starting balances come from config/app.yaml.
            </div>
            <div className="flex flex-wrap gap-2">
              <ResetButton which="kalshi" label="Reset Kalshi paper book" detail="Deletes all would-be Kalshi positions, fills and resting orders, and restores the full bankroll. The decision log and calibration history are kept." />
              <ResetButton which="spot" label="Reset Kraken spot paper" detail="Starts the spot paper workspace over with its starting capital. Open paper orders are dropped." />
              <ResetButton which="futures" label="Reset Kraken futures paper" detail="Clears futures paper positions, orders and fills and restores the starting collateral." />
            </div>
            <div className="border-t border-line pt-3 text-sm text-ink-2">
              Tracked Kalshi series:{" "}
              {Object.entries(data.kalshi_series).map(([ticker, s]) => (
                <Badge key={ticker} tone="outline" className="mr-1 mb-1" title={`${s.title} · ${s.frequency} · fees: ${s.fee_type} × ${s.fee_multiplier}`}>
                  {ticker}
                </Badge>
              ))}
            </div>
          </CardBody>
        </Card>
      </div>
    </div>
  );
}
