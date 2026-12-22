import { useCallback, useEffect, useRef, useState } from "react";
import { api, describeError } from "../../api";

/** Server-side cap on POST /audio/synthesize text. */
const MAX_TTS_CHARS = 2000;

export interface Speech {
  /** Key of the message currently being synthesized or played. */
  speakingKey: string | null;
  speak: (text: string, key: string) => void;
  stop: () => void;
  /** Last synthesis/playback error, muted-mono material - never thrown. */
  error: string | null;
}

/**
 * One-at-a-time text-to-speech playback. Synthesizes via POST /audio/synthesize,
 * plays the WAV from a blob URL, and revokes the URL when done or stopped.
 */
export function useSpeech(): Speech {
  const [speakingKey, setSpeakingKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const urlRef = useRef<string | null>(null);
  const requestRef = useRef(0);

  const stop = useCallback(() => {
    requestRef.current += 1;
    audioRef.current?.pause();
    audioRef.current = null;
    if (urlRef.current !== null) {
      URL.revokeObjectURL(urlRef.current);
      urlRef.current = null;
    }
    setSpeakingKey(null);
  }, []);

  const speak = useCallback(
    (text: string, key: string) => {
      stop();
      setError(null);
      const trimmed = text.trim();
      if (trimmed === "") return;
      const requestId = requestRef.current;
      setSpeakingKey(key);
      void (async () => {
        try {
          const blob = await api.synthesizeSpeech(trimmed.slice(0, MAX_TTS_CHARS));
          if (requestId !== requestRef.current) return; // stopped while synthesizing
          const url = URL.createObjectURL(blob);
          urlRef.current = url;
          const audio = new Audio(url);
          audioRef.current = audio;
          audio.onended = () => stop();
          audio.onerror = () => {
            setError("audio playback failed");
            stop();
          };
          try {
            await audio.play();
          } catch {
            setError("playback blocked - click the speaker button again");
            stop();
          }
        } catch (err) {
          if (requestId !== requestRef.current) return;
          setError(describeError(err));
          stop();
        }
      })();
    },
    [stop],
  );

  useEffect(() => () => stop(), [stop]);

  return { speakingKey, speak, stop, error };
}
