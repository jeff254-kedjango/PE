// The microphone, in one place. Every MediaStream the shop floor opens (a voice note being
// recorded, a call) is acquired and released HERE, so that one visible indicator can tell the
// truth: it is shown for exactly as long as any audio track acquired here is live, and it goes
// away only when those tracks have been stopped.
//
// Consent is remembered in memory only, for the life of the chat window / console ("asked once per
// window session"); it is never written to storage, and `resetMicConsent` forgets it.
import { useSyncExternalStore } from 'react';

interface MicState {
  live: number;            // streams with a live audio track
  since: number | null;    // Date.now() when the first of them was acquired
}

let state: MicState = { live: 0, since: null };
const streams = new Set<MediaStream>();
const listeners = new Set<() => void>();
let consented = false;

function publish(): void {
  const live = streams.size;
  state = { live, since: live === 0 ? null : (state.since ?? Date.now()) };
  listeners.forEach((l) => l());
}

export function micConsentGiven(): boolean {
  return consented;
}

export function giveMicConsent(): void {
  consented = true;
}

export function resetMicConsent(): void {
  consented = false;
}

/** Ask the browser for the microphone. Call ONLY after the user accepted the consent dialog. */
export async function acquireMic(): Promise<MediaStream> {
  if (!consented) throw new Error('microphone-consent-required');
  if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
    throw new Error('microphone-unavailable');
  }
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  streams.add(stream);
  publish();
  return stream;
}

/** Stop every track of the stream; the indicator follows. Safe to call twice. */
export function releaseMic(stream: MediaStream | null | undefined): void {
  if (!stream) return;
  try {
    stream.getTracks().forEach((t) => t.stop());
  } catch {
    /* already gone */
  }
  if (streams.delete(stream)) publish();
}

const subscribe = (l: () => void) => {
  listeners.add(l);
  return () => {
    listeners.delete(l);
  };
};
const snapshot = () => state;

/** `{live, since}` — live > 0 while any microphone track acquired here has not been stopped. */
export function useMicState(): MicState {
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}

/** Tests only: stop everything and forget consent. */
export function resetMicForTests(): void {
  Array.from(streams).forEach((s) => releaseMic(s));
  streams.clear();
  consented = false;
  publish();
}
