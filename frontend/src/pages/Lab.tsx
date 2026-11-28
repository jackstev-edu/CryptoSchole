import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { ChartTip, axisProps, useChartTheme } from "@/components/charts";
import { Card, CardBody, CardHeader, Hint, Legend, Metric, More, PageTitle, Segmented, Slider, Switch } from "@/components/ui";
import { type LabLive, api } from "@/lib/api";
import { type OptionKind, binary, greeks, linspace, pdeTerms, price, probAboveAveraged } from "@/lib/bs";
import { cents, num, pct, sci, usd } from "@/lib/format";
import { cn } from "@/lib/utils";

const YEAR_H = 365 * 24;

function Control({ label, hint, value, display, min, max, step, onChange, disabled }: { label: string; hint: string; value: number; display: string; min: number; max: number; step: number; onChange: (v: number) => void; disabled?: boolean }) {
  return (
    <div className={cn(disabled && "pointer-events-none opacity-60")}>
      <div className="mb-1 flex items-center justify-between text-sm">
        <span className="flex items-center gap-1 font-medium text-ink">
          {label} <Hint text={hint} />
        </span>
        <span className="num font-semibold text-ink">{display}</span>
      </div>
      <Slider label={label} value={value} min={min} max={max} step={step} onChange={onChange} />
    </div>
  );
}

function Caption({ children }: { children: React.ReactNode }) {
  return <p className="mt-2 text-sm leading-relaxed text-ink-2">{children}</p>;
}

export default function Lab() {
  const theme = useChartTheme();
  const [asset, setAsset] = useState<"BTC" | "ETH">("BTC");
  const [live, setLive] = useState(false);
  const [kind, setKind] = useState<OptionKind>("call");
  const [S, setS] = useState(59000);
  const [K, setK] = useState(59000);
  const [sigma, setSigma] = useState(0.55);
  const [hours, setHours] = useState(24);
  const [r, setR] = useState(0);

  const liveQuery = useQuery({ queryKey: ["lab-live", asset], queryFn: () => api.get<LabLive>(`/lab/live?asset=${asset}`), enabled: live, refetchInterval: live ? 2000 : false });
  useEffect(() => {
    const d = liveQuery.data;
    if (!live || !d || d.spot === null) return;
    setS(d.spot);
    setK(d.strike ?? Math.round(d.spot / 100) * 100);
    setSigma(d.sigma);
    setHours(Math.max(d.tau_seconds / 3600, 1 / 60));
    setR(d.r);
  }, [live, liveQuery.data]);

  const tau = hours / YEAR_H;
  const g = greeks(S, K, sigma, tau, r, kind);
  const b = binary(S, K, sigma, tau, r);
  const pde = pdeTerms(S, K, sigma, tau, r, kind);
  const pAvg = hours * 3600 >= 60 ? probAboveAveraged(S, K, sigma, hours * 3600, 60) : null;
  const sMax = asset === "BTC" ? 120000 : 6000;
  const sStep = asset === "BTC" ? 10 : 0.5;

  const curve = useMemo(() => {
    const width = Math.max(4 * S * sigma * Math.sqrt(Math.max(tau, 1e-9)), S * 0.004);
    const lo = Math.max(K - width, S * 0.2, 1);
    const hi = K + width;
    return linspace(lo, hi, 121).map((s) => ({
      s,
      value: price(s, K, sigma, tau, r, kind),
      payoff: kind === "call" ? Math.max(s - K, 0) : Math.max(K - s, 0),
      binary: binary(s, K, sigma, tau, r).price,
      delta: Math.abs(greeks(s, K, sigma, tau, r, kind).delta),
      step: s > K ? 1 : 0,
    }));
  }, [S, K, sigma, tau, r, kind]);

  const terms = [
    { key: "θ", label: "time decay", value: pde.theta },
    { key: "rSΔ", label: "carry on the hedge", value: pde.carry },
    { key: "½σ²S²Γ", label: "convexity earnings", value: pde.gammaTerm },
    { key: "−rV", label: "discounting", value: pde.discount },
  ];
  const scale = Math.max(...terms.map((t) => Math.abs(t.value)), 1e-9);
  const sInView = S >= curve[0].s && S <= curve[curve.length - 1].s;

  return (
    <div className="space-y-4">
      <PageTitle title="Black–Scholes Lab" sub="Drag the sliders and watch an option's price change. This is the Black–Scholes formula, live, using the same maths as the engine."
        explain={
          <>
            <p>An <b>option</b> is the right (not the duty) to buy or sell something at a fixed price, the <b>strike</b>, on a set date. A <b>call</b> is the right to buy; a <b>put</b> is the right to sell.</p>
            <p>Black–Scholes says what that right is worth, from five inputs: today's price, the strike, the time left, how jumpy the price is (<b>volatility</b>, σ) and the interest rate.</p>
            <p>The <b>Greeks</b> say how the option's price reacts when one input changes. Delta: the price moves. Gamma: how fast delta itself changes. Vega: volatility changes. Theta: a day passes.</p>
          </>
        }>
        <Segmented label="Asset" value={asset} options={[{ value: "BTC", label: "BTC" }, { value: "ETH", label: "ETH" }]} onChange={(v) => { setAsset(v); if (!live) { const s0 = v === "BTC" ? 59000 : 1650; setS(s0); setK(s0); } }} />
        <label className="flex items-center gap-2 text-sm text-ink-2">
          <Switch checked={live} onChange={setLive} label="Load live inputs" />
          Live inputs
          <Hint text="Fill S, K, σ and τ from the engine: current spot, the nearest strike of the next hourly Kalshi event, the blended vol, and the time to that expiry. The sliders are locked while this is on." />
        </label>
      </PageTitle>

      <div className="grid items-start gap-4 lg:grid-cols-3">
        <Card>
          <CardHeader title="Inputs" action={<Segmented label="Option type" value={kind} options={[{ value: "call", label: "Call" }, { value: "put", label: "Put" }]} onChange={setKind} />} />
          <CardBody className="space-y-4">
            <Control disabled={live} label="Spot S" hint="Current price of the coin." value={S} display={`$${num(S, asset === "BTC" ? 0 : 2)}`} min={asset === "BTC" ? 20000 : 500} max={sMax} step={sStep} onChange={setS} />
            <Control disabled={live} label="Strike K" hint="The price the option (or binary) is struck at." value={K} display={`$${num(K, asset === "BTC" ? 0 : 2)}`} min={asset === "BTC" ? 20000 : 500} max={sMax} step={sStep} onChange={setK} />
            <Control disabled={live} label="Volatility σ" hint="Annualized standard deviation of log returns. 0.55 means the coin typically moves about 55% in a year, or 55%/√365 ≈ 2.9% in a day." value={sigma} display={pct(sigma, 1)} min={0.05} max={2} step={0.005} onChange={setSigma} />
            <Control disabled={live} label="Time to expiry τ" hint="How long until the option expires. The formulas use years; this slider is in hours." value={hours} display={hours < 1 ? `${(hours * 60).toFixed(0)} min` : hours < 48 ? `${hours.toFixed(1)} h` : `${(hours / 24).toFixed(1)} d`} min={0.05} max={24 * 30} step={0.05} onChange={setHours} />
            <Control disabled={live} label="Rate r" hint="Risk-free interest rate. Over hours it barely matters, which is why the engine defaults to 0." value={r} display={pct(r, 1)} min={0} max={0.15} step={0.005} onChange={setR} />
            {live ? <div className="text-xs text-ink-3">Live from the engine{liveQuery.data?.event ? ` · strike from ${liveQuery.data.event}` : ""}. Turn the switch off to move the sliders.</div> : null}
          </CardBody>
        </Card>

        <Card className="lg:col-span-2">
          <CardHeader title={`Vanilla ${kind}: price and Greeks`} hint="A plain (vanilla) call pays the amount by which the final price is above the strike, or nothing. A put pays the amount by which it is below. The chart shows the option's value today across a range of prices." />
          <CardBody>
            <div className="grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-3">
              <Metric label="Price V" hint="Black–Scholes value of the option today.">{usd(g.price)}</Metric>
              <Metric label="Delta Δ" hint="∂V/∂S: how many dollars the option gains per $1 rise in the coin. Also the number of coins that hedges one option.">{g.delta.toFixed(4)}</Metric>
              <Metric label="Gamma Γ" hint="∂²V/∂S²: how fast delta changes as the coin moves. High gamma means the hedge needs frequent adjustment.">{sci(g.gamma)}</Metric>
              <Metric label="Vega" hint="∂V/∂σ: dollars gained if volatility rises by one full point (1.00). Divide by 100 for a 1-vol-point move.">{usd(g.vega / 100)} <span className="text-sm font-normal text-ink-3">/ vol pt</span></Metric>
              <Metric label="Theta θ" hint="∂V/∂t: dollars the option loses per day from time passing, all else equal.">{usd(g.theta / 365)} <span className="text-sm font-normal text-ink-3">/ day</span></Metric>
              <Metric label="Rho ρ" hint="∂V/∂r: sensitivity to the interest rate, per 1.00 change in r.">{sci(g.rho)}</Metric>
            </div>
            <div className="mt-3 mb-1">
              <Legend items={[{ label: "Value today", color: theme.s1 }, { label: "Payoff at expiry", color: theme.neutral, shape: "dash" }, { label: "Spot", color: theme.s2, shape: "dash" }]} />
            </div>
            <div className="h-56">
              <ResponsiveContainer>
                <LineChart data={curve} margin={{ top: 6, right: 10, bottom: 0, left: 0 }}>
                  <CartesianGrid stroke={theme.grid} vertical={false} />
                  <XAxis dataKey="s" type="number" domain={["dataMin", "dataMax"]} tickFormatter={(v: number) => `$${num(v, 0)}`} {...axisProps(theme)} minTickGap={50} />
                  <YAxis width={76} tickFormatter={(v: number) => `$${num(v, 0)}`} {...axisProps(theme)} />
                  {sInView ? <ReferenceLine x={S} stroke={theme.s2} strokeDasharray="4 4" /> : null}
                  <Tooltip content={<ChartTip title={(l) => `S = $${num(Number(l), 2)}`} format={(v) => usd(v)} />} />
                  <Line dataKey="payoff" name="Payoff at expiry" stroke={theme.neutral} strokeWidth={1.5} strokeDasharray="5 4" dot={false} isAnimationActive={false} />
                  <Line dataKey="value" name="Value today" stroke={theme.s1} strokeWidth={2} dot={false} isAnimationActive={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
            <Caption>The dashed line is what the option pays on its last day. The solid line is what it is worth today: the same shape with the corner smoothed off, because the price still has time to move.</Caption>
            <More label="the engineering view" className="mt-3">
              <Caption>
                <b className="text-ink">For a controls engineer:</b> the dashed line is the boundary condition at expiry; the solid line is that kinked payoff diffused backward in time, exactly like a temperature profile smoothing out under the heat equation. σ²τ plays the role of diffusivity × time, so more volatility or more time both round the kink further. Delta is the slope of the solid line at the spot marker, and gamma is its curvature.
              </Caption>
            </More>
          </CardBody>
        </Card>
      </div>

      <div className="grid items-start gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader title="Binary vs vanilla: all-or-nothing bets" hint="A binary pays a flat $1 if the price finishes above the strike and nothing otherwise, so its value is simply the chance of that happening. Kalshi's contracts are binaries." />
          <CardBody>
            <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4">
              <Metric label="Binary price" hint="e^(−rτ)·N(d₂): the discounted probability that the coin finishes above K. This is what a Kalshi YES contract should cost before fees.">{cents(b.price)}</Metric>
              <Metric label="With 60 s averaging" hint="Kalshi settles on the average of the last 60 seconds, which removes a little variance: σ²(τ − 40 s) instead of σ²τ. The difference matters in the final minutes.">{pAvg === null ? "—" : cents(pAvg)}</Metric>
              <Metric label="Binary delta" hint="e^(−rτ)·φ(d₂)/(Sσ√τ): dollars per $1 move in the coin, per contract. It spikes near the strike as expiry approaches.">{sci(b.delta)}</Metric>
              <Metric label="Binary vega" hint="Change in the binary's price per 1.00 of vol. Negative above the strike: more vol makes a likely payout less certain.">{sci(b.vega)}</Metric>
            </div>
            <div className="mt-3 mb-1">
              <Legend items={[{ label: "Binary price = N(d₂)", color: theme.s1 }, { label: `|Vanilla delta| = N(${kind === "call" ? "" : "−"}d₁)`, color: theme.s3 }, { label: "Binary payoff at expiry", color: theme.neutral, shape: "dash" }]} />
            </div>
            <div className="h-52">
              <ResponsiveContainer>
                <LineChart data={curve} margin={{ top: 6, right: 10, bottom: 0, left: 0 }}>
                  <CartesianGrid stroke={theme.grid} vertical={false} />
                  <XAxis dataKey="s" type="number" domain={["dataMin", "dataMax"]} tickFormatter={(v: number) => `$${num(v, 0)}`} {...axisProps(theme)} minTickGap={50} />
                  <YAxis width={59} domain={[0, 1]} ticks={[0, 0.25, 0.5, 0.75, 1]} tickFormatter={(v: number) => pct(v, 0)} {...axisProps(theme)} />
                  {sInView ? <ReferenceLine x={S} stroke={theme.s2} strokeDasharray="4 4" /> : null}
                  <Tooltip content={<ChartTip title={(l) => `S = $${num(Number(l), 2)}`} format={(v) => pct(v, 1)} />} />
                  <Line dataKey="step" name="Binary payoff" type="stepAfter" stroke={theme.neutral} strokeWidth={1.5} strokeDasharray="5 4" dot={false} isAnimationActive={false} />
                  <Line dataKey="delta" name="|Vanilla delta|" stroke={theme.s3} strokeWidth={2} dot={false} isAnimationActive={false} />
                  <Line dataKey="binary" name="Binary price" stroke={theme.s1} strokeWidth={2} dot={false} isAnimationActive={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
            <Caption>An all-or-nothing bet is worth the chance that it pays. Far below the strike that is near 0%, far above it is near 100%, and it climbs fastest right at the strike.</Caption>
            <More label="how this links to delta" className="mt-3">
              <Caption>
                The binary's price is a smoothed step: it <i>is</i> a probability, N(d₂). The vanilla call's delta, N(d₁), is the same kind of S-curve shifted slightly, because a call is a stack of binaries at every strike above K. As τ → 0 both collapse onto the step, and the binary's delta turns into a spike at K, which is why the engine clamps Greeks near expiry and why hedging a short-dated binary is expensive.
              </Caption>
            </More>
          </CardBody>
        </Card>

        <Card fold="lab-pde">
          <CardHeader title="The Black–Scholes equation, term by term" hint="The formula comes from an equation whose four parts must always add up to zero: θ + rSΔ + ½σ²S²Γ − rV = 0. Move the sliders and watch them still balance." />
          <CardBody>
            <div className="space-y-2">
              {terms.map((t) => (
                <div key={t.key} className="grid grid-cols-[9.5rem_1fr_6.5rem] items-center gap-2 text-sm">
                  <span className="truncate text-ink-2">
                    <span className="num font-semibold text-ink">{t.key}</span> {t.label}
                  </span>
                  <span className="relative h-3.5 rounded-sm bg-surface-3">
                    <span className="absolute left-1/2 top-0 h-full w-px bg-line-strong" />
                    <span className={cn("absolute top-0 h-full rounded-sm", t.value >= 0 ? "bg-up" : "bg-down")} style={{ width: `${(Math.abs(t.value) / scale) * 50}%`, left: t.value >= 0 ? "50%" : `${50 - (Math.abs(t.value) / scale) * 50}%` }} />
                  </span>
                  <span className="num text-right text-ink">
                    {t.value === 0 ? "" : t.value > 0 ? "▲ " : "▼ "}
                    {usd(Math.abs(t.value), 0)}/yr
                  </span>
                </div>
              ))}
            </div>
            <div className="num mt-3 flex items-center justify-between border-t border-line pt-2 text-sm">
              <span className="text-ink-2">Sum (should be ≈ 0)</span>
              <span data-testid="pde-residual" className="font-semibold text-ink">{Math.abs(pde.residual) < 0.005 ? "$0.00" : usd(pde.residual, 4)}/yr</span>
            </div>
            <Caption>
              Read it as a power balance on a delta-hedged option. <b className="text-ink">θ</b> is the rate you pay for holding it. <b className="text-ink">½σ²S²Γ</b> is the rate the curvature pays you back if the coin jiggles with variance σ². The two <b className="text-ink">r</b> terms are financing: carry on the Δ coins you hold, and interest on the option's value. In equilibrium they cancel. Set r to 0 and only the first and third remain, equal and opposite: time decay is the price of gamma. The replicator on the Kraken Desk shows the same balance in dollars as it trades.
            </Caption>
          </CardBody>
        </Card>
      </div>
    </div>
  );
}
