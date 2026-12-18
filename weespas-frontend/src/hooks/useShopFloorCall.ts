// useShopFloorCall — one live voice call, for either side (WP-C12).
//
// The server keeps the call's STATE and relays the two browsers' WebRTC signalling; audio flows
// browser ↔ browser and is never recorded. Only the customer starts a call:
//
//   customer: start() → mic → POST …/calls (ringing) → polls the call; when it is `accepted`:
//             RTCPeerConnection, local track, createOffer → POST signal{offer}; applies the
//             member's `answer` and `candidate`s.
//   member:   accept(call) → mic → POST …/accept → RTCPeerConnection, local track; on the
//             customer's `offer`: setRemoteDescription, createAnswer → POST signal{answer}.
//   both:     each ICE candidate → POST signal{candidate}; connectionState "connected" →
//             POST …/connected; "failed" → POST …/failed; end() → POST …/end.
//
// However the call stops (the button, the other side, a timeout seen in the polled state, the
// component unmounting), the peer connection is closed and every microphone track is stopped.
//
// The caller is responsible for the microphone CONSENT dialog: start()/accept() must only be
// called after it (acquireMic refuses otherwise).
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  acceptCall, callBase, callConnected, callEnd, callFailed, fetchIceConfig, readSignals, sendSignal, sfMessageOf,
  startCall, SF_LIVE_CALL_STATES,
  type SfCall, type SfSide, type SfSignal,
} from '../api/shopfloor';
import { acquireMic, releaseMic } from '../components/shopfloor/mic';

export const SIGNAL_POLL_MS = 300;
export const RING_POLL_MS = 1000;

export interface ShopFloorCall {
  /** The call this hook owns — live, or the final state of the one that just finished. */
  call: SfCall | null;
  muted: boolean;
  /** Date.now() when media started flowing (for the elapsed time), else null. */
  connectedAt: number | null;
  error: string | null;
  busy: boolean;
  /** Customer only. */
  start: (conversationId: string) => Promise<void>;
  /** Member only: take a ringing call. */
  accept: (call: SfCall) => Promise<void>;
  end: () => Promise<void>;
  toggleMute: () => void;
  /** Forget a finished call (hides the panel). */
  dismiss: () => void;
  /** Ref callback for the hidden <audio autoplay> that plays the other side. */
  remoteAudioRef: (el: HTMLAudioElement | null) => void;
}

const isLive = (call: SfCall | null | undefined) => !!call && SF_LIVE_CALL_STATES.includes(call.state);
const isActive = (call: SfCall | null | undefined) => !!call && (call.state === 'accepted' || call.state === 'connected');

export function useShopFloorCall(args: { token: string | null; side: SfSide; shopId?: string }): ShopFloorCall {
  const { side, shopId } = args;
  const tokenRef = useRef(args.token);
  tokenRef.current = args.token;

  const [call, setCallState] = useState<SfCall | null>(null);
  const [muted, setMuted] = useState(false);
  const [connectedAt, setConnectedAt] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const callRef = useRef<SfCall | null>(null);
  const baseRef = useRef('');
  const pcRef = useRef<RTCPeerConnection | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const remoteStreamRef = useRef<MediaStream | null>(null);
  const nextRef = useRef(0);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const generationRef = useRef(0);
  const remoteSetRef = useRef(false);
  const queuedCandidatesRef = useRef<RTCIceCandidateInit[]>([]);
  const connectedPostedRef = useRef(false);
  const settingUpRef = useRef(false);

  const setCall = useCallback((doc: SfCall | null) => {
    callRef.current = doc;
    setCallState(doc);
  }, []);

  /** Close the peer connection, stop the microphone, stop polling. */
  const teardown = useCallback(() => {
    generationRef.current += 1;
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    const pc = pcRef.current;
    pcRef.current = null;
    if (pc) {
      pc.onicecandidate = null;
      pc.ontrack = null;
      pc.onconnectionstatechange = null;
      try {
        pc.close();
      } catch {
        /* already closed */
      }
    }
    releaseMic(streamRef.current);
    streamRef.current = null;
    remoteStreamRef.current = null;
    if (audioRef.current) audioRef.current.srcObject = null;
    remoteSetRef.current = false;
    queuedCandidatesRef.current = [];
    connectedPostedRef.current = false;
    settingUpRef.current = false;
    nextRef.current = 0;
    setMuted(false);
    setConnectedAt(null);
  }, []);

  const finish = useCallback((doc: SfCall) => {
    teardown();
    setCall(doc);
  }, [teardown, setCall]);

  const signal = useCallback((message: SfSignal) => {
    const token = tokenRef.current;
    if (!token || !baseRef.current) return;
    sendSignal(token, baseRef.current, message).catch(() => undefined);
  }, []);

  const flushCandidates = useCallback(async (pc: RTCPeerConnection) => {
    const queued = queuedCandidatesRef.current;
    queuedCandidatesRef.current = [];
    for (const candidate of queued) {
      try {
        await pc.addIceCandidate(candidate);
      } catch {
        /* a candidate the browser cannot use */
      }
    }
  }, []);

  /** The peer connection, with the local track; the customer sends the offer. */
  const setupPeer = useCallback(async () => {
    if (pcRef.current || settingUpRef.current) return;
    const token = tokenRef.current;
    const stream = streamRef.current;
    if (!token || !stream) return;
    settingUpRef.current = true;
    const generation = generationRef.current;
    let iceServers: RTCIceServer[] = [];
    try {
      iceServers = (await fetchIceConfig(token)).ice_servers ?? [];
    } catch {
      /* no ICE servers: direct connection only */
    }
    if (generation !== generationRef.current) return;
    const pc = new RTCPeerConnection({ iceServers });
    pcRef.current = pc;
    stream.getTracks().forEach((track) => pc.addTrack(track, stream));
    pc.onicecandidate = (event) => {
      if (event.candidate) signal({ type: 'candidate', payload: event.candidate.toJSON() as Record<string, unknown> });
    };
    pc.ontrack = (event) => {
      const remote = event.streams?.[0] ?? new MediaStream([event.track]);
      remoteStreamRef.current = remote;
      if (audioRef.current) audioRef.current.srcObject = remote;
    };
    pc.onconnectionstatechange = () => {
      if (generation !== generationRef.current) return;
      const t = tokenRef.current;
      if (pc.connectionState === 'connected' && !connectedPostedRef.current) {
        connectedPostedRef.current = true;
        setConnectedAt(Date.now());
        if (t) {
          callConnected(t, baseRef.current)
            .then((doc) => {
              if (generation === generationRef.current) setCall(doc);
            })
            .catch(() => undefined);
        }
      } else if (pc.connectionState === 'failed') {
        const current = callRef.current;
        if (t) callFailed(t, baseRef.current).catch(() => undefined);
        setError('The call could not connect.');
        if (current) finish({ ...current, state: connectedPostedRef.current ? 'ended' : 'failed' });
      }
    };
    if (side === 'customer') {
      try {
        const offer = await pc.createOffer();
        await pc.setLocalDescription(offer);
        if (generation !== generationRef.current) return;
        signal({ type: 'offer', payload: { type: offer.type, sdp: offer.sdp } });
      } catch {
        const current = callRef.current;
        if (token) callFailed(token, baseRef.current).catch(() => undefined);
        setError('The call could not be set up.');
        if (current) finish({ ...current, state: 'failed' });
      }
    }
  }, [side, signal, finish, setCall]);

  const applySignal = useCallback(async (message: SfSignal) => {
    const pc = pcRef.current;
    if (!pc) return;
    try {
      if (message.type === 'answer' && side === 'customer') {
        await pc.setRemoteDescription(message.payload as unknown as RTCSessionDescriptionInit);
        remoteSetRef.current = true;
        await flushCandidates(pc);
      } else if (message.type === 'offer' && side === 'shop') {
        await pc.setRemoteDescription(message.payload as unknown as RTCSessionDescriptionInit);
        remoteSetRef.current = true;
        const answer = await pc.createAnswer();
        await pc.setLocalDescription(answer);
        signal({ type: 'answer', payload: { type: answer.type, sdp: answer.sdp } });
        await flushCandidates(pc);
      } else if (message.type === 'candidate') {
        const candidate = message.payload as RTCIceCandidateInit;
        if (remoteSetRef.current) await pc.addIceCandidate(candidate);
        else queuedCandidatesRef.current.push(candidate);
      }
    } catch {
      /* a signal the browser refuses: the connection state decides the call */
    }
  }, [side, signal, flushCandidates]);

  const poll = useCallback(async () => {
    timerRef.current = null;
    const token = tokenRef.current;
    const generation = generationRef.current;
    if (!token || !callRef.current) return;
    try {
      const result = await readSignals(token, baseRef.current, nextRef.current);
      if (generation !== generationRef.current) return;
      if (!isLive(result.call)) {
        finish(result.call);
        return;
      }
      // a `connected` already reported by this browser is not downgraded by a late read
      setCall(result.call);
      if (isActive(result.call)) {
        await setupPeer();
        if (generation !== generationRef.current) return;
        nextRef.current = result.next;
        for (const message of result.signals) await applySignal(message);
      }
    } catch {
      /* a missed poll: try again */
    }
    if (generation !== generationRef.current) return;
    timerRef.current = setTimeout(poll, isActive(callRef.current) ? SIGNAL_POLL_MS : RING_POLL_MS);
  }, [finish, setCall, setupPeer, applySignal]);

  const begin = useCallback((doc: SfCall, stream: MediaStream) => {
    streamRef.current = stream;
    baseRef.current = callBase(side, doc.id, shopId);
    nextRef.current = 0;
    setCall(doc);
    setError(null);
  }, [side, shopId, setCall]);

  const start = useCallback(async (conversationId: string) => {
    const token = tokenRef.current;
    if (!token || side !== 'customer' || isLive(callRef.current) || busy) return;
    setBusy(true);
    setError(null);
    let stream: MediaStream | null = null;
    try {
      stream = await acquireMic();
    } catch {
      setError('The microphone is not available, so the call was not started.');
      setBusy(false);
      return;
    }
    try {
      const doc = await startCall(token, conversationId);
      teardown();   // a previous, finished call's remains (there is no live one: checked above)
      begin(doc, stream);
      timerRef.current = setTimeout(poll, RING_POLL_MS);
    } catch (err) {
      releaseMic(stream);
      setError(sfMessageOf(err));
    } finally {
      setBusy(false);
    }

  }, [side, busy, begin, poll, teardown]);

  const accept = useCallback(async (ringing: SfCall) => {
    const token = tokenRef.current;
    if (!token || side !== 'shop' || !shopId || isLive(callRef.current) || busy) return;
    setBusy(true);
    setError(null);
    let stream: MediaStream | null = null;
    try {
      stream = await acquireMic();
    } catch {
      setError('The microphone is not available, so the call was not answered.');
      setBusy(false);
      return;
    }
    try {
      const doc = await acceptCall(token, shopId, ringing.id);
      teardown();
      begin(doc, stream);
      await setupPeer();
      timerRef.current = setTimeout(poll, SIGNAL_POLL_MS);
    } catch (err) {
      releaseMic(stream);
      setError(sfMessageOf(err));
    } finally {
      setBusy(false);
    }
  }, [side, shopId, busy, begin, poll, setupPeer, teardown]);

  const end = useCallback(async () => {
    const current = callRef.current;
    const token = tokenRef.current;
    const base = baseRef.current;
    if (!current) return;
    // the microphone and the connection stop NOW, whatever the server answers
    finish({ ...current, state: isLive(current) ? 'ended' : current.state });
    if (!token || !base || !isLive(current)) return;
    try {
      const doc = await callEnd(token, base);
      if (callRef.current?.id === doc.id) setCall(doc);
    } catch {
      /* the server settles it by its own timeouts */
    }
  }, [finish, setCall]);

  const toggleMute = useCallback(() => {
    const stream = streamRef.current;
    if (!stream) return;
    setMuted((was) => {
      const next = !was;
      stream.getAudioTracks().forEach((track) => {
        track.enabled = !next;
      });
      return next;
    });
  }, []);

  const dismiss = useCallback(() => {
    if (isLive(callRef.current)) return;
    setCall(null);
    setError(null);
  }, [setCall]);

  const remoteAudioRef = useCallback((el: HTMLAudioElement | null) => {
    audioRef.current = el;
    if (el && remoteStreamRef.current) el.srcObject = remoteStreamRef.current;
  }, []);

  // Leaving (the console page, the app): a live call is ended, nothing keeps the microphone.
  useEffect(() => () => {
    const current = callRef.current;
    const token = tokenRef.current;
    const base = baseRef.current;
    teardown();
    if (token && base && isLive(current)) callEnd(token, base).catch(() => undefined);
  }, [teardown]);

  return { call, muted, connectedAt, error, busy, start, accept, end, toggleMute, dismiss, remoteAudioRef };
}
