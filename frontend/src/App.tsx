import { useEffect, useState } from "react";

type Health = { status: string; version: string; paper_only: boolean };

/** Milestone-1 placeholder: proves the container, the API and the static frontend are wired together. */
export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const load = () =>
      fetch("/api/health")
        .then((r) => r.json() as Promise<Health>)
        .then((h) => {
          setHealth(h);
          setError(null);
        })
        .catch((e: unknown) => setError(String(e)));
    load();
    const id = setInterval(load, 5000);
    return () => clearInterval(id);
  }, []);

  return (
    <main className="mx-auto flex min-h-screen max-w-xl flex-col items-center justify-center gap-4 p-6 text-center">
      <span className="rounded-full border border-amber-500/50 bg-amber-500/10 px-3 py-1 text-xs font-semibold tracking-wider text-amber-400">
        PAPER MODE
      </span>
      <h1 className="text-3xl font-semibold">CryptoSchole</h1>
      <p className="text-sm opacity-70">The engine is up. The dashboard is being built.</p>
      <pre data-testid="health" className="rounded-md border border-white/10 bg-white/5 px-4 py-3 text-left text-xs">
        {error ? `API unreachable: ${error}` : JSON.stringify(health, null, 2)}
      </pre>
    </main>
  );
}
