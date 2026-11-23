"use client";

import { ConnectionState, type Participant, Room, RoomEvent, Track } from "livekit-client";
import { useCallback, useEffect, useRef, useState } from "react";
import type { Api, Stage } from "./api";

export type AgentState = "connecting" | "initializing" | "listening" | "thinking" | "speaking" | "idle" | "disconnected";
/** A live transcript line from the call; replaced by the saved messages once the turn is done. */
export type CallLine = { id: string; who: "you" | "subject74"; text: string; final: boolean; at: number };

const TOPIC = "subject74";

type Options = {
  api: Api;
  /** The voice agent started or continued this conversation (spoken turns are saved like typed ones). */
  onConversation: (id: string, title?: string) => void;
  /** A spoken turn finished and was saved: reload the chat. Resolves once it's reloaded. */
  onTurn: () => Promise<unknown> | void;
};

/**
 * A live voice call that runs *inside* the chat: no overlay, the composer stays usable, spoken
 * turns stream into the message list, and the agent follows whichever conversation is open.
 */
export function useVoiceCall({ api, onConversation, onTurn }: Options) {
  const [active, setActive] = useState(false);
  const [state, setState] = useState<AgentState>("connecting");
  const [stage, setStage] = useState<Stage | null>(null);
  const [toolLabel, setToolLabel] = useState<string | null>(null);
  const [lines, setLines] = useState<CallLine[]>([]);
  const [muted, setMuted] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [speechOut, setSpeechOut] = useState(true);
  const [ending, setEnding] = useState(false);

  const roomRef = useRef<Room | null>(null);
  const audioEl = useRef<HTMLDivElement | null>(null);
  /** Callback ref for the (hidden) element that plays her voice. */
  const audioRef = useCallback((el: HTMLDivElement | null) => {
    audioEl.current = el;
  }, []);
  const linesRef = useRef<CallLine[]>([]);
  const dismissed = useRef(new Set<string>()); // lines already replaced by saved messages
  const cbs = useRef({ onConversation, onTurn });
  useEffect(() => {
    cbs.current = { onConversation, onTurn };
  }, [onConversation, onTurn]);
  useEffect(() => {
    linesRef.current = lines;
  }, [lines]);

  const end = useCallback(() => {
    roomRef.current?.disconnect();
    roomRef.current = null;
    setActive(false);
    setLines([]);
    setStage(null);
    setToolLabel(null);
    setEnding(false);
    setMuted(false);
    dismissed.current.clear();
  }, []);

  useEffect(
    () => () => {
      roomRef.current?.disconnect();
    },
    [],
  );

  const upsert = useCallback((id: string, who: CallLine["who"], text: string, final: boolean) => {
    if (dismissed.current.has(id)) return;
    setLines((ls) => {
      const i = ls.findIndex((l) => l.id === id);
      if (i === -1) return [...ls, { id, who, text, final, at: Date.now() }];
      const next = ls.slice();
      next[i] = { ...next[i], text, final };
      return next;
    });
  }, []);

  /** The turn is saved: reload the chat, then drop the live lines it replaces. */
  const turnDone = useCallback(() => {
    const replaced = linesRef.current.filter((l) => l.who === "subject74" || l.final).map((l) => l.id);
    replaced.forEach((id) => dismissed.current.add(id));
    Promise.resolve(cbs.current.onTurn())
      .catch(() => {})
      .finally(() => setLines((ls) => ls.filter((l) => !replaced.includes(l.id))));
  }, []);

  const start = useCallback(
    async (conversationId: string | null) => {
      if (roomRef.current) return;
      setActive(true);
      setState("connecting");
      setError(null);
      setLines([]);
      dismissed.current.clear();
      const room = new Room({ adaptiveStream: true, dynacast: true });
      roomRef.current = room;

      const readAgentState = (p: Participant) => {
        const s = p.attributes["lk.agent.state"] as AgentState | undefined;
        if (s) setState(s);
        if (s === "listening") {
          setStage(null);
          setToolLabel(null);
        }
      };

      room
        .on(RoomEvent.TrackSubscribed, (track) => {
          if (track.kind !== Track.Kind.Audio) return;
          const el = track.attach();
          (audioEl.current ?? document.body).appendChild(el);
        })
        .on(RoomEvent.TrackUnsubscribed, (track) => track.detach().forEach((el) => el.remove()))
        .on(RoomEvent.ParticipantAttributesChanged, (_changed, p) => readAgentState(p))
        .on(RoomEvent.ParticipantConnected, (p) => {
          setState((s) => (s === "connecting" ? "initializing" : s));
          readAgentState(p);
        })
        .on(RoomEvent.DataReceived, (payload, _p, _kind, topic) => {
          if (topic !== TOPIC) return;
          try {
            const { event, data } = JSON.parse(new TextDecoder().decode(payload));
            if (event === "meta") cbs.current.onConversation(data.conversation_id, data.title);
            else if (event === "status") {
              setStage(data.stage);
              setToolLabel(data.stage === "tool" ? (data.label ?? null) : null);
            } else if (event === "done") {
              setStage(null);
              setToolLabel(null);
              turnDone();
            } else if (event === "end") {
              // She said goodbye back: hang up once her last words have played.
              setEnding(true);
              setTimeout(() => {
                turnDone();
                end();
              }, 1200);
            } else if (event === "ready") setSpeechOut(Boolean(data.tts));
            else if (event === "error") setError(data.detail || data.message || "Something went wrong");
          } catch {
            /* not ours */
          }
        })
        .on(RoomEvent.Disconnected, () => setState("disconnected"));

      // Live transcripts of both sides (LiveKit Agents publishes them as text streams).
      room.registerTextStreamHandler("lk.transcription", async (reader, participant) => {
        const who: CallLine["who"] = participant.identity === room.localParticipant.identity ? "you" : "subject74";
        const id = reader.info.attributes?.["lk.segment_id"] ?? reader.info.id;
        let text = "";
        for await (const chunk of reader) {
          text += chunk;
          upsert(id, who, text, false);
        }
        upsert(id, who, text, true);
      });

      try {
        const session = await api.voiceSession(conversationId);
        if (roomRef.current !== room) return;
        setSpeechOut(session.tts);
        await room.connect(session.url, session.token);
        if (roomRef.current !== room) return room.disconnect();
        await room.localParticipant.setMicrophoneEnabled(true);
        await room.startAudio().catch(() => {});
        setState((s) => (s === "connecting" ? "initializing" : s));
        room.remoteParticipants.forEach(readAgentState);
      } catch (e) {
        if (roomRef.current !== room) return;
        setError(
          (e as Error).message.includes("Failed to fetch") || room.state === ConnectionState.Disconnected
            ? "Couldn't connect the call. Are `uv run subject74 livekit` and `uv run subject74 voice-agent` running?"
            : (e as Error).message,
        );
        setState("disconnected");
      }
    },
    [api, upsert, turnDone, end],
  );

  /** Spoken turns go to this conversation from now on (null: the next one starts a new chat). */
  const followConversation = useCallback((conversationId: string | null) => {
    const room = roomRef.current;
    if (!room || room.state !== ConnectionState.Connected) return;
    const payload = new TextEncoder().encode(JSON.stringify({ event: "conversation", data: { conversation_id: conversationId } }));
    room.localParticipant.publishData(payload, { reliable: true, topic: TOPIC }).catch(() => {});
  }, []);

  const toggleMute = useCallback(async () => {
    const room = roomRef.current;
    if (!room) return;
    await room.localParticipant.setMicrophoneEnabled(muted);
    setMuted(!muted);
  }, [muted]);

  return { active, state, stage, toolLabel, lines, muted, error, speechOut, ending, audioRef, start, end, toggleMute, followConversation };
}

export type VoiceCall = ReturnType<typeof useVoiceCall>;
