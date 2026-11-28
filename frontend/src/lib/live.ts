/**
 * Live layer: one WebSocket for pushes, TanStack Query for everything else.
 * The socket carries ticks and health directly, and tells Query which caches to refresh
 * when something happened (a fill, a decision, a settlement).
 */
import { QueryClient, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { create } from "zustand";
import { type Health, type State, api } from "./api";

export const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: false, retry: 1, staleTime: 1000 } },
});

interface LiveState {
  connected: boolean;
  spot: Record<string, { price: number; ts: number }>;
  health: Health | null;
  lastEvent: number;
  setConnected: (v: boolean) => void;
  setSpot: (asset: string, price: number, ts: number) => void;
  setHealth: (h: Health) => void;
}

export const useLive = create<LiveState>((set) => ({
  connected: false,
  spot: {},
  health: null,
  lastEvent: 0,
  setConnected: (connected) => set({ connected }),
  setSpot: (asset, price, ts) => set((s) => ({ spot: { ...s.spot, [asset]: { price, ts } }, lastEvent: Date.now() })),
  setHealth: (health) => set({ health, lastEvent: Date.now() }),
}));

const INVALIDATE: Record<string, string[]> = {
  fill: ["state", "kalshi-trades", "kalshi-positions", "ladder", "kraken", "kraken-fills", "decisions", "equity"],
  decision: ["state", "decisions"],
  strategy: ["state", "strategies"],
  engine: ["state", "strategies"],
  settlement: ["state", "calibration", "settlements", "kalshi-events", "equity", "decisions"],
  news: ["news", "state"],
  pnl: ["equity"],
  replicator: ["replicator"],
  backtest: ["backtests"],
};

let socket: WebSocket | null = null;
let attempt = 0;
let timer: ReturnType<typeof setTimeout> | undefined;

/** Connect (and keep reconnecting with exponential backoff + jitter). Safe to call more than once. */
export function connectLive(): void {
  if (socket && socket.readyState <= WebSocket.OPEN) return;
  const url = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`;
  const ws = new WebSocket(url);
  socket = ws;
  ws.onopen = () => {
    attempt = 0;
    useLive.getState().setConnected(true);
    void queryClient.invalidateQueries();
  };
  ws.onmessage = (event) => {
    let message: { topic: string; data: Record<string, unknown> };
    try {
      message = JSON.parse(String(event.data));
    } catch {
      return;
    }
    const { topic, data } = message;
    if (topic === "spot") {
      useLive.getState().setSpot(String(data.asset), Number(data.price), Number(data.ts));
    } else if (topic === "health" || topic === "hello") {
      useLive.getState().setHealth(data as unknown as Health);
    }
    for (const key of INVALIDATE[topic] ?? []) void queryClient.invalidateQueries({ queryKey: [key] });
  };
  ws.onclose = () => {
    useLive.getState().setConnected(false);
    const delay = Math.min(15000, 500 * 2 ** attempt) * (0.5 + Math.random() / 2);
    attempt += 1;
    clearTimeout(timer);
    timer = setTimeout(connectLive, delay);
  };
  ws.onerror = () => ws.close();
}

/** The overview bundle. Polled as a safety net; pushes refresh it sooner. */
export function useAppState() {
  return useQuery({ queryKey: ["state"], queryFn: () => api.get<State>("/state"), refetchInterval: 4000 });
}

/** Health from the socket when connected, otherwise from polling. */
export function useHealth(): Health | null {
  const pushed = useLive((s) => s.health);
  const { data } = useQuery({ queryKey: ["health"], queryFn: () => api.get<Health>("/health"), refetchInterval: 5000 });
  if (pushed && data) return pushed.ts >= data.ts ? pushed : data;
  return pushed ?? data ?? null;
}

/** Live spot price for an asset: socket tick first, REST state as fallback. */
export function useSpot(asset: string): number | null {
  const tick = useLive((s) => s.spot[asset]);
  const { data } = useAppState();
  return tick?.price ?? data?.spot[asset]?.price ?? data?.spot[asset]?.last ?? null;
}

/** Wall clock in seconds that re-renders the caller every `ms` (for countdowns and "time ago"). */
export function useNow(ms = 1000): number {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now() / 1000), ms);
    return () => clearInterval(id);
  }, [ms]);
  return now;
}

/** Light / dark theme, remembered in localStorage. Dark is the default. */
export function useTheme(): [string, () => void] {
  // "cs-theme-2": the light theme became the default in v0.2, so an old saved choice does not hide it.
  const [theme, setTheme] = useState<string>(() => localStorage.getItem("cs-theme-2") ?? "light");
  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
    localStorage.setItem("cs-theme-2", theme);
    window.dispatchEvent(new Event("cs-theme"));
  }, [theme]);
  return [theme, () => setTheme((t) => (t === "dark" ? "light" : "dark"))];
}

/** Re-render when the theme changes (charts read CSS variables at render time). */
export function useThemeVersion(): number {
  const [version, setVersion] = useState(0);
  useEffect(() => {
    const bump = () => setVersion((v) => v + 1);
    window.addEventListener("cs-theme", bump);
    return () => window.removeEventListener("cs-theme", bump);
  }, []);
  return version;
}
