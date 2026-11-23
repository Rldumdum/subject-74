"use client";

import { useState } from "react";
import { API_BASE, Api } from "@/lib/api";
import { setApiKey } from "@/lib/util";
import { Orb } from "./orb";

export function KeyGate() {
  const [key, setKey] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  return (
    <div className="flex min-h-dvh items-center justify-center px-4">
      <form
        className="w-full max-w-md rounded-3xl border border-line bg-panel p-8 shadow-xl shadow-black/5 fade-in"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError(null);
          try {
            await new Api(key.trim()).me();
            setApiKey(key.trim());
          } catch (err) {
            setError((err as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <Orb size={48} busy={busy} />
        <h1 className="mt-5 text-xl font-semibold tracking-tight">Connect to Subject 74</h1>
        <p className="mt-1.5 text-sm text-muted">
          Paste your API key. Create one with:
          <code className="mt-2 block rounded-lg border border-line bg-elev px-3 py-2 font-mono text-[12px] text-ink">
            uv run subject74 create-user --tenant personal --email you@example.com
          </code>
        </p>
        <input
          autoFocus
          value={key}
          onChange={(e) => setKey(e.target.value)}
          placeholder="s74_…"
          autoComplete="off"
          spellCheck={false}
          className="mt-5 w-full rounded-xl border border-line bg-bg px-3.5 py-2.5 font-mono text-sm outline-none focus:border-accent/60"
        />
        {error && <p className="mt-2 text-sm text-danger">{error}</p>}
        <button
          disabled={!/^(s74|yn|jv)_/.test(key.trim()) || busy}
          className="mt-4 w-full rounded-xl bg-accent py-2.5 text-sm font-medium text-accent-ink transition hover:opacity-90 disabled:opacity-50"
        >
          {busy ? "Checking…" : "Connect"}
        </button>
        <p className="mt-4 text-center text-[11px] text-faint">API: {API_BASE}</p>
      </form>
    </div>
  );
}
