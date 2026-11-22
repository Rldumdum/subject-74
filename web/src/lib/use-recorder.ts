"use client";

import { useCallback, useEffect, useRef, useState } from "react";

export type RecorderState = "idle" | "recording" | "transcribing";

/** Microphone -> one compressed recording (webm/opus in Chromium/Firefox, mp4 in Safari). */
export function useRecorder(onRecorded: (audio: Blob) => Promise<void>, onError: (msg: string) => void) {
  const [state, setState] = useState<RecorderState>("idle");
  const [level, setLevel] = useState(0);
  const rec = useRef<MediaRecorder | null>(null);
  const stopMeter = useRef<() => void>(() => {});

  const start = useCallback(async () => {
    if (rec.current) return;
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    } catch {
      onError("Microphone permission was denied.");
      return;
    }
    const mime = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4"].find((m) => MediaRecorder.isTypeSupported(m));
    const r = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
    const parts: Blob[] = [];
    r.ondataavailable = (e) => e.data.size && parts.push(e.data);
    r.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      stopMeter.current();
      rec.current = null;
      setLevel(0);
      const blob = new Blob(parts, { type: r.mimeType });
      if (blob.size < 1200) {
        setState("idle");
        return; // a click, not speech
      }
      setState("transcribing");
      try {
        await onRecorded(blob);
      } finally {
        setState("idle");
      }
    };
    // input level meter, so it's obvious the mic is live
    const ctx = new AudioContext();
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 512;
    ctx.createMediaStreamSource(stream).connect(analyser);
    const buf = new Uint8Array(analyser.fftSize);
    let raf = 0;
    const tick = () => {
      analyser.getByteTimeDomainData(buf);
      let peak = 0;
      for (const v of buf) peak = Math.max(peak, Math.abs(v - 128));
      setLevel(Math.min(1, peak / 64));
      raf = requestAnimationFrame(tick);
    };
    tick();
    stopMeter.current = () => {
      cancelAnimationFrame(raf);
      ctx.close().catch(() => {});
    };
    rec.current = r;
    r.start();
    setState("recording");
  }, [onRecorded, onError]);

  const stop = useCallback(() => rec.current?.stop(), []);

  useEffect(() => () => rec.current?.stop(), []);

  return { state, level, start, stop };
}
