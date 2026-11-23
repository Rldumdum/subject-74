"use client";

import { Check, LogOut, MessageSquare, PanelLeftClose, Pencil, Plus, Search, Trash2, X } from "lucide-react";
import { useMemo, useState } from "react";
import type { Conversation, Me, Stats } from "@/lib/api";
import { cn, groupConversations } from "@/lib/util";
import { Orb } from "./orb";

type Props = {
  me: Me | null;
  stats: Stats | null;
  conversations: Conversation[];
  activeId: string | null;
  onSelect: (id: string) => void;
  onNew: () => void;
  onRename: (id: string, title: string) => void;
  onDelete: (id: string) => void;
  onSearch: () => void;
  onSignOut: () => void;
  onClose: () => void;
};

export function Sidebar(p: Props) {
  const [filter, setFilter] = useState("");
  const groups = useMemo(() => {
    const f = filter.trim().toLowerCase();
    return groupConversations(f ? p.conversations.filter((c) => c.title.toLowerCase().includes(f)) : p.conversations);
  }, [p.conversations, filter]);

  return (
    <aside className="flex h-full w-72 flex-col border-r border-line bg-panel">
      <div className="flex items-center gap-2.5 px-4 pt-4 pb-3">
        <Orb size={22} />
        <span className="text-[15px] font-semibold tracking-tight">Subject 74</span>
        <button onClick={p.onClose} className="ml-auto rounded-md p-1 text-muted hover:bg-elev hover:text-ink lg:hidden" aria-label="Close sidebar">
          <PanelLeftClose className="size-4" />
        </button>
      </div>

      <div className="space-y-1.5 px-3">
        <button
          onClick={p.onNew}
          className="flex w-full items-center gap-2 rounded-xl bg-accent px-3 py-2 text-sm font-medium text-accent-ink transition hover:opacity-90"
        >
          <Plus className="size-4" /> New chat
        </button>
        <button
          onClick={p.onSearch}
          className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-sm text-muted transition hover:bg-elev hover:text-ink"
        >
          <Search className="size-4" /> Search knowledge
          <kbd className="ml-auto rounded border border-line px-1.5 text-[10px] text-faint">Ctrl K</kbd>
        </button>
      </div>

      <div className="px-3 pt-3">
        <input
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder="Filter conversations"
          className="w-full rounded-lg border border-line bg-bg px-2.5 py-1.5 text-[13px] outline-none placeholder:text-faint focus:border-accent/50"
        />
      </div>

      <nav className="mt-2 flex-1 overflow-y-auto px-2 pb-3">
        {groups.length === 0 && (
          <p className="px-3 py-6 text-center text-[13px] text-faint">
            {filter ? "No matches." : "Conversations you have will appear here, and Subject 74 will remember them."}
          </p>
        )}
        {groups.map(([label, items]) => (
          <div key={label} className="mt-3">
            <div className="px-2.5 pb-1 text-[11px] font-medium uppercase tracking-wider text-faint">{label}</div>
            {items.map((c) => (
              <ConversationRow
                key={c.id}
                conversation={c}
                active={c.id === p.activeId}
                onSelect={() => p.onSelect(c.id)}
                onRename={(t) => p.onRename(c.id, t)}
                onDelete={() => p.onDelete(c.id)}
              />
            ))}
          </div>
        ))}
      </nav>

      <div className="border-t border-line px-4 py-3">
        {p.stats && (
          <div className="mb-2 grid grid-cols-2 gap-2 text-[12px] text-muted">
            <span>
              <b className="font-semibold text-ink">{p.stats.documents}</b> documents
            </span>
            <span>
              <b className="font-semibold text-ink">{p.stats.memories}</b> memories
            </span>
          </div>
        )}
        <div className="flex items-center gap-2 text-[13px]">
          <span className="truncate text-muted">{p.me?.email}</span>
          <button onClick={p.onSignOut} className="ml-auto rounded-md p-1 text-faint hover:bg-elev hover:text-ink" title="Sign out">
            <LogOut className="size-4" />
          </button>
        </div>
      </div>
    </aside>
  );
}

function ConversationRow({
  conversation,
  active,
  onSelect,
  onRename,
  onDelete,
}: {
  conversation: Conversation;
  active: boolean;
  onSelect: () => void;
  onRename: (title: string) => void;
  onDelete: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(conversation.title);
  const [confirm, setConfirm] = useState(false);

  if (editing) {
    const save = () => {
      setEditing(false);
      if (title.trim() && title.trim() !== conversation.title) onRename(title.trim());
    };
    return (
      <div className="flex items-center gap-1 rounded-lg bg-elev px-2 py-1">
        <input
          autoFocus
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") save();
            if (e.key === "Escape") setEditing(false);
          }}
          onBlur={save}
          className="min-w-0 flex-1 bg-transparent text-[13px] outline-none"
        />
        <Check className="size-3.5 text-muted" />
      </div>
    );
  }

  return (
    <div
      onClick={onSelect}
      className={cn(
        "group flex cursor-pointer items-center gap-2 rounded-lg px-2.5 py-1.5 text-[13px] transition",
        active ? "bg-accent-soft text-ink" : "text-muted hover:bg-elev hover:text-ink",
      )}
    >
      <MessageSquare className={cn("size-3.5 shrink-0", active ? "text-accent" : "text-faint")} />
      <span className="min-w-0 flex-1 truncate">{conversation.title}</span>
      {confirm ? (
        <span className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
          <button onClick={onDelete} className="rounded px-1.5 text-[11px] font-medium text-danger hover:bg-danger/10">
            Delete
          </button>
          <button onClick={() => setConfirm(false)} className="rounded p-0.5 text-faint hover:text-ink" aria-label="Cancel">
            <X className="size-3.5" />
          </button>
        </span>
      ) : (
        <span className="hidden items-center gap-0.5 group-hover:flex" onClick={(e) => e.stopPropagation()}>
          <button
            onClick={() => {
              setTitle(conversation.title);
              setEditing(true);
            }}
            className="rounded p-1 text-faint hover:text-ink"
            aria-label="Rename"
          >
            <Pencil className="size-3" />
          </button>
          <button onClick={() => setConfirm(true)} className="rounded p-1 text-faint hover:text-danger" aria-label="Delete (Subject 74 forgets it)" title="Delete (Subject 74 forgets it)">
            <Trash2 className="size-3" />
          </button>
        </span>
      )}
    </div>
  );
}
