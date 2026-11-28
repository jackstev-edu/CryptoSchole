import { useMutation, useQuery } from "@tanstack/react-query";
import { Pause, Pencil, Play, Plus, Square, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { Badge, Button, Card, CardBody, CardHeader, Dialog, Empty, ErrorNote, Hint, Input, PageTitle, Select, Spinner, StatusBadge, Switch } from "@/components/ui";
import { ApiError, type Dict, type EngineSummary, type JsonSchemaProp, type StrategyType, type StrategyView, api } from "@/lib/api";
import { queryClient } from "@/lib/live";
import { cn } from "@/lib/utils";

const refresh = () => void queryClient.invalidateQueries();

function titleCase(key: string): string {
  const text = key.replace(/_/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** The part of an `anyOf: [T, null]` schema that is not null, plus whether null is allowed. */
function unwrap(prop: JsonSchemaProp): { base: JsonSchemaProp; nullable: boolean } {
  if (prop.anyOf) {
    const base = prop.anyOf.find((p) => p.type !== "null") ?? {};
    return { base: { ...prop, ...base, anyOf: undefined }, nullable: prop.anyOf.some((p) => p.type === "null") };
  }
  return { base: prop, nullable: false };
}

function rangeText(p: JsonSchemaProp): string {
  const lo = p.minimum ?? p.exclusiveMinimum;
  const hi = p.maximum ?? p.exclusiveMaximum;
  const loText = lo === undefined ? "" : `${p.minimum !== undefined ? "≥" : ">"} ${lo}`;
  const hiText = hi === undefined ? "" : `${p.maximum !== undefined ? "≤" : "<"} ${hi}`;
  return [loText, hiText].filter(Boolean).join(" and ");
}

/** Client-side check mirroring the pydantic bounds, so mistakes show before the request. */
function localError(prop: JsonSchemaProp, value: unknown): string | null {
  const { base, nullable } = unwrap(prop);
  if (value === null || value === "" || value === undefined) return nullable ? null : base.type === "number" || base.type === "integer" ? "required" : null;
  if (base.type === "number" || base.type === "integer") {
    const n = Number(value);
    if (!Number.isFinite(n)) return "must be a number";
    if (base.type === "integer" && !Number.isInteger(n)) return "must be a whole number";
    if (base.minimum !== undefined && n < base.minimum) return `must be ≥ ${base.minimum}`;
    if (base.exclusiveMinimum !== undefined && n <= base.exclusiveMinimum) return `must be > ${base.exclusiveMinimum}`;
    if (base.maximum !== undefined && n > base.maximum) return `must be ≤ ${base.maximum}`;
    if (base.exclusiveMaximum !== undefined && n >= base.exclusiveMaximum) return `must be < ${base.exclusiveMaximum}`;
  }
  return null;
}

function Field({ name, prop, value, onChange, error }: { name: string; prop: JsonSchemaProp; value: unknown; onChange: (v: unknown) => void; error?: string | null }) {
  const { base, nullable } = unwrap(prop);
  const id = `field-${name}`;
  let control;
  if (base.type === "boolean") {
    control = <Switch checked={Boolean(value)} onChange={onChange} label={titleCase(name)} />;
  } else if (base.enum) {
    control = (
      <Select id={id} value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} className="w-full">
        {base.enum.map((o) => (
          <option key={String(o)} value={String(o)}>
            {String(o).replace(/_/g, " ")}
          </option>
        ))}
      </Select>
    );
  } else if (base.type === "array" && base.items?.enum) {
    const list = Array.isArray(value) ? (value as unknown[]).map(String) : [];
    control = (
      <div className="flex flex-wrap gap-1.5">
        {base.items.enum.map((o) => {
          const key = String(o);
          const on = list.includes(key);
          return (
            <button key={key} type="button" aria-pressed={on} onClick={() => onChange(on ? list.filter((x) => x !== key) : [...list, key])} className={cn("cursor-pointer rounded border px-2 py-1 text-sm", on ? "border-accent bg-accent/15 text-ink" : "border-line-strong text-ink-3")}>
              {on ? "✓ " : ""}
              {key}
            </button>
          );
        })}
      </div>
    );
  } else if (base.type === "number" || base.type === "integer") {
    control = <Input id={id} inputMode="decimal" value={value === null || value === undefined ? "" : String(value)} placeholder={nullable ? "off" : undefined} aria-invalid={!!error} onChange={(e) => onChange(e.target.value === "" ? (nullable ? null : "") : e.target.value)} className={error ? "border-critical" : ""} />;
  } else {
    control = <Input id={id} value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} />;
  }
  const range = rangeText(base);
  return (
    <div>
      <label htmlFor={id} className="mb-1 flex items-center gap-1 text-sm font-medium text-ink">
        {titleCase(name)}
        {prop.description ? <Hint text={prop.description + (range ? ` (${range})` : "")} /> : null}
        {nullable ? <span className="text-xs font-normal text-ink-3">optional</span> : null}
      </label>
      {control}
      {error ? (
        <div role="alert" className="mt-1 text-xs text-critical">
          ⚠ {error}
        </div>
      ) : null}
    </div>
  );
}

function coerce(schema: StrategyType["schema"], values: Dict): Dict {
  const out: Dict = {};
  for (const [key, prop] of Object.entries(schema.properties)) {
    const { base } = unwrap(prop);
    const v = values[key];
    out[key] = (base.type === "number" || base.type === "integer") && v !== null && v !== "" && v !== undefined ? Number(v) : v === "" ? null : v;
  }
  return out;
}

function StrategyForm({ types, existing, onDone }: { types: StrategyType[]; existing?: StrategyView; onDone: () => void }) {
  const [typeKey, setTypeKey] = useState(existing?.type ?? types[0]?.type ?? "");
  const type = types.find((t) => t.type === typeKey) ?? types[0];
  const [name, setName] = useState(existing?.name ?? "");
  const [values, setValues] = useState<Dict>(existing?.params ?? type?.defaults ?? {});
  const [preset, setPreset] = useState("");
  const [serverErrors, setServerErrors] = useState<Record<string, string>>({});

  const errors = useMemo(() => {
    const out: Record<string, string> = { ...serverErrors };
    for (const [key, prop] of Object.entries(type?.schema.properties ?? {})) {
      const e = localError(prop, values[key]);
      if (e) out[key] = e;
    }
    return out;
  }, [type, values, serverErrors]);

  const save = useMutation({
    mutationFn: (start: boolean) => {
      const params = coerce(type.schema, values);
      return existing ? api.put(`/strategies/${existing.id}`, { name: name || undefined, params }) : api.post("/strategies", { type: type.type, name: name || undefined, params, start });
    },
    onSuccess: () => {
      refresh();
      onDone();
    },
    onError: (e) => {
      if (e instanceof ApiError) setServerErrors(Object.fromEntries(e.fields.filter((f) => f.field).map((f) => [f.field, f.message])));
    },
  });
  if (!type) return <Spinner />;
  const set = (key: string, v: unknown) => {
    setValues((old) => ({ ...old, [key]: v }));
    setServerErrors((old) => Object.fromEntries(Object.entries(old).filter(([k]) => k !== key)));
  };
  const invalid = Object.keys(errors).length > 0;
  return (
    <div className="space-y-4">
      {!existing ? (
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="strategy-type" className="mb-1 block text-sm font-medium text-ink">Type</label>
            <Select id="strategy-type" value={typeKey} className="w-full" onChange={(e) => { const t = types.find((x) => x.type === e.target.value); setTypeKey(e.target.value); setValues(t?.defaults ?? {}); setPreset(""); setServerErrors({}); }}>
              {types.map((t) => (
                <option key={t.type} value={t.type}>
                  {t.label}
                </option>
              ))}
            </Select>
          </div>
          <div>
            <label htmlFor="strategy-preset" className="mb-1 flex items-center gap-1 text-sm font-medium text-ink">Preset <Hint text="A starting point. Picking one fills the fields below; you can still change anything." /></label>
            <Select id="strategy-preset" value={preset} className="w-full" onChange={(e) => { setPreset(e.target.value); setValues({ ...type.defaults, ...(type.presets[e.target.value] ?? {}) }); setServerErrors({}); }}>
              <option value="">Defaults</option>
              {Object.keys(type.presets).map((p) => (
                <option key={p}>{p}</option>
              ))}
            </Select>
          </div>
        </div>
      ) : null}
      <p className="text-sm leading-relaxed text-ink-2">{type.description}</p>
      <div>
        <label htmlFor="strategy-name" className="mb-1 block text-sm font-medium text-ink">Name</label>
        <Input id="strategy-name" value={name} placeholder={type.label} maxLength={80} onChange={(e) => setName(e.target.value)} />
      </div>
      <div className="grid gap-x-4 gap-y-3 sm:grid-cols-2">
        {Object.entries(type.schema.properties).map(([key, prop]) => (
          <Field key={key} name={key} prop={prop} value={values[key]} onChange={(v) => set(key, v)} error={errors[key]} />
        ))}
      </div>
      {save.error && !(save.error instanceof ApiError && save.error.fields.some((f) => f.field)) ? <ErrorNote error={save.error} /> : null}
      <div className="flex justify-end gap-2 pt-1">
        <Button onClick={onDone}>Cancel</Button>
        {existing ? (
          <Button variant="default" disabled={invalid || save.isPending} onClick={() => save.mutate(false)}>Save changes</Button>
        ) : (
          <>
            <Button disabled={invalid || save.isPending} onClick={() => save.mutate(false)}>Create (stopped)</Button>
            <Button variant="default" disabled={invalid || save.isPending} onClick={() => save.mutate(true)} data-testid="create-and-start">
              <Play size={13} aria-hidden /> Create and start
            </Button>
          </>
        )}
      </div>
    </div>
  );
}

function Row({ s, onEdit }: { s: StrategyView; onEdit: () => void }) {
  const action = useMutation({ mutationFn: (a: string) => (a === "delete" ? api.del(`/strategies/${s.id}`) : api.post(`/strategies/${s.id}/${a}`)), onSettled: refresh });
  const [confirm, setConfirm] = useState(false);
  const keyParams = Object.entries(s.params).filter(([, v]) => v !== null && typeof v !== "object").slice(0, 6);
  return (
    <div className="border-b border-line/60 p-3 last:border-b-0" data-testid={`strategy-${s.id}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="text-base font-semibold text-ink">{s.name}</span>
            <StatusBadge status={s.status} />
            <Badge tone="outline">{s.venue.replace("_", " ")}</Badge>
          </div>
          <div className="mt-0.5 text-sm text-ink-3">
            {s.label} · <span className="num">{s.id}</span>
          </div>
          {s.note ? <div className="mt-1 text-sm text-warning">{s.note}</div> : null}
          <div className="num mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-ink-2">
            {keyParams.map(([k, v]) => (
              <span key={k}>
                {k.replace(/_/g, " ")}: <b className="font-medium text-ink">{String(v)}</b>
              </span>
            ))}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {s.status !== "running" ? (
            <Button size="sm" variant="success" disabled={action.isPending} onClick={() => action.mutate("start")}>
              <Play size={12} aria-hidden /> Start
            </Button>
          ) : (
            <Button size="sm" disabled={action.isPending} onClick={() => action.mutate("pause")}>
              <Pause size={12} aria-hidden /> Pause
            </Button>
          )}
          {s.status !== "stopped" ? (
            <Button size="sm" disabled={action.isPending} onClick={() => action.mutate("stop")} title="Stop, and flatten any hedge the strategy holds">
              <Square size={12} aria-hidden /> Stop
            </Button>
          ) : null}
          <Button size="sm" onClick={onEdit}>
            <Pencil size={12} aria-hidden /> Edit
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setConfirm(true)} aria-label={`Delete ${s.name}`}>
            <Trash2 size={13} aria-hidden />
          </Button>
        </div>
      </div>
      {action.error ? <div className="mt-1.5 text-xs text-critical">⚠ {action.error.message}</div> : null}
      <Dialog open={confirm} onOpenChange={setConfirm} title={`Delete “${s.name}”?`} description="The strategy is stopped first. Its past decisions and fills stay in the ledger.">
        <div className="flex justify-end gap-2">
          <Button onClick={() => setConfirm(false)}>Cancel</Button>
          <Button variant="danger" onClick={() => { setConfirm(false); action.mutate("delete"); }}>Delete</Button>
        </div>
      </Dialog>
    </div>
  );
}

export default function Strategies() {
  const { data, isLoading, error } = useQuery({ queryKey: ["strategies"], queryFn: () => api.get<{ strategies: StrategyView[]; types: StrategyType[]; engine: EngineSummary }>("/strategies"), refetchInterval: 5000 });
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<StrategyView | null>(null);
  return (
    <div className="space-y-4">
      <PageTitle title="Strategies" sub="A strategy is a set of rules that decides when to trade. Every trade it proposes is checked by the safety rules first, and all of it is practice money."
        explain={
          <>
            <p><b>Start</b> lets a strategy place practice trades. <b>Pause</b> stops new trades but keeps what it holds. <b>Stop</b> also closes any hedge it is holding.</p>
            <p>Each strategy has settings (its <b>parameters</b>), such as the smallest edge worth trading. Press Edit to change them; every field has an explanation.</p>
            <p>Nothing here can trade real money.</p>
          </>
        }>
        <Button variant="default" onClick={() => setCreating(true)} data-testid="new-strategy">
          <Plus size={14} aria-hidden /> New strategy
        </Button>
      </PageTitle>
      <ErrorNote error={error} />
      {data && !data.engine.running ? <div className="rounded-md border border-warning/40 bg-warning-bg px-3 py-2 text-sm text-ink">The engine is stopped, so running strategies are not being evaluated. Use “Start engine” in the top bar.</div> : null}
      <Card>
        <CardHeader title="Your strategies" />
        {isLoading ? <Spinner /> : null}
        {data && data.strategies.length === 0 ? <Empty title="No strategies yet">Press “New strategy”, choose a type and a preset, and start it. Nothing here can trade real money.</Empty> : null}
        {data?.strategies.map((s) => <Row key={s.id} s={s} onEdit={() => setEditing(s)} />)}
      </Card>
      <Card fold="strategies-types">
        <CardHeader title="What each type does" />
        <CardBody className="grid items-start gap-4 md:grid-cols-3">
          {(data?.types ?? []).map((t) => (
            <div key={t.type}>
              <div className="text-[0.95rem] font-semibold text-ink">{t.label}</div>
              <p className="mt-1 text-sm leading-relaxed text-ink-2">{t.description}</p>
            </div>
          ))}
        </CardBody>
      </Card>
      <Dialog open={creating} onOpenChange={setCreating} title="New strategy" description="The form is generated from the strategy's own parameter schema; hover the ⓘ for what each field means." wide>
        {data ? <StrategyForm types={data.types} onDone={() => setCreating(false)} /> : <Spinner />}
      </Dialog>
      <Dialog open={!!editing} onOpenChange={(v) => !v && setEditing(null)} title={`Edit “${editing?.name ?? ""}”`} description="Changes apply on the next tick. The strategy keeps its positions and state." wide>
        {data && editing ? <StrategyForm key={editing.id} types={data.types} existing={editing} onDone={() => setEditing(null)} /> : null}
      </Dialog>
    </div>
  );
}
