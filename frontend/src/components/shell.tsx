/** App shell: top bar (paper badge, health, engine toggle, kill switch), navigation, ⌘K palette. */
import { useMutation, useQuery } from "@tanstack/react-query";
import { Command } from "cmdk";
import { Activity, BookOpenText, CandlestickChart, FlaskConical, Gauge, LayoutDashboard, type LucideIcon, Moon, Newspaper, OctagonX, Play, Power, ScrollText, Search, Settings, ShieldAlert, SlidersHorizontal, Square, Sun, Target } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { NavLink, useLocation, useNavigate } from "react-router";
import { type EventRow, type StrategyView, type VenueHealth, api } from "@/lib/api";
import { num, timeAgo } from "@/lib/format";
import { queryClient, useAppState, useHealth, useLive, useNow, useSpot, useTheme } from "@/lib/live";
import { cn } from "@/lib/utils";
import { Badge, Button, Dialog, Dot, ErrorNote, Tip } from "./ui";

export const PAGES: { path: string; label: string; short: string; icon: LucideIcon; hint: string }[] = [
  { path: "/", label: "Overview", short: "Overview", icon: LayoutDashboard, hint: "Equity, positions, strategies, latest trades" },
  { path: "/kalshi", label: "Kalshi Desk", short: "Kalshi", icon: Target, hint: "Strike ladder: model vs market" },
  { path: "/kraken", label: "Kraken Desk", short: "Kraken", icon: CandlestickChart, hint: "Paper balances, replicator, delta hedge" },
  { path: "/lab", label: "Black–Scholes Lab", short: "Lab", icon: FlaskConical, hint: "Sliders, Greeks, PDE terms" },
  { path: "/calibration", label: "Calibration & Results", short: "Results", icon: Gauge, hint: "Is the model any good?" },
  { path: "/strategies", label: "Strategies", short: "Strategies", icon: SlidersHorizontal, hint: "Create, edit, start, stop" },
  { path: "/news", label: "News", short: "News", icon: Newspaper, hint: "Headlines with coin tags" },
  { path: "/log", label: "Decision Log", short: "Log", icon: ScrollText, hint: "Why every trade happened" },
  { path: "/settings", label: "Settings", short: "Settings", icon: Settings, hint: "Keys, risk limits, vol, model" },
];

function invalidateAll() {
  void queryClient.invalidateQueries();
}

// ------------------------------------------------------------------ top bar pieces

export function PaperBadge() {
  return (
    <Tip text="Simulated money only. This app has no code path that can place a real-money order, and no control that could turn one on.">
      <span data-testid="paper-badge" className="inline-flex cursor-default items-center gap-1 rounded border border-warning/60 bg-warning-bg px-2 py-1 text-[11px] font-bold tracking-widest text-warning">
        <ShieldAlert size={13} aria-hidden />
        PAPER MODE
      </span>
    </Tip>
  );
}

const LEVEL_WORD = { green: "healthy", amber: "delayed", red: "down" } as const;

function HealthDots() {
  const health = useHealth();
  const now = useNow(1000);
  const connected = useLive((s) => s.connected);
  const venues = Object.entries(health?.venues ?? {}) as [string, VenueHealth][];
  if (!venues.length) return null;
  return (
    <div className="flex items-center gap-2.5" aria-label="Data source health">
      {venues.map(([key, v]) => {
        const age = v.age === null ? null : v.age + Math.max(0, now - (health?.ts ?? now));
        return (
          <Tip
            key={key}
            text={
              <span>
                <b>{v.label}</b>: {LEVEL_WORD[v.status]}
                <br />
                Last update: {age === null ? "never" : age < 60 ? `${age.toFixed(0)} s ago` : timeAgo(now - age, now)}
                <br />
                {v.detail}
              </span>
            }
          >
            <button type="button" className="flex cursor-default items-center gap-1 text-[11px] text-ink-2" aria-label={`${v.label}: ${LEVEL_WORD[v.status]}`}>
              <Dot level={v.status} />
              <span className="hidden xl:inline">{v.label.split(" ")[0]}</span>
            </button>
          </Tip>
        );
      })}
      {!connected ? (
        <Tip text="The live connection to the engine dropped. Reconnecting; numbers refresh by polling meanwhile.">
          <Badge tone="warn">reconnecting</Badge>
        </Tip>
      ) : null}
    </div>
  );
}

function Ticker({ asset }: { asset: string }) {
  const price = useSpot(asset);
  return (
    <Tip text={`${asset} spot proxy: the median of Kraken, Coinbase, Bitstamp and Gemini. Kalshi settles on the CF Benchmarks index, which this approximates.`}>
      <span className="num hidden cursor-default items-baseline gap-1 text-xs text-ink-2 md:inline-flex">
        {asset}
        <span className="text-sm font-semibold text-ink">{price === null ? "—" : `$${num(price, asset === "BTC" ? 0 : 2)}`}</span>
      </span>
    </Tip>
  );
}

function EngineToggle() {
  const health = useHealth();
  const running = health?.engine.running ?? false;
  const killed = health?.engine.kill_switch.engaged ?? false;
  const toggle = useMutation({ mutationFn: () => api.post(running ? "/engine/stop" : "/engine/start"), onSettled: invalidateAll });
  return (
    <Tip text={killed ? "The kill switch is engaged. Re-arm it before starting the engine." : running ? "The engine is evaluating strategies. Stop it to keep the app open with nothing trading. Data and model checkpoints keep recording." : "Nothing is trading. Start the engine to let running strategies place paper orders."}>
      <span>
        <Button data-testid="engine-toggle" variant={running ? "success" : "outline"} size="sm" disabled={killed || toggle.isPending} onClick={() => toggle.mutate()} aria-pressed={running}>
          {running ? <Square size={12} aria-hidden /> : <Play size={12} aria-hidden />}
          <span className="hidden sm:inline">{running ? "Engine running" : "Start engine"}</span>
          <span className="sm:hidden">{running ? "On" : "Off"}</span>
        </Button>
      </span>
    </Tip>
  );
}

function KillSwitch() {
  const health = useHealth();
  const killed = health?.engine.kill_switch.engaged ?? false;
  const [open, setOpen] = useState(false);
  const kill = useMutation({ mutationFn: () => api.post("/kill", { reason: "manual (dashboard)" }), onSuccess: () => setOpen(false), onSettled: invalidateAll });
  const rearm = useMutation({ mutationFn: () => api.post("/kill/rearm"), onSuccess: () => setOpen(false), onSettled: invalidateAll });
  return (
    <>
      <Tip text={killed ? "Kill switch is ENGAGED: nothing can trade. Click to re-arm." : "Kill switch: cancel every paper order, stop every strategy, and block trading until you re-arm it."}>
        <span>
          <Button data-testid="kill-switch" variant={killed ? "outline" : "danger"} size="sm" onClick={() => setOpen(true)} className={killed ? "border-critical text-critical" : ""}>
            <OctagonX size={13} aria-hidden />
            {killed ? "KILLED · re-arm" : "Kill"}
          </Button>
        </span>
      </Tip>
      <Dialog
        open={open}
        onOpenChange={setOpen}
        title={killed ? "Re-arm the kill switch?" : "Engage the kill switch?"}
        description={
          killed
            ? `Engaged ${health?.engine.kill_switch.ts ? timeAgo(health.engine.kill_switch.ts) : ""}${health?.engine.kill_switch.reason ? ` (${health.engine.kill_switch.reason})` : ""}. Re-arming allows trading again, but strategies stay stopped until you start them.`
            : "This cancels all resting paper and demo orders, stops every strategy, and blocks all trading until you re-arm it. Open positions are kept."
        }
      >
        <ErrorNote error={kill.error ?? rearm.error} />
        <div className="mt-3 flex justify-end gap-2">
          <Button onClick={() => setOpen(false)}>Cancel</Button>
          {killed ? (
            <Button variant="default" disabled={rearm.isPending} onClick={() => rearm.mutate()}>
              <Power size={14} aria-hidden /> Re-arm
            </Button>
          ) : (
            <Button data-testid="kill-confirm" variant="danger" disabled={kill.isPending} onClick={() => kill.mutate()}>
              <OctagonX size={14} aria-hidden /> Kill everything
            </Button>
          )}
        </div>
      </Dialog>
    </>
  );
}

// ------------------------------------------------------------------ command palette

function CommandPalette({ open, setOpen }: { open: boolean; setOpen: (v: boolean) => void }) {
  const navigate = useNavigate();
  const { data: state } = useAppState();
  const { data: events } = useQuery({ queryKey: ["kalshi-events"], queryFn: () => api.get<{ events: EventRow[] }>("/kalshi/events"), enabled: open });
  const strategies: StrategyView[] = state?.strategies ?? [];
  const running = state?.health.engine.running ?? false;
  const go = (path: string) => {
    setOpen(false);
    void navigate(path);
  };
  const act = (path: string) => {
    setOpen(false);
    void api.post(path).finally(invalidateAll);
  };
  const item = "flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-sm text-ink data-[selected=true]:bg-surface-3";
  const group = "[&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1 [&_[cmdk-group-heading]]:text-[11px] [&_[cmdk-group-heading]]:font-semibold [&_[cmdk-group-heading]]:uppercase [&_[cmdk-group-heading]]:tracking-wider [&_[cmdk-group-heading]]:text-ink-3";
  return (
    <Command.Dialog
      open={open}
      onOpenChange={setOpen}
      label="Command palette"
      overlayClassName="fixed inset-0 z-40 bg-black/60"
      contentClassName="fixed left-1/2 top-[12vh] z-50 w-[calc(100vw-1.5rem)] max-w-xl -translate-x-1/2 overflow-hidden rounded-lg border border-line-strong bg-surface shadow-2xl"
    >
      <div className="flex items-center gap-2 border-b border-line px-3">
        <Search size={15} className="text-ink-3" aria-hidden />
        <Command.Input autoFocus placeholder="Jump to a page, start or stop a strategy, find a market…" className="h-11 w-full bg-transparent text-sm text-ink outline-none placeholder:text-ink-3" />
      </div>
      <Command.List className="max-h-[55vh] overflow-y-auto p-1.5">
        <Command.Empty className="px-3 py-6 text-center text-sm text-ink-2">Nothing matches. Try a page name, a strategy, or “BTC”.</Command.Empty>
        <Command.Group heading="Go to" className={group}>
          {PAGES.map((p) => (
            <Command.Item key={p.path} value={`go ${p.label} ${p.hint}`} onSelect={() => go(p.path)} className={item}>
              <p.icon size={15} className="text-ink-3" aria-hidden />
              {p.label}
              <span className="ml-auto text-xs text-ink-3">{p.hint}</span>
            </Command.Item>
          ))}
        </Command.Group>
        <Command.Group heading="Engine" className={group}>
          <Command.Item value={running ? "stop engine" : "start engine"} onSelect={() => act(running ? "/engine/stop" : "/engine/start")} className={item}>
            {running ? <Square size={15} className="text-ink-3" aria-hidden /> : <Play size={15} className="text-ink-3" aria-hidden />}
            {running ? "Stop the engine" : "Start the engine"}
          </Command.Item>
        </Command.Group>
        <Command.Group heading="Strategies" className={group}>
          {strategies.map((s) =>
            s.status === "running" ? (
              <Command.Item key={`${s.id}-pause`} value={`pause stop strategy ${s.name} ${s.id}`} onSelect={() => act(`/strategies/${s.id}/pause`)} className={item}>
                <Square size={15} className="text-ink-3" aria-hidden /> Pause “{s.name}”
              </Command.Item>
            ) : (
              <Command.Item key={`${s.id}-start`} value={`start strategy ${s.name} ${s.id}`} onSelect={() => act(`/strategies/${s.id}/start`)} className={item}>
                <Play size={15} className="text-ink-3" aria-hidden /> Start “{s.name}”
              </Command.Item>
            ),
          )}
        </Command.Group>
        <Command.Group heading="Markets" className={group}>
          {(events?.events ?? []).map((e) => (
            <Command.Item key={e.event_ticker} value={`market ${e.label} ${e.event_ticker} ${e.asset}`} onSelect={() => go(`/kalshi?event=${e.event_ticker}`)} className={item}>
              <Target size={15} className="text-ink-3" aria-hidden />
              {e.label}
              <span className="num ml-auto text-xs text-ink-3">{e.event_ticker}</span>
            </Command.Item>
          ))}
          {(state?.positions ?? []).map((p) => (
            <Command.Item key={`pos-${p.id}`} value={`position ${p.symbol} ${p.asset}`} onSelect={() => go(`/kalshi?event=${p.event}`)} className={item}>
              <BookOpenText size={15} className="text-ink-3" aria-hidden />
              Position: {p.qty} {p.side.toUpperCase()} {p.symbol}
            </Command.Item>
          ))}
        </Command.Group>
      </Command.List>
    </Command.Dialog>
  );
}

// ------------------------------------------------------------------ layout

export function Shell({ children }: { children: ReactNode }) {
  const [theme, toggleTheme] = useTheme();
  const [palette, setPalette] = useState(false);
  const health = useHealth();
  const location = useLocation();
  const killed = health?.engine.kill_switch.engaged ?? false;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPalette((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    const page = PAGES.find((p) => p.path === location.pathname);
    document.title = `${page ? page.label : "CryptoSchole"} · CryptoSchole (paper)`;
  }, [location.pathname]);

  return (
    <div className="flex h-full flex-col">
      <header className="z-30 flex h-12 shrink-0 items-center gap-2 border-b border-line bg-surface px-2.5 sm:gap-3 sm:px-3">
        <NavLink to="/" className="flex shrink-0 items-center gap-2" aria-label="CryptoSchole home">
          <img src="/cryptoschole.svg" alt="" className="h-6 w-6" />
          <span className="hidden text-sm font-semibold tracking-tight text-ink lg:inline">CryptoSchole</span>
        </NavLink>
        <PaperBadge />
        <div className="hidden items-center gap-3 md:flex">
          <Ticker asset="BTC" />
          <Ticker asset="ETH" />
        </div>
        <div className="ml-auto flex items-center gap-1.5 sm:gap-2.5">
          <div className="hidden sm:block">
            <HealthDots />
          </div>
          <Tip text="Command palette: jump to a page, start or stop a strategy, find a market. Shortcut: ⌘K or Ctrl+K.">
            <Button variant="outline" size="sm" onClick={() => setPalette(true)} aria-label="Open command palette" data-testid="palette-button">
              <Search size={13} aria-hidden />
              <kbd className="hidden font-sans text-[11px] text-ink-3 sm:inline">⌘K</kbd>
            </Button>
          </Tip>
          <EngineToggle />
          <KillSwitch />
          <Tip text={theme === "dark" ? "Switch to the light theme" : "Switch to the dark theme"}>
            <Button variant="ghost" size="icon" onClick={toggleTheme} aria-label="Toggle light or dark theme">
              {theme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
            </Button>
          </Tip>
        </div>
      </header>

      {killed ? (
        <div role="alert" className="flex shrink-0 items-center justify-center gap-2 border-b border-critical/50 bg-critical/15 px-3 py-1.5 text-xs font-medium text-ink">
          <OctagonX size={14} aria-hidden className="text-critical" />
          Kill switch engaged{health?.engine.kill_switch.reason ? ` (${health.engine.kill_switch.reason})` : ""}. Nothing will trade until you re-arm it.
        </div>
      ) : null}
      {health && Object.keys(health.config_errors).length ? (
        <div role="alert" className="shrink-0 border-b border-warning/50 bg-warning-bg px-3 py-1.5 text-xs text-ink">
          ⚠ A config file has an error and its defaults are in use: {Object.keys(health.config_errors).join(", ")}. See Settings.
        </div>
      ) : null}

      <div className="flex min-h-0 flex-1">
        <nav aria-label="Pages" className="hidden w-44 shrink-0 flex-col gap-0.5 overflow-y-auto border-r border-line bg-surface p-2 md:flex">
          {PAGES.map((p) => (
            <NavLink
              key={p.path}
              to={p.path}
              end={p.path === "/"}
              className={({ isActive }) => cn("flex items-center gap-2 rounded-md px-2.5 py-1.5 text-[13px]", isActive ? "bg-surface-3 font-semibold text-ink" : "text-ink-2 hover:bg-surface-2 hover:text-ink")}
            >
              <p.icon size={15} aria-hidden />
              {p.label}
            </NavLink>
          ))}
          <div className="mt-auto flex items-center gap-1.5 px-2.5 pt-3 text-[11px] text-ink-3">
            <Activity size={12} aria-hidden />v{health?.version ?? "…"} · {health?.engine.kraken_engine ?? ""}
          </div>
        </nav>
        <main id="main" className="min-w-0 flex-1 overflow-y-auto p-2.5 pb-20 sm:p-4 md:pb-4">
          <div className="mb-2 sm:hidden">
            <HealthDots />
          </div>
          {children}
        </main>
      </div>

      <nav aria-label="Pages" className="fixed inset-x-0 bottom-0 z-30 flex overflow-x-auto border-t border-line bg-surface pb-[env(safe-area-inset-bottom)] md:hidden">
        {PAGES.map((p) => (
          <NavLink
            key={p.path}
            to={p.path}
            end={p.path === "/"}
            className={({ isActive }) => cn("flex min-w-[4.4rem] flex-1 flex-col items-center gap-0.5 px-1 py-1.5 text-[10px]", isActive ? "font-semibold text-ink" : "text-ink-3")}
          >
            <p.icon size={18} aria-hidden />
            {p.short}
          </NavLink>
        ))}
      </nav>

      <CommandPalette open={palette} setOpen={setPalette} />
    </div>
  );
}
