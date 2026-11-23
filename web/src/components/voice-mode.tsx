"use client";

import { Mic, MicOff, PhoneOff } from "lucide-react";
import type { AgentState, VoiceCall } from "@/lib/use-voice-call";
import { cn } from "@/lib/util";
import { Orb } from "./orb";

const STATE_LABEL: Record<AgentState, string> = {
  connecting: "Connecting…",
  initializing: "Waking Subject 74 up…",
  idle: "On call",
  listening: "Listening",
  thinking: "Thinking…",
  speaking: "Speaking",
  disconnected: "Call ended",
};

/** The live call, docked above the composer. The conversation itself shows in the chat. */
export function CallBar({ call, audioRef }: { call: Omit<VoiceCall, "audioRef">; audioRef: VoiceCall["audioRef"] }) {
  const { state, stage, toolLabel, muted, error, speechOut, ending, toggleMute, end } = call;
  const hearing = [...call.lines].reverse().find((l) => l.who === "you" && !l.final);
  const busy = state === "thinking" || state === "speaking" || state === "connecting" || state === "initializing";
  const label = ending
    ? "Goodbye!"
    : muted
      ? "Muted"
      : state === "thinking" && stage === "tool" && toolLabel
        ? `${toolLabel}…`
        : state === "thinking" && stage === "searching"
          ? "Searching your knowledge…"
          : STATE_LABEL[state];

  return (
    <div className="mx-auto w-full max-w-3xl px-4 pb-2">
      <div ref={audioRef} hidden />
      <div className="flex items-center gap-3 rounded-2xl border border-accent/30 bg-accent-soft/60 px-3 py-2 fade-in">
        <div className={cn("shrink-0 transition-transform duration-300", state === "speaking" && "scale-110")}>
          <Orb size={26} busy={busy} />
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2 text-[13px] font-medium">
            {state === "listening" && !muted && <span className="size-1.5 animate-pulse rounded-full bg-ok" />}
            <span className={cn(busy && "shimmer")}>{label}</span>
          </div>
          <p className="truncate text-[12px] text-muted">
            {error ? (
              <span className="text-danger">{error}</span>
            ) : hearing ? (
              <>“{hearing.text}”</>
            ) : !speechOut ? (
              "Text replies only: set DEEPGRAM_API_KEY on the server for spoken answers."
            ) : (
              "Talk any time; you can keep typing too. Say “bye” to hang up."
            )}
          </p>
        </div>
        <button
          onClick={toggleMute}
          disabled={state === "disconnected"}
          className="flex size-9 shrink-0 items-center justify-center rounded-full bg-panel text-ink transition hover:opacity-80 disabled:opacity-40"
          aria-label={muted ? "Unmute" : "Mute"}
          title={muted ? "Unmute" : "Mute"}
        >
          {muted ? <MicOff className="size-4" /> : <Mic className="size-4" />}
        </button>
        <button
          onClick={end}
          className="flex size-9 shrink-0 items-center justify-center rounded-full bg-red-500 text-white transition hover:opacity-90"
          aria-label="End call"
          title="End call"
        >
          <PhoneOff className="size-4" />
        </button>
      </div>
    </div>
  );
}
