"use client";

import { Mic, MicOff, PhoneOff } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { ConnectionState, Participant, Room, RoomEvent, Track } from "livekit-client";
import type { Api, Citation } from "@/lib/api";
import { cn } from "@/lib/util";
import { Orb } from "./orb";

type AgentState = "connecting" | "initializing" | "listening" | "thinking" | "speaking" | "idle" | "disconnected";
type Line = { id: string; who: "you" | "yanna"; text: string; final: boolean };

const STATE_LABEL: Record<AgentState, string> = {
  connecting: "Connecting…",
  initializing: "Waking Yanna up…",
  idle: "Ready",
  listening: "Listening",
  thinking: "Searching your knowledge…",
  speaking: "Speaking",
  disconnected: "Disconnected",
};

type Props = {
  api: Api;
  conversationId: string | null;
  /** The voice agent started or continued this conversation (it's saved like a typed one). */
  onConversation: (id: string, title?: string) => void;
  onClose: () => void;
};

export function VoiceMode({ api, conversationId, onConversation, onClose }: Props) {
  const [state, setState] = useState<AgentState>("connecting");
  const [lines, setLines] = useState<Line[]>([]);
  const [citations, setCitations] = useState<Citation[]>([]);
  const [muted, setMuted] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [speechOut, setSpeechOut] = useState(true);
  const roomRef = useRef<Room | null>(null);
  const audioRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const onConversationRef = useRef(onConversation);
  useEffect(() => {
    onConversationRef.current = onConversation;
  }, [onConversation]);

  useEffect(() => {
    let cancelled = false;
    const room = new Room({ adaptiveStream: true, dynacast: true });
    roomRef.current = room;

    const upsert = (id: string, who: Line["who"], text: string, final: boolean) =>
      setLines((ls) => {
        const i = ls.findIndex((l) => l.id === id);
        if (i === -1) return [...ls, { id, who, text, final }];
        const next = ls.slice();
        next[i] = { ...next[i], text, final };
        return next;
      });

    const readAgentState = (p: Participant) => {
      const s = p.attributes["lk.agent.state"] as AgentState | undefined;
      if (s) setState(s);
    };

    room
      .on(RoomEvent.TrackSubscribed, (track) => {
        if (track.kind === Track.Kind.Audio && audioRef.current) {
          const el = track.attach();
          audioRef.current.appendChild(el);
        }
      })
      .on(RoomEvent.TrackUnsubscribed, (track) => track.detach().forEach((el) => el.remove()))
      .on(RoomEvent.ParticipantAttributesChanged, (_changed, p) => readAgentState(p))
      .on(RoomEvent.ParticipantConnected, (p) => {
        setState((s) => (s === "connecting" ? "initializing" : s));
        readAgentState(p);
      })
      .on(RoomEvent.DataReceived, (payload, _p, _kind, topic) => {
        if (topic !== "yanna") return;
        try {
          const { event, data } = JSON.parse(new TextDecoder().decode(payload));
          if (event === "meta") onConversationRef.current(data.conversation_id, data.title);
          else if (event === "done") setCitations(data.citations ?? []);
          else if (event === "sources") setCitations([]);
          else if (event === "ready") setSpeechOut(Boolean(data.tts));
          else if (event === "error") setError(data.detail || data.message || "Something went wrong");
        } catch {
          /* not ours */
        }
      })
      .on(RoomEvent.Disconnected, () => setState("disconnected"));

    // Live transcripts of both sides (LiveKit Agents publishes them as text streams).
    room.registerTextStreamHandler("lk.transcription", async (reader, participant) => {
      const who: Line["who"] = participant.identity === room.localParticipant.identity ? "you" : "yanna";
      const id = reader.info.attributes?.["lk.segment_id"] ?? reader.info.id;
      let text = "";
      for await (const chunk of reader) {
        text += chunk;
        upsert(id, who, text, false);
      }
      upsert(id, who, text, true);
    });

    (async () => {
      try {
        const session = await api.voiceSession(conversationId);
        if (cancelled) return;
        setSpeechOut(session.tts);
        await room.connect(session.url, session.token);
        if (cancelled) return room.disconnect();
        await room.localParticipant.setMicrophoneEnabled(true);
        await room.startAudio().catch(() => {});
        setState((s) => (s === "connecting" ? "initializing" : s));
        room.remoteParticipants.forEach(readAgentState);
      } catch (e) {
        if (!cancelled) {
          setError(
            (e as Error).message.includes("Failed to fetch") || room.state === ConnectionState.Disconnected
              ? `Couldn't connect to LiveKit. Is \`uv run yanna livekit\` running, and \`uv run yanna voice-agent\`? (${(e as Error).message})`
              : (e as Error).message,
          );
          setState("disconnected");
        }
      }
    })();

    return () => {
      cancelled = true;
      room.disconnect();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api]);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [lines]);

  const toggleMute = async () => {
    const room = roomRef.current;
    if (!room) return;
    await room.localParticipant.setMicrophoneEnabled(muted);
    setMuted(!muted);
  };

  const busy = state === "thinking" || state === "speaking" || state === "connecting" || state === "initializing";

  return (
    <div className="fixed inset-0 z-50 flex flex-col items-center bg-bg/95 backdrop-blur-sm">
      <div ref={audioRef} hidden />
      <div className="flex w-full max-w-2xl flex-1 flex-col items-center px-4 pt-14 pb-6">
        <div className={cn("transition-transform duration-500", state === "speaking" && "scale-110")}>
          <Orb size={120} busy={busy} />
        </div>
        <p className="mt-6 text-sm font-medium">{muted ? "Muted" : STATE_LABEL[state]}</p>
        {!speechOut && state !== "disconnected" && (
          <p className="mt-1 text-xs text-faint">Text replies only: set DEEPGRAM_API_KEY on the server for spoken answers.</p>
        )}
        {error && <p className="mt-3 max-w-md text-center text-xs text-red-500">{error}</p>}

        <div ref={scrollRef} className="mt-8 w-full flex-1 space-y-3 overflow-y-auto">
          {lines.length === 0 && state !== "disconnected" && (
            <p className="text-center text-sm text-faint">Ask anything about your documents, notes or past chats.</p>
          )}
          {lines.map((l) => (
            <div key={l.id} className={cn("flex", l.who === "you" ? "justify-end" : "justify-start")}>
              <p
                className={cn(
                  "max-w-[85%] rounded-2xl px-3.5 py-2 text-[15px] leading-relaxed",
                  l.who === "you" ? "bg-accent-soft text-ink" : "bg-panel text-ink",
                  !l.final && "opacity-70",
                )}
              >
                {l.text}
              </p>
            </div>
          ))}
          {citations.length > 0 && (
            <div className="flex flex-wrap gap-1.5 pt-1">
              {citations.map((c) => (
                <span key={c.n} className="rounded-md bg-elev px-2 py-0.5 text-[11px] text-muted" title={c.cited_text}>
                  [{c.n}] {c.title}
                  {c.pages.length ? ` · p. ${c.pages.join(", ")}` : ""}
                </span>
              ))}
            </div>
          )}
        </div>
      </div>

      <div className="flex items-center gap-4 pb-10">
        <button
          onClick={toggleMute}
          disabled={state === "disconnected"}
          className="flex size-12 items-center justify-center rounded-full bg-elev text-ink transition hover:opacity-80 disabled:opacity-40"
          aria-label={muted ? "Unmute" : "Mute"}
        >
          {muted ? <MicOff className="size-5" /> : <Mic className="size-5" />}
        </button>
        <button
          onClick={onClose}
          className="flex size-14 items-center justify-center rounded-full bg-red-500 text-white transition hover:opacity-90"
          aria-label="End voice conversation"
        >
          <PhoneOff className="size-5" />
        </button>
      </div>
    </div>
  );
}
