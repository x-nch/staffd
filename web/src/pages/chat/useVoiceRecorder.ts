import { useCallback, useEffect, useRef, useState } from "react";
import { api, describeError } from "../../api";

export interface VoiceRecorder {
  supported: boolean;
  recording: boolean;
  /** Seconds since recording started. */
  elapsed: number;
  transcribing: boolean;
  error: string | null;
  toggle: () => void;
}

function recorderSupported(): boolean {
  return (
    typeof navigator !== "undefined" &&
    navigator.mediaDevices !== undefined &&
    typeof MediaRecorder !== "undefined"
  );
}

function micError(err: unknown): string {
  if (err instanceof DOMException) {
    switch (err.name) {
      case "NotAllowedError":
      case "SecurityError":
        return "microphone permission denied";
      case "NotFoundError":
        return "no microphone found";
      default:
        return `microphone error: ${err.message}`;
    }
  }
  return describeError(err);
}

/**
 * MediaRecorder-based voice input: records on toggle, uploads the blob to
 * POST /audio/transcribe on stop, and hands the transcript back for review.
 */
export function useVoiceRecorder(onTranscript: (text: string) => void): VoiceRecorder {
  const [recording, setRecording] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [transcribing, setTranscribing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const startedRef = useRef(0);
  const disposedRef = useRef(false);
  const onTranscriptRef = useRef(onTranscript);
  onTranscriptRef.current = onTranscript;

  const releaseStream = useCallback(() => {
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
  }, []);

  const stopTimer = useCallback(() => {
    if (timerRef.current !== null) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const handleStop = useCallback(async (): Promise<void> => {
    const chunks = chunksRef.current;
    chunksRef.current = [];
    recorderRef.current = null;
    if (disposedRef.current || chunks.length === 0) return;
    const mime = chunks[0]?.type ?? "";
    const blob = new Blob(chunks, { type: mime === "" ? "audio/webm" : mime });
    setTranscribing(true);
    setError(null);
    try {
      const res = await api.transcribeAudio(blob);
      if (disposedRef.current) return;
      const text = res.text.trim();
      if (text === "") setError("no speech detected");
      else onTranscriptRef.current(text);
    } catch (err) {
      if (!disposedRef.current) setError(describeError(err));
    } finally {
      if (!disposedRef.current) setTranscribing(false);
    }
  }, []);

  const start = useCallback(async (): Promise<void> => {
    setError(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (disposedRef.current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      streamRef.current = stream;
      const recorder = new MediaRecorder(stream);
      chunksRef.current = [];
      recorder.ondataavailable = (event) => {
        if (event.data.size > 0) chunksRef.current.push(event.data);
      };
      recorder.onstop = () => {
        void handleStop();
      };
      recorder.start();
      recorderRef.current = recorder;
      startedRef.current = Date.now();
      setElapsed(0);
      setRecording(true);
      stopTimer();
      timerRef.current = setInterval(() => {
        setElapsed(Math.floor((Date.now() - startedRef.current) / 1000));
      }, 250);
    } catch (err) {
      setError(micError(err));
      releaseStream();
    }
  }, [handleStop, releaseStream, stopTimer]);

  const stop = useCallback((): void => {
    setRecording(false);
    stopTimer();
    const recorder = recorderRef.current;
    if (recorder !== null && recorder.state !== "inactive") recorder.stop();
    releaseStream();
  }, [releaseStream, stopTimer]);

  const toggle = useCallback((): void => {
    if (recording) stop();
    else void start();
  }, [recording, start, stop]);

  useEffect(() => {
    // StrictMode runs mount -> cleanup -> mount in dev; the cleanup marks the
    // hook disposed, so every (re)mount must clear it or recording never starts.
    disposedRef.current = false;
    return () => {
      disposedRef.current = true;
      stopTimer();
      releaseStream();
      const recorder = recorderRef.current;
      if (recorder !== null && recorder.state !== "inactive") recorder.stop();
    };
  }, [releaseStream, stopTimer]);

  return { supported: recorderSupported(), recording, elapsed, transcribing, error, toggle };
}
