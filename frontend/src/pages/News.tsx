import { useQuery } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { Badge, Card, CardHeader, Dot, Empty, ErrorNote, PageTitle, Select, Spinner, TimeAgo } from "@/components/ui";
import { type NewsRow, type SettingsPayload, api, qs } from "@/lib/api";
import { nyDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import { SentimentMark } from "./Overview";

export default function News() {
  const [tag, setTag] = useState("");
  const [source, setSource] = useState("");
  const { data, isLoading, error } = useQuery({
    queryKey: ["news", tag, source],
    queryFn: () => api.get<{ news: NewsRow[]; tags: string[]; status: SettingsPayload["news_status"] }>(`/news${qs({ tag, source, limit: 150 })}`),
    refetchInterval: 60000,
  });
  const feeds = data?.status.feeds ?? [];
  const rows = data?.news ?? [];
  return (
    <div className="space-y-4">
      <PageTitle title="News" sub="Crypto headlines from news sites. Click one to read it on the publisher's own site. Only the headline is kept here, never the article.">
        <Select aria-label="Source" value={source} onChange={(e) => setSource(e.target.value)}>
          <option value="">All sources</option>
          {feeds.filter((f) => f.enabled).map((f) => (
            <option key={f.name}>{f.name}</option>
          ))}
        </Select>
      </PageTitle>

      <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Filter by coin tag">
        {["", ...(data?.tags ?? [])].map((t) => (
          <button key={t || "all"} type="button" aria-pressed={tag === t} onClick={() => setTag(t)} className={cn("cursor-pointer rounded-full border px-2.5 py-1 text-sm font-medium", tag === t ? "border-accent bg-accent/15 text-ink" : "border-line-strong text-ink-2 hover:text-ink")}>
            {t || "All coins"}
          </button>
        ))}
        <span className="ml-auto flex flex-wrap items-center gap-2.5 text-xs text-ink-3">
          {feeds.filter((f) => f.enabled).map((f) => (
            <span key={f.name} className="inline-flex items-center gap-1" title={f.ok === false ? (f.error ?? "failing") : f.ok ? `${f.items ?? 0} items in the last fetch` : "not fetched yet"}>
              <Dot level={f.ok === false ? "red" : f.ok ? "green" : "grey"} />
              {f.name}
            </span>
          ))}
        </span>
      </div>
      <ErrorNote error={error} />

      <Card>
        <CardHeader title={`${rows.length} headline${rows.length === 1 ? "" : "s"}${tag ? ` tagged ${tag}` : ""}${source ? ` from ${source}` : ""}`} hint="Deduplicated by normalized title, so the same story from two outlets appears once. Tags come from a keyword list you can edit in config/news.yaml." />
        {isLoading ? <Spinner /> : null}
        {!isLoading && rows.length === 0 ? (
          <Empty title={tag || source ? "No headlines match these filters" : data?.status.enabled === false ? "The news feed is turned off" : "No headlines yet"}>
            {tag || source ? "Clear the filters to see everything." : data?.status.enabled === false ? <>Turn it on in <Link className="text-accent hover:underline" to="/settings">Settings</Link>.</> : "Feeds are polled every few minutes. A red dot above means that source is failing; the others carry on."}
          </Empty>
        ) : (
          <ul className="divide-y divide-line/60">
            {rows.map((n) => (
              <li key={n.id}>
                <a href={n.link} target="_blank" rel="noreferrer noopener" className="group flex items-start gap-3 px-3 py-2.5 hover:bg-surface-2">
                  <div className="min-w-0 flex-1">
                    <div className="text-base font-medium leading-snug text-ink group-hover:underline">{n.title}</div>
                    <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-ink-3">
                      <SentimentMark sentiment={n.sentiment} />
                      <span className="font-medium text-ink-2">{n.source}</span>
                      <span>·</span>
                      <span title={nyDateTime(n.published_ts)}>
                        <TimeAgo ts={n.published_ts} />
                      </span>
                      {n.tags.map((t) => (
                        <Badge key={t} tone={t === "MACRO" ? "outline" : "neutral"}>
                          {t}
                        </Badge>
                      ))}
                    </div>
                  </div>
                  <ExternalLink size={14} className="mt-0.5 shrink-0 text-ink-3" aria-label="opens in a new tab" />
                </a>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}
