"use client";

import { ArrowUp, Paperclip, Square } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { cn } from "@/lib/util";

type Props = {
  streaming: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
  onAttach: (files: File[]) => void;
  autoFocusKey?: string | null;
};

export function Composer({ streaming, onSend, onStop, onAttach, autoFocusKey }: Props) {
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
          placeholder="Ask about your documents, notes or anything you've told me…"
          className="block max-h-60 w-full resize-none bg-transparent px-4 pt-3.5 pb-1 text-[15px] leading-relaxed outline-none placeholder:text-faint"
        />
        <div className="flex items-center justify-between px-2.5 pb-2.5">
          <button
            type="button"
            onClick={() => fileRef.current?.click()}
            className="inline-flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-[13px] text-muted transition hover:bg-elev hover:text-ink"
            title="Add files to Jarvis's knowledge"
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
          <div className="flex items-center gap-3">
            <span className="hidden text-[11px] text-faint sm:inline">
              <kbd className="font-sans">Enter</kbd> to send · <kbd className="font-sans">Shift+Enter</kbd> new line ·{" "}
              <kbd className="font-sans">Ctrl K</kbd> search
            </span>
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
