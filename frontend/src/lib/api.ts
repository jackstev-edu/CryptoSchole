/** Typed client for the CryptoSchole REST API. Everything is same-origin under /api. */

export type Json = string | number | boolean | null | Json[] | { [key: string]: Json };
export type Dict = Record<string, unknown>;

export class ApiError extends Error {
  status: number;
  fields: { field: string; message: string }[];
  constructor(status: number, message: string, fields: { field: string; message: string }[] = []) {
    super(message);
    this.status = status;
    this.fields = fields;
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    let fields: { field: string; message: string }[] = [];
    try {
      const data = (await response.json()) as { detail?: unknown };
      if (Array.isArray(data.detail)) {
        fields = (data.detail as Dict[]).map((d) => ({
          field: String(d.field ?? (Array.isArray(d.loc) ? (d.loc as unknown[]).slice(1).join(".") : "")),
          message: String(d.message ?? d.msg ?? "invalid"),
        }));
        message = fields.map((f) => (f.field ? `${f.field}: ${f.message}` : f.message)).join("; ");
      } else if (typeof data.detail === "string") {
        message = data.detail;
      }
    } catch {
      /* not JSON */
    }
    throw new ApiError(response.status, message, fields);
  }
  return (await response.json()) as T;
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  post: <T>(path: string, body?: unknown) => request<T>("POST", path, body ?? {}),
  put: <T>(path: string, body: unknown) => request<T>("PUT", path, body),
  del: <T>(path: string) => request<T>("DELETE", path),
};

export function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

// ---------------------------------------------------------------------------- shapes

export type VenueLevel = "green" | "amber" | "red";

export interface VenueHealth {
  label: string;
  status: VenueLevel;
  age: number | null;
  detail: string;
}

export interface EngineSummary {
  running: boolean;
  kill_switch: { engaged: boolean; ts?: number; reason?: string };
  ticks: number;
  last_tick_age: number | null;
  last_error: string | null;
  strategies: Record<string, string>;
  kalshi_mode: string;
  kraken_engine: string;
}

export interface Health {
  status: string;
  version: string;
  paper_only: boolean;
  uptime_seconds: number;
  config_errors: Record<string, string>;
  engine: EngineSummary;
  venues: Record<string, VenueHealth>;
  ts: number;
}

export interface EquityVenue {
  equity: number | null;
  start: number | null;
  cash?: number | null;
  unrealized?: number | null;
  realized?: number | null;
}

export interface PositionRow {
  id: number;
  symbol: string;
  event: string;
  series: string;
  asset: string;
  side: string;
  strategy_id: string;
  mode: string;
  qty: number;
  avg_price: number;
  cost: number;
  fees: number;
  realized_pnl: number;
  status: string;
  opened_ts: number;
  closed_ts: number | null;
  close_ts: number | null;
  entry_edge: number | null;
  entry_p_model: number | null;
  mark: number | null;
  value: number | null;
  unrealized: number | null;
  payout: number | null;
  won: boolean | null;
  subtitle: string;
  strike: number | null;
}

export interface DecisionRow {
  id: number;
  ts: number;
  strategy_id: string;
  venue: string;
  symbol: string;
  action: string;
  side: string;
  qty: number | null;
  price: number | null;
  status: string;
  mode: string;
  why: string;
  snapshot?: Dict | null;
  risk?: { approved: boolean; reasons: string[]; checks: Dict } | null;
}

export interface FillRow {
  id: number;
  ts: number;
  venue: string;
  mode: string;
  symbol: string;
  side: string;
  action: string;
  qty: number;
  price: number;
  fee: number;
  liquidity: string;
  strategy_id: string;
  decision_id: number | null;
  why?: string;
  edge?: number | null;
  p_model?: number | null;
}

export interface NewsRow {
  id: number;
  title: string;
  source: string;
  link: string;
  published_ts: number;
  tags: string[];
  sentiment: string | null;
}

export interface StrategyView {
  id: string;
  type: string;
  name: string;
  label: string;
  venue: string;
  status: "running" | "paused" | "stopped";
  note: string;
  params: Dict;
  state: Dict;
}

export interface JsonSchemaProp {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  enum?: unknown[];
  items?: { enum?: unknown[]; type?: string };
  anyOf?: JsonSchemaProp[];
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  exclusiveMaximum?: number;
}

export interface StrategyType {
  type: string;
  label: string;
  description: string;
  venue: string;
  schema: { properties: Record<string, JsonSchemaProp>; required?: string[] };
  defaults: Dict;
  presets: Record<string, Dict>;
}

export interface SpotStatus {
  price: number | null;
  last: number | null;
  age: number | null;
  fresh_venues: number;
  venues: Record<string, { mid: number; bid: number; ask: number; age: number }>;
}

export interface VolStatus {
  dvol: number | null;
  dvol_age: number | null;
  components: Record<string, number | null>;
  realized: number | null;
  sigma_1h: number;
  implied_weight_1h: number;
  source: string;
}

export interface EventRow {
  event_ticker: string;
  series: string;
  asset: string;
  kind: string;
  title: string;
  close_ts: number;
  tau_s: number;
  state: string;
  markets: number;
  tracked: number;
  label: string;
}

export interface FuturesPosition {
  symbol: string;
  side: string;
  size: number;
  entry_price: number;
  mark_price: number;
  unrealized_pnl: number;
  liquidation_price?: number;
  leverage?: number;
}

export interface State {
  health: Health;
  equity: Record<string, EquityVenue>;
  day_pnl: number;
  kalshi: { bankroll: number; cash: number; exposure: number; market_value: number; equity: number; realized: number; unrealized: number; fees: number; open_positions: number; day_pnl: number };
  spot: Record<string, SpotStatus>;
  vol: Record<string, VolStatus>;
  positions: PositionRow[];
  strategies: StrategyView[];
  kraken: { engine: string; ready: boolean; error: string | null; spot_equity: number | null; futures_equity: number | null; balances: Record<string, { total: number; available: number; reserved: number }>; positions: FuturesPosition[] };
  risk: { kill_switch: EngineSummary["kill_switch"]; cooldown_remaining_s: number; cooldown_reason: string; orders_last_minute: number; limits: Dict };
  decisions: DecisionRow[];
  fills: FillRow[];
  news: NewsRow[];
  next_events: EventRow[];
}

export interface LadderRow {
  ticker: string;
  kind: string;
  strike_type: string;
  strike: number | null;
  floor: number | null;
  cap: number | null;
  label: string;
  yes_bid: number | null;
  yes_ask: number | null;
  no_bid: number | null;
  no_ask: number | null;
  mid: number | null;
  volume: number;
  depth_yes: number;
  depth_no: number;
  book_age: number | null;
  status: string;
  result: string;
  position: { side: string; qty: number; avg_price: number }[];
  p_lognormal?: number | null;
  p_student_t?: number | null;
  p_model?: number | null;
  strike_state?: string;
  delta?: number | null;
  edge_yes?: number | null;
  edge_no?: number | null;
  fee_yes?: number | null;
  best_edge?: number | null;
  best_side?: string | null;
  signal?: "buy_yes" | "buy_no" | "none";
  signal_reason?: string;
}

export interface VolBlend {
  sigma: number;
  source: string;
  implied: number | null;
  realized: number | null;
  implied_weight: number;
  components: Record<string, number | null>;
}

export interface Ladder {
  event: { event_ticker: string; series: string; asset: string; kind: string; title: string; close_ts: number; tau_s: number; label: string; state: string; settlement: Dict; fee_type: string | null; fee_multiplier: number | null };
  model: string;
  params: { strategy_id: string | null; status: string | null; min_edge: number; slippage_buffer: number; model: string; min_tau_seconds: number; max_tau_seconds: number };
  spot: number | null;
  sigma: VolBlend | null;
  sigma_move: number | null;
  header: Dict;
  rows: LadderRow[];
  curve: { strike: number; p_lognormal: number; p_student_t: number }[];
  ts: number;
}

export interface ScoreGroup {
  n: number;
  n_all: number;
  yes_rate: number | null;
  lognormal: { brier: number | null; log_loss: number | null };
  student_t: { brier: number | null; log_loss: number | null };
  market: { brier: number | null; log_loss: number | null };
}

export interface ReliabilityBin {
  bin: number;
  lo_edge: number;
  hi_edge: number;
  n: number;
  predicted: number | null;
  realized: number | null;
  ci_low: number | null;
  ci_high: number | null;
}

export interface TradeReport {
  n: number;
  pnl: number;
  fees: number;
  staked: number;
  hit_rate: number | null;
  avg_edge_at_entry: number | null;
  avg_realized_per_contract: number | null;
  return_on_stake: number | null;
  max_drawdown: number;
  sharpe_daily: number | null;
  days: number;
  daily: { day: string; pnl: number }[];
  curve: { ts: number; pnl: number; equity: number }[];
  skips: Record<string, number>;
  skipped_total: number;
}

export interface Report {
  filters: Dict;
  series: string[];
  calibration: {
    model: string;
    overall: ScoreGroup;
    /** Is the Brier difference (model − market) distinguishable from zero? Bootstrap over whole settlement times. */
    significance: { n: number; events: number; settlements: number; min_settlements: number; enough: boolean; resamples: number; diff: number | null; ci_low: number | null; ci_high: number | null; significant: boolean };
    by_series: Record<string, ScoreGroup>;
    by_minutes: Record<string, ScoreGroup>;
    reliability: { model: ReliabilityBin[]; market: ReliabilityBin[] };
  };
  trades: TradeReport;
  verdict: { tone: "good" | "bad" | "neutral"; headline: string; detail: string };
  basis: { n: number; mean: number | null; mean_abs: number | null; max_abs: number | null; rows: { event: string; asset: string; official: number; proxy: number; basis: number; ts: number }[] };
  checkpoint_marks?: number[];
  pending_checkpoints?: number;
}

export interface KrakenStatus {
  engine: string;
  version: string | null;
  ready: boolean;
  error: string | null;
  age: number | null;
  spot: Dict & { current_value?: number; starting_balance?: number; unrealized_pnl?: number; total_trades?: number; fee_rate?: number; balances: Record<string, { total: number; available: number; reserved: number }>; open_orders: Dict[] };
  futures: Dict & { equity?: number; collateral?: number; starting_collateral?: number; unrealized_pnl?: number; pnl?: number; positions: FuturesPosition[] };
  prices: Record<string, number | null>;
  pairs: Record<string, string>;
  futures_symbols: Record<string, string>;
}

export interface ReplicatorPoint {
  ts: number;
  spot: number;
  sigma: number;
  realized_sigma: number | null;
  option_value: number;
  replica_value: number;
  hedge_error: number;
  target_delta: number;
  held: number;
  gamma_pnl: number;
  theta_pnl: number;
  fees: number;
}

export interface SettingsPayload {
  app: Dict;
  risk: Dict;
  news: Dict;
  errors: Record<string, string>;
  keys: Record<string, boolean>;
  kalshi: { mode: string; demo_available: boolean; demo_error: string | null };
  kraken: { engine: string; version: string | null; workspace: string };
  news_status: { enabled: boolean; feeds: { name: string; url: string; enabled: boolean; ok?: boolean; error?: string | null; items?: number }[]; sentiment: { enabled: boolean; model: string; key_configured: boolean; error: string | null } };
  kalshi_series: Record<string, { asset: string; title: string; frequency: string; fee_type: string; fee_multiplier: number }>;
  paper_only: boolean;
}

export interface LabLive {
  asset: string;
  spot: number | null;
  strike: number | null;
  tau_seconds: number;
  sigma: number;
  dvol: number | null;
  r: number;
  event: string | null;
  window_seconds: number;
}

export interface BacktestRun {
  id: number;
  ts: number;
  params: Dict;
  status: string;
  summary?: Dict | null;
  error?: string;
  note?: string;
  kind?: string;
  report?: Report;
  equity?: [number, number][];
  points?: ReplicatorPoint[];
  events?: Dict[];
}
