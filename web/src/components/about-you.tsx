"use client";

import { Loader2, Plus, UserRound, X } from "lucide-react";
import { useEffect, useState } from "react";
import type { Api, Profile } from "@/lib/api";
import { shortDate } from "@/lib/util";

/** What Subject 74 remembers about the user. She updates it after conversations; the user can correct it. */
export function AboutYou({ api, onError }: { api: Api; onError: (message: string) => void }) {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    api.profile().then(setProfile).catch(() => setProfile({ name: null, facts: [], updated_at: null }));
  }, [api]);

  async function save(next: Pick<Profile, "name" | "facts">) {
    setSaving(true);
    try {
      setProfile(await api.saveProfile(next));
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  if (!profile) return null;
  return (
    <div className="space-y-2.5 rounded-xl border border-line bg-panel p-3">
      <div className="flex items-center gap-2">
        <UserRound className="size-4 text-accent" />
        <span className="text-sm font-medium">What Subject 74 knows about you</span>
        {saving && <Loader2 className="size-3.5 animate-spin text-faint" />}
      </div>

      <label className="flex items-center gap-2 text-[13px]">
        <span className="shrink-0 text-muted">Call me</span>
        <input
          defaultValue={profile.name ?? ""}
          key={profile.name ?? ""}
          placeholder="your name"
          onBlur={(e) => {
            const name = e.target.value.trim() || null;
            if (name !== profile.name) save({ name, facts: profile.facts });
          }}
          className="min-w-0 flex-1 rounded-lg border border-line bg-bg px-2 py-1 outline-none focus:border-accent/60"
        />
      </label>

      {profile.facts.length === 0 ? (
        <p className="text-[12px] text-faint">
          Nothing yet. Subject 74 picks things up as you talk (your studies, plans, people, preferences), or tell her
          &ldquo;remember that…&rdquo;.
        </p>
      ) : (
        <ul className="space-y-1">
          {profile.facts.map((f, i) => (
            <li key={`${i}-${f}`} className="group flex items-start gap-2 text-[13px] text-ink">
              <span className="mt-1.5 size-1 shrink-0 rounded-full bg-accent" />
              <span className="flex-1">{f}</span>
              <button
                onClick={() => save({ name: profile.name, facts: profile.facts.filter((_, j) => j !== i) })}
                className="text-faint opacity-60 transition hover:text-danger group-hover:opacity-100"
                title="Forget this"
                aria-label={`Forget: ${f}`}
              >
                <X className="size-3.5" />
              </button>
            </li>
          ))}
        </ul>
      )}

      <form
        className="flex items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          const fact = draft.trim();
          if (!fact) return;
          setDraft("");
          save({ name: profile.name, facts: [...profile.facts, fact] });
        }}
      >
        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="Add something to remember"
          className="min-w-0 flex-1 rounded-lg border border-line bg-bg px-2 py-1 text-[13px] outline-none focus:border-accent/60"
        />
        <button
          disabled={!draft.trim()}
          className="rounded-lg border border-line p-1.5 text-muted transition hover:text-ink disabled:opacity-40"
          aria-label="Add"
        >
          <Plus className="size-3.5" />
        </button>
      </form>
      {profile.updated_at && <p className="text-[11px] text-faint">Updated {shortDate(profile.updated_at)}</p>}
    </div>
  );
}
