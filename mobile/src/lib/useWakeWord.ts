import { ExpoSpeechRecognitionModule, useSpeechRecognitionEvent } from 'expo-speech-recognition';
import { useCallback, useEffect, useRef, useState } from 'react';

/** "Subject 74", "hey subject seventy-four, what's ...", "subjects 7 4" — the rest of the sentence is the opening line. */
const WAKE = /\bsubjects?\s*[-,]?\s*(?:7\s*4|seventy[\s-]*four|70[\s-]*four)\b[\s,.!?:;-]*(.*)$/i;

/** After the name, wait this long for the rest of the sentence before calling. */
const SETTLE_MS = 1100;
/** Long transcripts with no name in them: restart the recognizer to keep matching cheap and fresh. */
const MAX_CHARS = 280;
const FATAL = new Set(['not-allowed', 'service-not-allowed', 'language-not-supported', 'audio-capture']);

export function matchWake(transcript: string): string | null {
  const m = WAKE.exec(transcript);
  return m ? m[1].trim() : null;
}

type Options = {
  /** Listen only while true (pref on, app in front, no call/dictation running). */
  enabled: boolean;
  /** Called once per wake with whatever was said after the name ("" if nothing). */
  onWake: (opening: string) => void;
};

/**
 * Hands-free "Subject 74" wake word on the phone's own speech recognizer (on-device when
 * supported). It stops the recognizer before handing over, so the call gets the microphone.
 */
export function useWakeWord({ enabled, onWake }: Options) {
  const [listening, setListening] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const enabledRef = useRef(enabled);
  const runningRef = useRef(false);
  const firedRef = useRef(false);
  const fatalRef = useRef(false);
  const failures = useRef(0);
  const settleTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const restartTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pending = useRef<string | null>(null);
  const onWakeRef = useRef(onWake);
  useEffect(() => {
    onWakeRef.current = onWake;
  }, [onWake]);

  const clearTimers = () => {
    if (settleTimer.current) clearTimeout(settleTimer.current);
    if (restartTimer.current) clearTimeout(restartTimer.current);
    settleTimer.current = null;
    restartTimer.current = null;
  };

  const begin = useCallback(async () => {
    if (!enabledRef.current || runningRef.current || fatalRef.current) return;
    try {
      if (!ExpoSpeechRecognitionModule.isRecognitionAvailable()) {
        fatalRef.current = true;
        setError('Speech recognition is not available on this device.');
        return;
      }
      const perm = await ExpoSpeechRecognitionModule.requestPermissionsAsync();
      if (!perm.granted) {
        fatalRef.current = true;
        setError('Allow microphone and speech recognition in Settings to use "Subject 74".');
        return;
      }
      if (!enabledRef.current || runningRef.current) return;
      runningRef.current = true;
      firedRef.current = false;
      pending.current = null;
      ExpoSpeechRecognitionModule.start({
        lang: 'en-US',
        interimResults: true,
        continuous: true,
        maxAlternatives: 1,
        addsPunctuation: false,
        contextualStrings: ['Subject 74', 'Subject seventy-four', 'hey Subject 74'],
        requiresOnDeviceRecognition: ExpoSpeechRecognitionModule.supportsOnDeviceRecognition(),
        iosTaskHint: 'confirmation',
      });
    } catch (e) {
      runningRef.current = false;
      setError((e as Error).message ?? String(e));
    }
  }, []);

  const scheduleRestart = useCallback(
    (ms: number) => {
      if (restartTimer.current) clearTimeout(restartTimer.current);
      restartTimer.current = setTimeout(() => {
        restartTimer.current = null;
        begin();
      }, ms);
    },
    [begin],
  );

  const fire = useCallback((opening: string) => {
    if (firedRef.current) return;
    firedRef.current = true;
    clearTimers();
    pending.current = null;
    ExpoSpeechRecognitionModule.abort();
    // Let the recognizer release the mic / audio session before the call takes it.
    setTimeout(() => onWakeRef.current(opening), 300);
  }, []);

  useSpeechRecognitionEvent('start', () => {
    runningRef.current = true;
    setListening(true);
  });

  useSpeechRecognitionEvent('end', () => {
    runningRef.current = false;
    setListening(false);
    if (enabledRef.current && !firedRef.current && !fatalRef.current) {
      scheduleRestart(Math.min(400 * 2 ** failures.current, 15000));
    }
  });

  useSpeechRecognitionEvent('result', (ev) => {
    if (firedRef.current) return;
    failures.current = 0;
    setError(null);
    const text = ev.results[0]?.transcript ?? '';
    const opening = matchWake(text);
    if (opening === null) {
      if (text.length > MAX_CHARS) ExpoSpeechRecognitionModule.stop(); // 'end' restarts it
      return;
    }
    if (ev.isFinal) return fire(opening);
    // Interim match: wait for the sentence to settle (each new word resets the timer).
    pending.current = opening;
    if (settleTimer.current) clearTimeout(settleTimer.current);
    settleTimer.current = setTimeout(() => fire(pending.current ?? opening), SETTLE_MS);
  });

  useSpeechRecognitionEvent('error', (ev) => {
    if (ev.error === 'aborted') return; // we stopped it
    if (FATAL.has(ev.error)) {
      fatalRef.current = true;
      setError(
        ev.error === 'audio-capture'
          ? 'The microphone is busy, so "Subject 74" is paused.'
          : `"Subject 74" can't listen: ${ev.message || ev.error}`,
      );
      return;
    }
    // no-speech / speech-timeout / network / busy: the 'end' that follows restarts with backoff.
    if (ev.error !== 'no-speech' && ev.error !== 'speech-timeout') failures.current += 1;
  });

  useEffect(() => {
    enabledRef.current = enabled;
    if (enabled) {
      // A fresh enable (or coming back from a call) clears earlier failures; the delay lets
      // the call's audio session wind down first.
      fatalRef.current = false;
      failures.current = 0;
      firedRef.current = false;
      scheduleRestart(700);
    } else {
      clearTimers();
      pending.current = null;
      if (runningRef.current) ExpoSpeechRecognitionModule.abort();
      runningRef.current = false;
      setListening(false);
    }
  }, [enabled, scheduleRestart]);

  useEffect(
    () => () => {
      clearTimers();
      if (runningRef.current) ExpoSpeechRecognitionModule.abort();
    },
    [],
  );

  return { listening, error };
}
