/** Chart helpers: theme colours for Recharts, a shared tooltip, and the lightweight-charts price chart. */
import { CandlestickSeries, type IChartApi, type ISeriesApi, type ISeriesMarkersPluginApi, type SeriesMarker, type Time, type UTCTimestamp, createChart, createSeriesMarkers } from "lightweight-charts";
import { type ReactNode, useEffect, useMemo, useRef } from "react";
import { nyTime } from "@/lib/format";
import { useThemeVersion } from "@/lib/live";
import { cssVar } from "@/lib/utils";

export interface ChartTheme {
  s1: string;
  s2: string;
  s3: string;
  neutral: string;
  up: string;
  down: string;
  grid: string;
  axis: string;
  text: string;
  surface: string;
  line: string;
  warning: string;
}

/** Colours read from CSS variables, refreshed when the theme toggles. */
export function useChartTheme(): ChartTheme {
  const version = useThemeVersion();
  return useMemo(
    () => ({
      s1: cssVar("--series-1"),
      s2: cssVar("--series-2"),
      s3: cssVar("--series-3"),
      neutral: cssVar("--series-neutral"),
      up: cssVar("--up"),
      down: cssVar("--down"),
      grid: cssVar("--grid"),
      axis: cssVar("--text-muted"),
      text: cssVar("--text-secondary"),
      surface: cssVar("--surface-1"),
      line: cssVar("--line-strong"),
      warning: cssVar("--warning"),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [version],
  );
}

/** Axis props shared by every Recharts chart: recessive hairlines, readable muted labels. */
export function axisProps(theme: ChartTheme) {
  return {
    stroke: theme.grid,
    tick: { fill: theme.axis, fontSize: 14 },
    tickLine: false,
    axisLine: { stroke: theme.grid },
  } as const;
}

export interface TipEntry {
  name?: string | number;
  value?: number | string | (number | string)[];
  color?: string;
  dataKey?: string | number;
  payload?: Record<string, unknown>;
}

/** Tooltip body used by all Recharts charts. Values are formatted by the caller. */
export function ChartTip({ active, payload, label, title, format, hide }: {
  active?: boolean;
  payload?: TipEntry[];
  label?: string | number;
  title?: (label: string | number | undefined, payload: TipEntry[]) => ReactNode;
  format?: (value: number, entry: TipEntry) => string;
  hide?: string[];
}) {
  if (!active || !payload?.length) return null;
  const rows = payload.filter((p) => !(hide ?? []).includes(String(p.dataKey)) && p.value !== null && p.value !== undefined && !Array.isArray(p.value));
  return (
    <div className="rounded-md border border-line-strong bg-surface-3 px-2.5 py-1.5 text-sm shadow-lg">
      <div className="mb-1 font-medium text-ink">{title ? title(label, payload) : label}</div>
      {rows.map((p) => (
        <div key={String(p.dataKey)} className="flex items-center justify-between gap-4 text-ink-2">
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2 w-2 rounded-full" style={{ background: p.color }} />
            {p.name}
          </span>
          <span className="num text-ink">{typeof p.value === "number" ? (format ? format(p.value, p) : p.value.toFixed(2)) : String(p.value)}</span>
        </div>
      ))}
    </div>
  );
}

export const timeTick = (ts: number) => nyTime(ts, false);

// ------------------------------------------------------------------ price chart (lightweight-charts)

export interface Candle {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
}

export interface ChartMarker {
  time: number;
  kind: "buy" | "sell" | "news";
  text?: string;
}

/** Candlestick chart with fill markers (▲ buy / ▼ sell) and news markers (●). */
export function PriceChart({ candles, markers, height = 320 }: { candles: Candle[]; markers: ChartMarker[]; height?: number }) {
  const ref = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const markersRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const fitted = useRef(false);
  const theme = useChartTheme();

  useEffect(() => {
    if (!ref.current) return;
    const chart = createChart(ref.current, {
      autoSize: true,
      layout: { background: { color: "transparent" }, textColor: theme.axis, fontSize: 14, attributionLogo: false },
      grid: { vertLines: { color: theme.grid }, horzLines: { color: theme.grid } },
      rightPriceScale: { borderColor: theme.grid },
      // axis labels in New York time, like everything else on screen
      timeScale: { borderColor: theme.grid, timeVisible: true, secondsVisible: false, tickMarkFormatter: (t: Time) => nyTime(Number(t), false) },
      crosshair: { mode: 0 },
      localization: { timeFormatter: (t: Time) => nyTime(Number(t), false) },
    });
    const series = chart.addSeries(CandlestickSeries, {
      upColor: theme.up,
      downColor: theme.down,
      borderUpColor: theme.up,
      borderDownColor: theme.down,
      wickUpColor: theme.up,
      wickDownColor: theme.down,
      priceLineVisible: true,
    });
    chartRef.current = chart;
    seriesRef.current = series;
    markersRef.current = createSeriesMarkers(series, []);
    fitted.current = false;
    return () => {
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
      markersRef.current = null;
    };
  }, [theme]);

  useEffect(() => {
    const series = seriesRef.current;
    if (!series || !candles.length) return;
    series.setData(candles.map((c) => ({ ...c, time: c.time as UTCTimestamp })));
    if (!fitted.current) {
      chartRef.current?.timeScale().setVisibleLogicalRange({ from: Math.max(0, candles.length - 180), to: candles.length + 4 });
      fitted.current = true;
    }
  }, [candles, theme]);

  useEffect(() => {
    if (!markersRef.current || !candles.length) return;
    const first = candles[0].time;
    const last = candles[candles.length - 1].time + 60;
    const list: SeriesMarker<Time>[] = markers
      .filter((m) => m.time >= first && m.time <= last)
      .map((m) => ({
        time: (m.time - (m.time % 60)) as UTCTimestamp,
        position: m.kind === "buy" ? "belowBar" : "aboveBar",
        shape: m.kind === "buy" ? "arrowUp" : m.kind === "sell" ? "arrowDown" : "circle",
        color: m.kind === "buy" ? theme.up : m.kind === "sell" ? theme.down : theme.s2,
        text: m.text,
        size: m.kind === "news" ? 0.6 : 1,
      }));
    list.sort((a, b) => Number(a.time) - Number(b.time));
    markersRef.current.setMarkers(list);
  }, [markers, candles, theme]);

  return <div ref={ref} style={{ height }} className="w-full" role="img" aria-label="Price chart with fill and news markers" />;
}
