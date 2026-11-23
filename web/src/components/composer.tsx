"use client";

import { ArrowUp, AudioLines, Loader2, Mic, Paperclip, Square } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useRecorder } from "@/lib/use-recorder";
import { cn } from "@/lib/util";

type Props = {
  streaming: boolean;
  /** A call is on: Talk is already live (the composer still works for typing). */
  inCall?: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
  onAttach: (files: File[]) => void;
  /** Recorded speech -> text (Whisper). */
  onTranscribe: (audio: Blob) => Promise<string>;
  onVoiceMode: () => void;
  onError: (msg: string) => void;
  autoFocusKey?: string | null;
};

export function Composer({ streaming, inCall, onSend, onStop, onAttach, onTranscribe, onVoiceMode, onError, autoFocusKey }: Props) {
  const [value, setValue] = useState("");
  const ref = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    ref.current?.focus();
  }, [autoFocusKey]);

  const resize = () => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 240)}px`;
  };

  const onRecorded = useCallback(
    async (audio: Blob) => {
      try {
        const text = (await onTranscribe(audio)).trim();
        if (!text) return onError("I didn't catch any speech in that recording.");
        setValue((v) => (v.trim() ? `${v.trimEnd()} ${text}` : text));
        requestAnimationFrame(() => {
          resize();
          ref.current?.focus();
        });
      } catch (e) {
        onError((e as Error).message);
      }
    },
    [onTranscribe, onError],
  );
  const mic = useRecorder(onRecorded, onError);

  const submit = () => {
    const text = value.trim();
    if (!text || streaming) return;
    onSend(text);
    setValue("");
    requestAnimationFrame(resize);
  };

  return (
    <div className="mx-auto w-full max-w-3xl px-4 pb-4">
      <div className="rounded-2xl border border-line bg-panel shadow-lg shadow-black/5 transition focus-within:border-accent/50 focus-within:shadow-[0_0_0_4px_var(--accent-soft)]">
        <textarea
          ref={ref}
          rows={1}
          value={value}
          onChange={(e) => {
            setValue(e.target.value);
            resize();
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              submit();
            }
          }}
          placeholder={
            mic.state === "recording"
              ? "Listening… click the mic again when you're done"
              : mic.state === "transcribing"
                ? "Transcribing…"
                : "Ask about your documents, notes or anything you've told me…"
          }
          className="block max-h-60 w-full resize-none bg-transparent px-4 pt-3.5 pb-1 text-[15px] leading-relaxed outline-none placeholder:text-faint"
        />
        <div className="flex items-center justify-between px-2.5 pb-2.5">
          <button
            type="button"
            onClick={() => fileRef.current?.click()}
            className="inline-flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-[13px] text-muted transition hover:bg-elev hover:text-ink"
            title="Add files to Subject 74's knowledge"
          >
            <Paperclip className="size-4" /> Add files
          </button>
          <input
            ref={fileRef}
            type="file"
            multiple
            hidden
            accept=".pdf,.docx,.md,.markdown,.txt,.png,.jpg,.jpeg,.webp"
            onChange={(e) => {
              onAttach([...(e.target.files ?? [])]);
              e.target.value = "";
            }}
          />
          <div className="flex items-center gap-2">
            <span className="hidden text-[11px] text-faint sm:inline">
              <kbd className="font-sans">Enter</kbd> to send · <kbd className="font-sans">Shift+Enter</kbd> new line ·{" "}
              <kbd className="font-sans">Ctrl K</kbd> search
            </span>
            <button
              type="button"
              onClick={onVoiceMode}
              disabled={inCall}
              className={cn(
                "hidden items-center gap-1.5 rounded-lg px-2 py-1.5 text-[13px] transition sm:inline-flex",
                inCall ? "bg-accent-soft text-accent" : "text-muted hover:bg-elev hover:text-ink",
              )}
              title={inCall ? "You're on a call" : "Talk with Subject 74 (live voice, right here in the chat)"}
            >
              <AudioLines className="size-4" /> {inCall ? "On call" : "Talk"}
            </button>
            <button
              type="button"
              onClick={mic.state === "recording" ? mic.stop : mic.start}
              disabled={mic.state === "transcribing"}
              className={cn(
                "relative flex size-9 items-center justify-center rounded-xl transition",
                mic.state === "recording" ? "bg-red-500 text-white" : "text-muted hover:bg-elev hover:text-ink",
              )}
              style={mic.state === "recording" ? { boxShadow: `0 0 0 ${2 + mic.level * 8}px rgb(239 68 68 / 0.25)` } : undefined}
              aria-label={mic.state === "recording" ? "Stop recording" : "Dictate with your voice"}
              title={mic.state === "recording" ? "Stop and transcribe" : "Dictate (Whisper)"}
            >
              {mic.state === "transcribing" ? <Loader2 className="size-4 animate-spin" /> : <Mic className="size-4" />}
            </button>
            {streaming ? (
              <button
                type="button"
                onClick={onStop}
                className="flex size-9 items-center justify-center rounded-xl bg-ink text-bg transition hover:opacity-85"
                aria-label="Stop generating"
              >
                <Square className="size-3.5 fill-current" />
              </button>
            ) : (
              <button
                type="button"
                onClick={submit}
                disabled={!value.trim()}
                className={cn(
                  "flex size-9 items-center justify-center rounded-xl transition",
                  value.trim() ? "bg-accent text-accent-ink hover:opacity-90" : "bg-elev text-faint",
                )}
                aria-label="Send"
              >
                <ArrowUp className="size-4.5" strokeWidth={2.5} />
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
