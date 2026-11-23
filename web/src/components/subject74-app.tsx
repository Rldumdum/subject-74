"use client";

import { BookOpen, Menu, Upload } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Api,
  ApiError,
  type ArtifactRef,
  type Citation,
  type Conversation,
  type Me,
  type Message,
  type SearchHit,
  type Source,
  type SourcePreview,
  type Stats,
} from "@/lib/api";
import { useVoiceCall } from "@/lib/use-voice-call";
import { cn, greeting, setApiKey, useApiKey } from "@/lib/util";
import { ArtifactViewer, downloadArtifact } from "./artifact-viewer";
import { CommandPalette } from "./command-palette";
import { Composer } from "./composer";
import { KeyGate } from "./key-gate";
import { AboutYou } from "./about-you";
import { KnowledgePanel, type UploadState } from "./knowledge-panel";
import { MessageView } from "./message";
import { Orb } from "./orb";
import { Sidebar } from "./sidebar";
import { SourceViewer, type ViewerItem } from "./source-viewer";
import { CallBar } from "./voice-mode";

type Panel = { type: "knowledge" } | { type: "viewer"; item: ViewerItem } | { type: "artifact"; id: string } | null;

export function Subject74App() {
  const key = useApiKey();
  if (key === undefined) {
    return (
      <div className="flex h-dvh items-center justify-center">
        <Orb size={40} busy />
      </div>
    );
  }
  if (!key) return <KeyGate />;
  return <Workspace key={key} apiKey={key} />;
}

function Workspace({ apiKey }: { apiKey: string }) {
  const api = useMemo(() => new Api(apiKey, () => setApiKey(null)), [apiKey]);

  const [me, setMe] = useState<Me | null>(null);
  const [stats, setStats] = useState<Stats | null>(null);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [loadingConversation, setLoadingConversation] = useState(false);
  const [streaming, setStreaming] = useState(false);
  const [sources, setSources] = useState<Source[]>([]);
  const [uploading, setUploading] = useState<UploadState[]>([]);
  const [panel, setPanel] = useState<Panel>(null);
  const [palette, setPalette] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [bootError, setBootError] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const activeIdRef = useRef<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickToBottom = useRef(true);
  // A spoken turn finished while a typed answer was streaming: reload once that's done.
  const reloadAfterStream = useRef<(() => void) | null>(null);

  useEffect(() => {
    activeIdRef.current = activeId;
  }, [activeId]);

  // ---- the call: runs inside the chat (no overlay); spoken turns are ordinary messages ----
  const reloadMessages = useCallback(async () => {
    const id = activeIdRef.current;
    api.conversations().then(setConversations).catch(() => {});
    if (!id) return;
    const load = async () => {
      const ms = await api.messages(id);
      if (activeIdRef.current === id) setMessages(ms);
    };
    if (abortRef.current) {
      // Don't replace a typed answer that's still streaming; catch up right after it.
      await new Promise<void>((resolve) => {
        reloadAfterStream.current = () => load().catch(() => {}).finally(resolve);
      });
    } else {
      await load();
    }
  }, [api]);

  const call = useVoiceCall({
    api,
    onConversation: (id, title) => {
      if (activeIdRef.current !== id) {
        activeIdRef.current = id;
        setActiveId(id);
      }
      setConversations((cs) =>
        cs.some((c) => c.id === id)
          ? cs
          : [{ id, title: title ?? "Voice conversation", created_at: new Date().toISOString(), updated_at: new Date().toISOString() }, ...cs],
      );
    },
    onTurn: reloadMessages,
  });
  const { active: inCall, followConversation } = call;

  // The call follows whichever conversation is open (or starts a new one after "New chat").
  useEffect(() => {
    if (inCall) followConversation(activeId);
  }, [inCall, activeId, followConversation]);

  const notify = useCallback((msg: string) => {
    setToast(msg);
    setTimeout(() => setToast((t) => (t === msg ? null : t)), 3500);
  }, []);

  const refreshLibrary = useCallback(async () => {
    const [s, st] = await Promise.all([api.sources(), api.stats()]);
    setSources(s);
    setStats(st);
  }, [api]);

  // initial load
  useEffect(() => {
    Promise.all([api.me(), api.conversations(), api.sources(), api.stats()])
      .then(([m, c, s, st]) => {
        setMe(m);
        // Merge: a chat started before this load finished must not be overwritten by the older list.
        setConversations((prev) => [...prev.filter((p) => !c.some((x) => x.id === p.id)), ...c]);
        setSources(s);
        setStats(st);
      })
      .catch((e: ApiError) => setBootError(e.message));
  }, [api]);

  // poll while documents are being indexed
  useEffect(() => {
    if (!sources.some((s) => s.status === "queued" || s.status === "processing")) return;
    const t = setTimeout(() => refreshLibrary().catch(() => {}), 1500);
    return () => clearTimeout(t);
  }, [sources, refreshLibrary]);

  // keep the newest message in view while streaming (or talking), unless the user scrolled up
  useEffect(() => {
    const el = scrollRef.current;
    if (el && stickToBottom.current) el.scrollTop = el.scrollHeight;
  }, [messages, call.lines]);

  // keyboard shortcuts
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPalette((p) => !p);
      } else if (e.key === "Escape" && !palette) {
        setPanel(null);
        setSidebarOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [palette]);

  const stop = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setStreaming(false);
    setMessages((ms) => ms.map((m) => (m.pending ? { ...m, pending: false, stage: null } : m)));
  }, []);

  const openConversation = useCallback(
    async (id: string) => {
      stop();
      setSidebarOpen(false);
      setActiveId(id);
      setMessages([]);
      setLoadingConversation(true);
      stickToBottom.current = true;
      try {
        setMessages(await api.messages(id));
      } catch (e) {
        notify((e as Error).message);
      } finally {
        setLoadingConversation(false);
      }
    },
    [api, stop, notify],
  );

  const newChat = useCallback(() => {
    stop();
    setActiveId(null);
    setMessages([]);
    setSidebarOpen(false);
  }, [stop]);

  const send = useCallback(
    async (text: string) => {
      if (abortRef.current) return;
      const stamp = Date.now();
      const aid = `a-${stamp}`;
      stickToBottom.current = true;
      setMessages((ms) => [
        ...ms,
        { id: `u-${stamp}`, role: "user", content: text, citations: [], created_at: new Date(stamp).toISOString() },
        { id: aid, role: "assistant", content: "", citations: [], pending: true, stage: "thinking", created_at: new Date(stamp + 1).toISOString() },
      ]);
      const patch = (fn: (m: Message) => Message) => setMessages((ms) => ms.map((m) => (m.id === aid ? fn(m) : m)));

      const ctrl = new AbortController();
      abortRef.current = ctrl;
      setStreaming(true);
      const startedIn = activeIdRef.current;
      try {
        for await (const ev of api.chat({ message: text, conversation_id: startedIn }, ctrl.signal)) {
          switch (ev.event) {
            case "meta":
              if (!startedIn) {
                const now = new Date().toISOString();
                setActiveId(ev.data.conversation_id);
                setConversations((cs) => [
                  { id: ev.data.conversation_id, title: ev.data.title, created_at: now, updated_at: now },
                  ...cs.filter((c) => c.id !== ev.data.conversation_id),
                ]);
              }
              break;
            case "status":
              patch((m) => ({ ...m, stage: ev.data.stage, toolLabel: ev.data.stage === "tool" ? (ev.data.label ?? null) : null }));
              break;
            case "artifact":
              patch((m) => ({ ...m, artifacts: [...(m.artifacts ?? []).filter((a) => a.id !== ev.data.id), ev.data] }));
              break;
            case "sources":
              patch((m) => ({ ...m, sources: ev.data.sources }));
              break;
            case "delta":
              patch((m) => ({ ...m, content: m.content + ev.data.text }));
              break;
            case "citation":
              patch((m) => ({ ...m, citations: [...m.citations, ev.data] }));
              break;
            case "done":
              patch((m) => ({
                ...m,
                pending: false,
                stage: null,
                toolLabel: null,
                citations: ev.data.citations,
                artifacts: ev.data.artifacts ?? m.artifacts,
                usage: ev.data.usage,
              }));
              setConversations((cs) => {
                const c = cs.find((x) => x.id === ev.data.conversation_id);
                return c ? [{ ...c, updated_at: new Date().toISOString() }, ...cs.filter((x) => x !== c)] : cs;
              });
              setTimeout(() => api.stats().then(setStats).catch(() => {}), 2500); // memory gets indexed
              break;
            case "error":
              patch((m) => ({ ...m, pending: false, stage: null, error: ev.data.message }));
              break;
          }
        }
      } catch (e) {
        patch((m) => ({ ...m, pending: false, stage: null, error: (e as Error).message }));
      } finally {
        if (abortRef.current === ctrl) abortRef.current = null;
        setStreaming(false);
        patch((m) => (m.pending ? { ...m, pending: false, stage: null } : m));
        const reload = reloadAfterStream.current;
        reloadAfterStream.current = null;
        reload?.();
      }
    },
    [api],
  );

  const retry = useCallback(() => {
    const lastUser = [...messages].reverse().find((m) => m.role === "user");
    if (!lastUser) return;
    setMessages((ms) => ms.slice(0, -2));
    send(lastUser.content);
  }, [messages, send]);

  const upload = useCallback(
    async (files: File[]) => {
      if (!files.length) return;
      setPanel((p) => (p?.type === "viewer" ? p : { type: "knowledge" }));
      for (const f of files) {
        setUploading((u) => [...u, { name: f.name, fraction: 0 }]);
        try {
          const s = await api.upload(f, (fraction) =>
            setUploading((u) => u.map((x) => (x.name === f.name ? { ...x, fraction } : x))),
          );
          if (s.duplicate) notify(`“${f.name}” is already in your knowledge.`);
        } catch (e) {
          notify(`${f.name}: ${(e as Error).message}`);
        } finally {
          setUploading((u) => u.filter((x) => x.name !== f.name));
        }
        refreshLibrary().catch(() => {}); // show each file's indexing as soon as it's uploaded
      }
      refreshLibrary().catch(() => {});
    },
    [api, notify, refreshLibrary],
  );

  const openCitation = useCallback((c: Citation) => {
    setPanel({
      type: "viewer",
      item: {
        sourceId: c.source_id,
        kind: c.source_kind,
        title: c.title,
        pages: c.pages,
        pageIndex: c.page_indexes?.[0],
        regions: c.regions,
        ocr: c.ocr,
        text: c.cited_text,
        label: `Source ${c.n}`,
        conversationId: c.conversation_id,
        at: c.at,
      },
    });
  }, []);

  const openPreview = useCallback((s: SourcePreview) => {
    setPanel({
      type: "viewer",
      item: {
        sourceId: s.source_id,
        kind: s.source_kind,
        title: s.title,
        pages: s.pages,
        pageIndex: s.page_indexes?.[0],
        regions: s.regions,
        text: s.snippet,
        label: "Retrieved passage",
        conversationId: s.conversation_id,
      },
    });
  }, []);

  const openHit = useCallback((h: SearchHit) => {
    setPalette(false);
    setPanel({
      type: "viewer",
      item: { sourceId: h.source_id, kind: h.kind, title: h.title, pages: h.pages, pageIndex: h.page_indexes?.[0], text: h.snippet, label: "Search result" },
    });
  }, []);

  const openArtifact = useCallback((a: ArtifactRef) => setPanel({ type: "artifact", id: a.id }), []);
  const saveArtifact = useCallback(
    (a: ArtifactRef) => downloadArtifact(api, a.id).catch((e) => notify((e as Error).message)),
    [api, notify],
  );

  const active = conversations.find((c) => c.id === activeId);
  const readyDocs = sources.filter((s) => s.kind !== "conversation" && s.status === "ready");

  // The call's live transcript, shown in the chat until the turn is saved and reloaded.
  // She speaks sentence by sentence (each its own segment): one bubble per speaker turn.
  const liveMessages: Message[] = [];
  for (const l of call.lines) {
    const role = l.who === "you" ? "user" : "assistant";
    const prev = liveMessages[liveMessages.length - 1];
    if (prev && prev.role === role) {
      prev.content = `${prev.content.trimEnd()} ${l.text.trimStart()}`;
      prev.pending = prev.pending || !l.final;
    } else {
      liveMessages.push({
        id: `live-${l.id}`,
        role,
        content: l.text,
        citations: [],
        voice: true,
        live: true,
        pending: !l.final,
        created_at: new Date(l.at).toISOString(),
      });
    }
  }
  const lastLive = call.lines[call.lines.length - 1];
  if (inCall && call.state === "thinking" && lastLive?.who === "you") {
    liveMessages.push({
      id: "live-thinking",
      role: "assistant",
      content: "",
      citations: [],
      live: true,
      pending: true,
      stage: call.stage ?? "thinking",
      toolLabel: call.toolLabel,
      created_at: new Date().toISOString(),
    });
  }
  // In time order: a typed exchange during the call sits between the spoken lines around it.
  const at = (m: Message) => (m.created_at ? Date.parse(m.created_at) : Number.MAX_SAFE_INTEGER);
  const shown = liveMessages.length ? [...messages, ...liveMessages].sort((a, b) => at(a) - at(b)) : messages;

  if (bootError) {
    return (
      <div className="flex h-dvh flex-col items-center justify-center gap-4 px-6 text-center">
        <Orb size={44} />
        <p className="max-w-md text-muted">{bootError}</p>
        <div className="flex gap-2">
          <button onClick={() => location.reload()} className="rounded-lg bg-accent px-3 py-1.5 text-sm font-medium text-accent-ink">
            Retry
          </button>
          <button onClick={() => setApiKey(null)} className="rounded-lg border border-line px-3 py-1.5 text-sm">
            Change key
          </button>
        </div>
      </div>
    );
  }

  return (
    <div
      className="flex h-dvh overflow-hidden"
      onDragEnter={(e) => e.dataTransfer.types.includes("Files") && setDragging(true)}
      onDragOver={(e) => e.dataTransfer.types.includes("Files") && e.preventDefault()}
      onDrop={(e) => {
        if (!e.dataTransfer.files.length) return;
        e.preventDefault();
        setDragging(false);
        upload([...e.dataTransfer.files]);
      }}
    >
      {/* Sidebar */}
      <div
        className={cn(
          "fixed inset-y-0 left-0 z-40 transition-transform lg:static lg:translate-x-0",
          sidebarOpen ? "translate-x-0 shadow-2xl" : "-translate-x-full",
        )}
      >
        <Sidebar
          me={me}
          stats={stats}
          conversations={conversations}
          activeId={activeId}
          onSelect={openConversation}
          onNew={newChat}
          onRename={async (id, title) => {
            setConversations((cs) => cs.map((c) => (c.id === id ? { ...c, title } : c)));
            await api.rename(id, title).catch((e) => notify(e.message));
          }}
          onDelete={async (id) => {
            await api.deleteConversation(id).catch((e) => notify(e.message));
            setConversations((cs) => cs.filter((c) => c.id !== id));
            if (id === activeId) newChat();
            refreshLibrary().catch(() => {});
          }}
          onSearch={() => setPalette(true)}
          onSignOut={() => setApiKey(null)}
          onClose={() => setSidebarOpen(false)}
        />
      </div>
      {sidebarOpen && <div className="fixed inset-0 z-30 bg-black/30 lg:hidden" onClick={() => setSidebarOpen(false)} />}

      {/* Chat */}
      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center gap-2 border-b border-line px-4">
          <button onClick={() => setSidebarOpen(true)} className="rounded-md p-1.5 text-muted hover:bg-elev lg:hidden" aria-label="Open sidebar">
            <Menu className="size-4" />
          </button>
          <h1 className="truncate text-sm font-medium">{active?.title ?? "New chat"}</h1>
          <button
            onClick={() => setPanel((p) => (p?.type === "knowledge" ? null : { type: "knowledge" }))}
            className={cn(
              "ml-auto inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-[13px] transition",
              panel?.type === "knowledge" ? "bg-accent-soft text-accent" : "text-muted hover:bg-elev hover:text-ink",
            )}
          >
            <BookOpen className="size-4" /> Knowledge
            {stats && <span className="rounded-md bg-elev px-1.5 text-[11px] text-muted">{stats.documents}</span>}
          </button>
        </header>

        <div
          ref={scrollRef}
          onScroll={(e) => {
            const el = e.currentTarget;
            stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
          }}
          className="flex-1 overflow-y-auto"
        >
          {shown.length === 0 && !loadingConversation ? (
            <EmptyState
              name={me?.email.split("@")[0]}
              stats={stats}
              recentDocs={readyDocs.slice(0, 2).map((d) => d.title)}
              onAsk={send}
              onAddKnowledge={() => setPanel({ type: "knowledge" })}
            />
          ) : (
            <div className="mx-auto max-w-3xl space-y-7 px-4 pt-8 pb-10">
              {loadingConversation && (
                <div className="flex justify-center py-10">
                  <Orb size={28} busy />
                </div>
              )}
              {shown.map((m) => (
                <MessageView
                  key={m.id}
                  message={m}
                  onOpenCitation={openCitation}
                  onOpenSource={openPreview}
                  onOpenArtifact={openArtifact}
                  onDownloadArtifact={saveArtifact}
                  onRetry={m === messages[messages.length - 1] && m.error ? retry : undefined}
                />
              ))}
            </div>
          )}
        </div>

        {inCall && <CallBar call={call} audioRef={call.audioRef} />}
        <Composer
          streaming={streaming}
          inCall={inCall}
          onSend={send}
          onStop={stop}
          onAttach={upload}
          onTranscribe={async (audio) => (await api.transcribe(audio)).text}
          onVoiceMode={() => {
            stickToBottom.current = true;
            call.start(activeIdRef.current);
          }}
          onError={notify}
          autoFocusKey={activeId}
        />
      </main>

      {/* Right panel */}
      {panel && (
        <section className="fixed inset-0 z-40 flex flex-col bg-panel md:static md:z-auto md:w-[440px] md:shrink-0 md:border-l md:border-line">
          {panel.type === "knowledge" ? (
            <KnowledgePanel
              aboutYou={<AboutYou api={api} onError={notify} />}
              sources={sources}
              stats={stats}
              uploading={uploading}
              onUpload={upload}
              onAddNote={async (title, text) => {
                await api.addNote(title, text);
                await refreshLibrary();
              }}
              onDelete={async (id) => {
                await api.deleteSource(id).catch((e) => notify(e.message));
                refreshLibrary().catch(() => {});
              }}
              onReindex={async (id) => {
                await api.reindex(id).catch((e) => notify(e.message));
                refreshLibrary().catch(() => {});
              }}
              onOpen={(s) =>
                setPanel({
                  type: "viewer",
                  item: { sourceId: s.id, kind: s.kind, title: s.title, pages: [], text: "", label: "Document" },
                })
              }
              onClose={() => setPanel(null)}
            />
          ) : panel.type === "artifact" ? (
            <ArtifactViewer api={api} artifactId={panel.id} onClose={() => setPanel(null)} onError={notify} />
          ) : (
            <SourceViewer api={api} item={panel.item} onClose={() => setPanel(null)} onOpenConversation={openConversation} />
          )}
        </section>
      )}

      {palette && (
        <CommandPalette
          api={api}
          onClose={() => setPalette(false)}
          onPick={openHit}
          onAsk={(q) => {
            setPalette(false);
            send(q);
          }}
        />
      )}

      {dragging && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-bg/80 backdrop-blur-sm"
          onDragLeave={(e) => e.currentTarget === e.target && setDragging(false)}
        >
          <div className="pointer-events-none flex flex-col items-center gap-3 rounded-3xl border-2 border-dashed border-accent px-16 py-12 text-center">
            <Upload className="size-8 text-accent" />
            <div className="text-lg font-medium">Drop to add to Subject 74&apos;s knowledge</div>
            <div className="text-sm text-muted">PDF, Word, Markdown, text or images</div>
          </div>
        </div>
      )}

      {toast && (
        <div className="fixed bottom-24 left-1/2 z-50 -translate-x-1/2 rounded-xl bg-ink px-4 py-2 text-sm text-bg shadow-xl fade-in">
          {toast}
        </div>
      )}
    </div>
  );
}

function EmptyState({
  name,
  stats,
  recentDocs,
  onAsk,
  onAddKnowledge,
}: {
  name?: string;
  stats: Stats | null;
  recentDocs: string[];
  onAsk: (q: string) => void;
  onAddKnowledge: () => void;
}) {
  const suggestions = [
    ...recentDocs.map((t) => `Summarize “${t}”`),
    "What have we talked about recently?",
    "What do you know about me so far?",
    "What should I add to my knowledge base?",
  ].slice(0, 4);
  const empty = stats && stats.documents === 0 && stats.memories === 0;
  return (
    <div className="mx-auto flex min-h-full max-w-2xl flex-col items-center justify-center px-6 py-16 text-center">
      <Orb size={64} />
      <h2 className="mt-6 text-2xl font-semibold tracking-tight">
        {greeting()}
        {name ? `, ${name}` : ""}.
      </h2>
      <p className="mt-2 text-muted">
        {stats
          ? empty
            ? "I don't know anything yet. Give me documents or just tell me things, and I'll remember them."
            : `I know ${stats.documents} document${stats.documents === 1 ? "" : "s"} and ${stats.memories} memor${
                stats.memories === 1 ? "y" : "ies"
              } from our conversations. Answers come with sources.`
          : " "}
      </p>
      {empty ? (
        <button
          onClick={onAddKnowledge}
          className="mt-6 inline-flex items-center gap-2 rounded-xl bg-accent px-4 py-2.5 text-sm font-medium text-accent-ink hover:opacity-90"
        >
          <Upload className="size-4" /> Add your first document
        </button>
      ) : (
        <div className="mt-8 grid w-full gap-2 sm:grid-cols-2">
          {suggestions.map((s) => (
            <button
              key={s}
              onClick={() => onAsk(s)}
              className="rounded-xl border border-line bg-panel px-4 py-3 text-left text-sm text-muted transition hover:border-accent/50 hover:text-ink"
            >
              {s}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
