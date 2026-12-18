// ShopFloorThread — one conversation: its messages, composer and controls. The SAME component
// serves the customer's floating window and the shop-floor console; only `side` and the
// conversation prefix (`base`) differ.
//
// Consent rules enforced here:
//   * location — a dialog EVERY time; navigator.geolocation is touched only after "Share";
//     an indicator is visible while the position is being acquired and sent;
//   * microphone — a dialog once per window session (mic.ts); getUserMedia only after "Allow";
//     the microphone indicator (ui.tsx) is on for as long as any track is live.
import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  blockConversation, endConversation, fetchMessages, markRead, muteConversation, newClientId, reportConversation,
  sendAttachment, sendLocationMessage, sendTextMessage, sfMessageOf, unblockConversation, unmuteConversation,
  SF_REPORT_REASONS,
  type SfConversation, type SfMessage, type SfReportReason, type SfSide,
} from '../../api/shopfloor';
import { acquireMic, releaseMic } from './mic';
import { useMicConsent } from './MicConsent';
import { ShopFloorMessage } from './ShopFloorMessage';
import { formatElapsed, SfDialog, useNow } from './ui';
import './shopfloor.css';

export const MESSAGE_POLL_MS = 1000;
/** Every Nth poll re-reads the latest page, so the status of sent messages (delivered / read) moves. */
const STATUS_REFRESH_EVERY = 3;
export const VOICE_NOTE_MAX_MS = 120_000;
const IMAGE_TYPES = 'image/jpeg,image/png,image/webp';

export const SF_EMOJI: readonly string[] = [
  '😀', '😂', '😊', '😍', '🥰', '😉', '😎', '🤔',
  '😢', '😅', '🙏', '👍', '👎', '👏', '🙌', '👋',
  '❤️', '🔥', '✨', '🎉', '✅', '❌', '🛒', '📦',
];

interface Pending {
  clientId: string;
  kind: string;
  body: string | null;
  location?: SfMessage['location'];
  status: 'sending' | 'failed';
  error: string | null;
  run: (clientId: string) => Promise<SfMessage>;
}

function merge(list: SfMessage[], incoming: SfMessage[]): SfMessage[] {
  if (incoming.length === 0) return list;
  const byId = new Map(list.map((m) => [m.id, m] as const));
  for (const m of incoming) byId.set(m.id, m);
  return Array.from(byId.values()).sort((a, b) => a.seq - b.seq);
}

function pickRecorderType(): string | undefined {
  if (typeof MediaRecorder === 'undefined' || typeof MediaRecorder.isTypeSupported !== 'function') return undefined;
  return ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/ogg', 'audio/mp4'].find((t) =>
    MediaRecorder.isTypeSupported(t));
}

function extensionOf(type: string): string {
  if (type.includes('ogg')) return 'ogg';
  if (type.includes('mp4')) return 'm4a';
  if (type.includes('mpeg')) return 'mp3';
  return 'webm';
}

export interface ThreadProps {
  token: string;
  side: SfSide;
  /** conversationBase(side, conversation.id, shopId) */
  base: string;
  conversation: SfConversation;
  onConversation: (conversation: SfConversation) => void;
  announce?: (text: string) => void;
  /** Shown at the start of the thread's toolbar (the call button, the customer card…). */
  toolbar?: React.ReactNode;
  /** The microphone is in use by a call: voice notes wait. */
  micBusy?: boolean;
  /** The member may read but not reply. */
  readOnly?: boolean;
  testId?: string;
}

export const ShopFloorThread: React.FC<ThreadProps> = ({
  token, side, base, conversation, onConversation, announce, toolbar, micBusy = false, readOnly = false,
  testId = 'sf-thread',
}) => {
  const otherParty = side === 'customer' ? (conversation.shop?.name || 'this shop') : (conversation.customer?.label || 'this customer');
  const [messages, setMessages] = useState<SfMessage[]>([]);
  const [pending, setPending] = useState<Pending[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [text, setText] = useState('');
  const [emojiOpen, setEmojiOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [dialog, setDialog] = useState<null | 'location' | 'block' | 'report'>(null);
  const [locating, setLocating] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [actionBusy, setActionBusy] = useState(false);
  const [reportReason, setReportReason] = useState<SfReportReason>('spam');
  const [reportNote, setReportNote] = useState('');
  const [reportAlsoBlock, setReportAlsoBlock] = useState(false);
  const [recording, setRecording] = useState<{ startedAt: number } | null>(null);
  const [review, setReview] = useState<{ blob: Blob; durationMs: number; type: string } | null>(null);

  const messagesRef = useRef<SfMessage[]>([]);
  const readPosted = useRef(0);
  const onConversationRef = useRef(onConversation);
  onConversationRef.current = onConversation;
  const announceRef = useRef(announce);
  announceRef.current = announce;
  const otherRef = useRef(otherParty);
  otherRef.current = otherParty;
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const endRef = useRef<HTMLLIElement>(null);
  const menuButtonRef = useRef<HTMLButtonElement>(null);
  const recorderRef = useRef<{ recorder: MediaRecorder; stream: MediaStream; chunks: Blob[]; startedAt: number; timer: ReturnType<typeof setTimeout>; discard: boolean } | null>(null);
  const mounted = useRef(true);
  const mic = useMicConsent(otherParty);
  const nowMs = useNow(!!recording, 500);

  const applyMessages = useCallback((incoming: SfMessage[]) => {
    const next = merge(messagesRef.current, incoming);
    messagesRef.current = next;
    setMessages(next);
    const clientIds = new Set(incoming.map((m) => m.client_id).filter(Boolean) as string[]);
    if (clientIds.size) setPending((list) => list.filter((p) => !(clientIds.has(p.clientId) && p.status === 'sending')));
  }, []);

  // ---- polling ----
  useEffect(() => {
    mounted.current = true;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let ticks = 0;
    let first = true;
    messagesRef.current = [];
    readPosted.current = 0;
    setMessages([]);
    setPending([]);
    setLoaded(false);
    setLoadError(null);

    const tick = async () => {
      timer = null;
      const known = messagesRef.current;
      const last = known.length ? known[known.length - 1].seq : 0;
      const awaitingStatus = known.some((m) => m.mine && m.status !== null && m.status !== 'read' && m.status !== 'failed');
      const full = first || (awaitingStatus && ticks % STATUS_REFRESH_EVERY === 0);
      ticks += 1;
      try {
        const page = await fetchMessages(token, base, full ? 0 : last);
        if (stopped) return;
        const fresh = page.messages.filter((m) => !m.mine && m.seq > last);
        applyMessages(page.messages);
        onConversationRef.current(page.conversation);
        setLoaded(true);
        setLoadError(null);
        if (!first && fresh.length) announceRef.current?.(`New message from ${fresh[fresh.length - 1].sender?.name || otherRef.current}`);
        first = false;
        const all = messagesRef.current;
        const top = all.length ? all[all.length - 1].seq : 0;
        const unseen = all.some((m) => !m.mine && m.seq > Math.max(page.conversation.read_seq ?? 0, readPosted.current));
        if (unseen && top > readPosted.current) {
          readPosted.current = top;
          markRead(token, base, top).then((c) => {
            if (!stopped) onConversationRef.current(c);
          }).catch(() => undefined);
        }
      } catch (err) {
        if (stopped) return;
        if (first) setLoadError(sfMessageOf(err));
      }
      if (!stopped) timer = setTimeout(tick, MESSAGE_POLL_MS);
    };
    void tick();
    return () => {
      stopped = true;
      mounted.current = false;
      if (timer !== null) clearTimeout(timer);
    };
  }, [token, base, applyMessages]);

  useEffect(() => {
    const el = endRef.current;
    if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'end' });
  }, [messages.length, pending.length]);

  // ---- sending ----
  const attempt = useCallback((clientId: string, run: Pending['run']) => {
    run(clientId)
      .then((message) => {
        if (!mounted.current) return;
        setPending((list) => list.filter((p) => p.clientId !== clientId));
        applyMessages([message]);
      })
      .catch((err) => {
        if (!mounted.current) return;
        setPending((list) => list.map((p) => (p.clientId === clientId ? { ...p, status: 'failed', error: sfMessageOf(err) } : p)));
      });
  }, [applyMessages]);

  const submit = useCallback((draft: Pick<Pending, 'kind' | 'body' | 'location' | 'run'>) => {
    const clientId = newClientId();
    setPending((list) => [...list, { ...draft, clientId, status: 'sending', error: null }]);
    attempt(clientId, draft.run);
  }, [attempt]);

  const retry = (p: Pending) => {
    setPending((list) => list.map((x) => (x.clientId === p.clientId ? { ...x, status: 'sending', error: null } : x)));
    attempt(p.clientId, p.run);
  };
  const discard = (p: Pending) => setPending((list) => list.filter((x) => x.clientId !== p.clientId));

  const sendText = () => {
    const body = text.trim();
    if (!body) return;
    setText('');
    setEmojiOpen(false);
    submit({ kind: 'text', body, run: (clientId) => sendTextMessage(token, base, body, clientId) });
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      sendText();
    }
  };

  const insertEmoji = (emoji: string) => {
    const el = inputRef.current;
    const start = el?.selectionStart ?? text.length;
    const end = el?.selectionEnd ?? text.length;
    const next = text.slice(0, start) + emoji + text.slice(end);
    setText(next);
    requestAnimationFrame(() => {
      if (!el) return;
      el.focus();
      const caret = start + emoji.length;
      try {
        el.setSelectionRange(caret, caret);
      } catch {
        /* not focusable right now */
      }
    });
  };

  const onPickImage = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    submit({
      kind: 'image',
      body: null,
      run: (clientId) => sendAttachment(token, base, { file, filename: file.name || 'image', kind: 'image', clientId }),
    });
  };

  // ---- location: consent every time ----
  const shareLocation = () => {
    setDialog(null);
    if (typeof navigator === 'undefined' || !navigator.geolocation) {
      setNotice('Location is not available in this browser.');
      return;
    }
    setNotice(null);
    setLocating(true);
    navigator.geolocation.getCurrentPosition(
      (position) => {
        if (!mounted.current) return;
        const location = {
          lat: position.coords.latitude,
          lng: position.coords.longitude,
          accuracy_m: typeof position.coords.accuracy === 'number' ? position.coords.accuracy : null,
        };
        submit({
          kind: 'location',
          body: null,
          location,
          run: (clientId) => sendLocationMessage(token, base, location, clientId).finally(() => {
            if (mounted.current) setLocating(false);
          }),
        });
      },
      () => {
        if (!mounted.current) return;
        setLocating(false);
        setNotice('Your location could not be read, so nothing was shared.');
      },
      { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 },
    );
  };

  // ---- voice notes ----
  const stopRecording = useCallback((discardIt = false) => {
    const active = recorderRef.current;
    if (!active) return;
    active.discard = discardIt;
    clearTimeout(active.timer);
    try {
      if (active.recorder.state !== 'inactive') active.recorder.stop();
      else releaseMic(active.stream);
    } catch {
      releaseMic(active.stream);
    }
  }, []);

  const startRecording = async () => {
    if (recorderRef.current || review || micBusy) return;
    setNotice(null);
    if (!(await mic.request('voice-note'))) return;
    if (typeof MediaRecorder === 'undefined') {
      setNotice('Voice notes are not available in this browser.');
      return;
    }
    let stream: MediaStream;
    try {
      stream = await acquireMic();
    } catch {
      setNotice('The microphone is not available.');
      return;
    }
    if (!mounted.current) {
      releaseMic(stream);
      return;
    }
    try {
      const mimeType = pickRecorderType();
      const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
      const startedAt = Date.now();
      const active = {
        recorder, stream, chunks: [] as Blob[], startedAt, discard: false,
        timer: setTimeout(() => stopRecording(false), VOICE_NOTE_MAX_MS),
      };
      recorder.ondataavailable = (event: BlobEvent) => {
        if (event.data && event.data.size > 0) active.chunks.push(event.data);
      };
      recorder.onstop = () => {
        const durationMs = Math.min(VOICE_NOTE_MAX_MS, Date.now() - active.startedAt);
        releaseMic(active.stream);            // every track stopped: the indicator goes now
        recorderRef.current = null;
        if (!mounted.current) return;
        setRecording(null);
        const type = (recorder.mimeType || mimeType || 'audio/webm').split(';')[0];
        if (!active.discard && active.chunks.length) setReview({ blob: new Blob(active.chunks, { type }), durationMs, type });
      };
      recorderRef.current = active;
      recorder.start();
      setRecording({ startedAt });
    } catch {
      releaseMic(stream);
      recorderRef.current = null;
      setNotice('Recording could not be started.');
    }
  };

  const sendVoice = () => {
    if (!review) return;
    const { blob, durationMs, type } = review;
    setReview(null);
    submit({
      kind: 'voice_note',
      body: null,
      run: (clientId) => sendAttachment(token, base, {
        file: blob, filename: `voice-note.${extensionOf(type)}`, kind: 'audio', durationMs, micConsent: true, clientId,
      }),
    });
  };

  useEffect(() => () => {
    // leaving the thread: nothing keeps the microphone
    const active = recorderRef.current;
    if (!active) return;
    active.discard = true;
    clearTimeout(active.timer);
    try {
      if (active.recorder.state !== 'inactive') active.recorder.stop();
    } catch {
      /* already stopped */
    }
    releaseMic(active.stream);
    recorderRef.current = null;
  }, []);

  // ---- controls ----
  const act = async (fn: () => Promise<SfConversation>, done?: string) => {
    setActionBusy(true);
    setNotice(null);
    try {
      onConversation(await fn());
      if (done) setNotice(done);
    } catch (err) {
      setNotice(sfMessageOf(err));
    } finally {
      if (mounted.current) setActionBusy(false);
    }
  };

  const closeMenu = (refocus = true) => {
    setMenuOpen(false);
    if (refocus) menuButtonRef.current?.focus();
  };

  const submitReport = async () => {
    setActionBusy(true);
    setNotice(null);
    try {
      const result = await reportConversation(token, base, { reason: reportReason, note: reportNote, alsoBlock: reportAlsoBlock });
      onConversation(result.conversation);
      setDialog(null);
      setReportNote('');
      setReportAlsoBlock(false);
      setNotice('Thank you. Your report was sent to Weespas.');
    } catch (err) {
      setDialog(null);
      setNotice(sfMessageOf(err));
    } finally {
      if (mounted.current) setActionBusy(false);
    }
  };

  const blocked = conversation.blocked;
  const blockedByMe = side === 'customer' ? !!conversation.blocked_by_me : !!conversation.blocked_by_shop;
  const ended = conversation.state === 'ended';
  const composerOff = blocked || readOnly || (side === 'shop' && ended);
  const whyOff = blocked
    ? (blockedByMe
      ? `You blocked ${otherParty}. Nothing can be sent or received until you unblock.`
      : 'This conversation is blocked. Nothing can be sent.')
    : readOnly
      ? 'You can read this conversation but do not have permission to reply.'
      : (side === 'shop' && ended)
        ? 'This conversation has ended. Only the customer can reopen it.'
        : null;

  const rows = messages;

  return (
    <section className="sf-thread" data-testid={testId} aria-label={`Conversation with ${otherParty}`}>
      <div className="sf-thread__toolbar">
        <div className="sf-thread__toolbar-start">{toolbar}</div>
        <div className="sf-menu-wrap">
          <button
            ref={menuButtonRef}
            type="button"
            className="sf-btn sf-btn--small"
            data-testid="sf-menu"
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            aria-label="Conversation options"
            onClick={() => setMenuOpen((open) => !open)}
          >
            Options
          </button>
          {menuOpen && (
            <div
              className="sf-menu"
              role="menu"
              aria-label="Conversation options"
              onKeyDown={(e) => {
                if (e.key === 'Escape') {
                  e.preventDefault();
                  e.stopPropagation();
                  closeMenu();
                }
              }}
            >
              {side === 'customer' && (conversation.muted ? (
                <button type="button" role="menuitem" data-testid="sf-unmute" disabled={actionBusy}
                  onClick={() => { closeMenu(); void act(() => unmuteConversation(token, base), 'Unmuted.'); }}>
                  Unmute this shop
                </button>
              ) : (
                <button type="button" role="menuitem" data-testid="sf-mute" disabled={actionBusy}
                  onClick={() => { closeMenu(); void act(() => muteConversation(token, base), 'Muted: this shop can no longer send you prompts.'); }}>
                  Mute this shop
                </button>
              ))}
              {!blockedByMe && (
                <button type="button" role="menuitem" data-testid="sf-block" disabled={actionBusy}
                  onClick={() => { closeMenu(false); setDialog('block'); }}>
                  Block {side === 'customer' ? 'this shop' : 'this customer'}
                </button>
              )}
              <button type="button" role="menuitem" data-testid="sf-report" disabled={actionBusy}
                onClick={() => { closeMenu(false); setDialog('report'); }}>
                Report
              </button>
              <button type="button" role="menuitem" data-testid="sf-end" disabled={actionBusy || ended}
                onClick={() => { closeMenu(); void act(() => endConversation(token, base), 'Conversation ended.'); }}>
                End conversation
              </button>
            </div>
          )}
        </div>
      </div>

      {conversation.muted && side === 'customer' && (
        <p className="sf-thread__state" data-testid="sf-muted-note">Muted — this shop cannot send you prompts.</p>
      )}
      {ended && !blocked && (
        <p className="sf-thread__state" data-testid="sf-ended-note">
          {side === 'customer' ? 'This conversation was ended. Sending a message reopens it.' : 'This conversation has ended.'}
        </p>
      )}

      <ol className="sf-thread__messages" data-testid="sf-messages" aria-label="Messages">
        {!loaded && !loadError && <li className="sf-thread__empty">Loading messages…</li>}
        {loadError && <li className="sf-thread__empty" role="alert" data-testid="sf-thread-error">{loadError}</li>}
        {loaded && rows.length === 0 && pending.length === 0 && <li className="sf-thread__empty">No messages yet.</li>}
        {rows.map((m) => <ShopFloorMessage key={m.id} token={token} base={base} message={m} />)}
        {pending.map((p) => (
          <ShopFloorMessage
            key={p.clientId}
            token={token}
            base={base}
            message={{
              id: '', seq: 0, kind: p.kind, from: side, mine: true, created_at: null, body: p.body, client_id: p.clientId,
              location: p.location, status: null,
            }}
            status={p.status}
            error={p.error}
            onRetry={p.status === 'failed' ? () => retry(p) : undefined}
            onDiscard={p.status === 'failed' ? () => discard(p) : undefined}
          />
        ))}
        <li ref={endRef} aria-hidden="true" className="sf-thread__end" />
      </ol>

      {locating && (
        <p className="sf-indicator" data-testid="sf-location-indicator" role="status">
          <span className="sf-indicator__dot" aria-hidden="true" />Sharing your location…
        </p>
      )}
      {notice && (
        <p className="sf-thread__notice" role="status" data-testid="sf-notice">
          {notice}
          <button type="button" className="sf-link" aria-label="Dismiss this notice" onClick={() => setNotice(null)}>Dismiss</button>
        </p>
      )}

      {composerOff ? (
        <div className="sf-composer sf-composer--off" data-testid="sf-composer-disabled">
          <p data-testid="sf-blocked-note">{whyOff}</p>
          {blocked && blockedByMe && (
            <button type="button" className="sf-btn" data-testid="sf-unblock" disabled={actionBusy}
              onClick={() => void act(() => unblockConversation(token, base), 'Unblocked.')}>
              Unblock
            </button>
          )}
        </div>
      ) : (
        <div className="sf-composer">
          {recording && (
            <div className="sf-voice" data-testid="sf-voice-recording">
              <span>Recording… {formatElapsed(nowMs - recording.startedAt)} (up to 2:00)</span>
              <button type="button" className="sf-btn sf-btn--small" data-testid="sf-voice-stop" onClick={() => stopRecording(false)}>
                Stop recording
              </button>
            </div>
          )}
          {review && (
            <div className="sf-voice" data-testid="sf-voice-review">
              <span>Voice note · {formatElapsed(review.durationMs)}</span>
              <button type="button" className="sf-btn sf-btn--small sf-btn--primary" data-testid="sf-voice-send" onClick={sendVoice}>
                Send voice note
              </button>
              <button type="button" className="sf-btn sf-btn--small" data-testid="sf-voice-cancel" onClick={() => setReview(null)}>
                Discard
              </button>
            </div>
          )}
          <label className="sf-visually-hidden" htmlFor={`sf-input-${conversation.id}`}>Message to {otherParty}</label>
          <textarea
            ref={inputRef}
            id={`sf-input-${conversation.id}`}
            className="sf-composer__input"
            data-testid="sf-message-input"
            rows={2}
            maxLength={2000}
            placeholder="Write a message"
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKeyDown}
          />
          <div className="sf-composer__actions">
            <div className="sf-emoji-wrap">
              <button type="button" className="sf-icon-btn" data-testid="sf-emoji-toggle" aria-label="Insert an emoji"
                aria-expanded={emojiOpen} onClick={() => setEmojiOpen((open) => !open)}>
                <span aria-hidden="true">😊</span>
              </button>
              {emojiOpen && (
                <div className="sf-emoji" role="group" aria-label="Emoji"
                  onKeyDown={(e) => {
                    if (e.key === 'Escape') {
                      e.preventDefault();
                      e.stopPropagation();
                      setEmojiOpen(false);
                      inputRef.current?.focus();
                    }
                  }}>
                  {SF_EMOJI.map((emoji) => (
                    <button key={emoji} type="button" className="sf-emoji__item" data-testid="sf-emoji-option"
                      aria-label={`Insert ${emoji}`} onClick={() => insertEmoji(emoji)}>
                      {emoji}
                    </button>
                  ))}
                </div>
              )}
            </div>
            <button type="button" className="sf-icon-btn" data-testid="sf-attach-image" aria-label="Send an image"
              onClick={() => fileRef.current?.click()}>
              <span aria-hidden="true">🖼️</span>
            </button>
            <input ref={fileRef} type="file" accept={IMAGE_TYPES} className="sf-visually-hidden" data-testid="sf-image-input"
              aria-label="Choose an image to send" tabIndex={-1} onChange={onPickImage} />
            <button type="button" className="sf-icon-btn" data-testid="sf-share-location" aria-label="Share your location"
              disabled={locating} onClick={() => setDialog('location')}>
              <span aria-hidden="true">📍</span>
            </button>
            <button type="button" className="sf-icon-btn" data-testid="sf-voice-record" aria-label="Record a voice note"
              disabled={!!recording || !!review || micBusy} onClick={() => void startRecording()}>
              <span aria-hidden="true">🎤</span>
            </button>
            <button type="button" className="sf-btn sf-btn--primary sf-composer__send" data-testid="sf-send"
              disabled={!text.trim()} onClick={sendText}>
              Send
            </button>
          </div>
        </div>
      )}

      {dialog === 'location' && (
        <SfDialog testId="sf-location-consent" title="Share your location?" onCancel={() => setDialog(null)}>
          <p className="sf-dialog__text">
            This shares your current location, once, to {otherParty}. It is sent as one message in this conversation;
            your location is not followed afterwards. You will be asked again every time.
          </p>
          <div className="sf-dialog__actions">
            <button type="button" className="sf-btn" data-testid="sf-location-consent-cancel" onClick={() => setDialog(null)}>
              Cancel
            </button>
            <button type="button" className="sf-btn sf-btn--primary" data-testid="sf-location-consent-accept" onClick={shareLocation}>
              Share my location once
            </button>
          </div>
        </SfDialog>
      )}

      {dialog === 'block' && (
        <SfDialog testId="sf-block-confirm" title={`Block ${otherParty}?`} onCancel={() => setDialog(null)}>
          <p className="sf-dialog__text">
            Blocking ends this conversation and any call. {side === 'customer'
              ? 'The shop will no longer see you on its floor or be able to send you prompts or messages.'
              : 'The customer will no longer be able to message or call this shop.'} You can unblock later.
          </p>
          <div className="sf-dialog__actions">
            <button type="button" className="sf-btn" data-testid="sf-block-cancel" onClick={() => setDialog(null)}>Cancel</button>
            <button type="button" className="sf-btn sf-btn--danger" data-testid="sf-block-accept" disabled={actionBusy}
              onClick={() => { setDialog(null); void act(() => blockConversation(token, base), 'Blocked.'); }}>
              Block
            </button>
          </div>
        </SfDialog>
      )}

      {dialog === 'report' && (
        <SfDialog testId="sf-report-dialog" title={`Report ${otherParty}`} onCancel={() => setDialog(null)}>
          <label className="sf-field">
            <span>Reason</span>
            <select data-testid="sf-report-reason" value={reportReason} onChange={(e) => setReportReason(e.target.value as SfReportReason)}>
              {SF_REPORT_REASONS.map((reason) => (
                <option key={reason} value={reason}>{reason.charAt(0).toUpperCase() + reason.slice(1)}</option>
              ))}
            </select>
          </label>
          <label className="sf-field">
            <span>Note (optional)</span>
            <textarea data-testid="sf-report-note" rows={3} maxLength={500} value={reportNote} onChange={(e) => setReportNote(e.target.value)} />
          </label>
          <label className="sf-check">
            <input type="checkbox" data-testid="sf-report-also-block" checked={reportAlsoBlock} onChange={(e) => setReportAlsoBlock(e.target.checked)} />
            <span>Also block</span>
          </label>
          <div className="sf-dialog__actions">
            <button type="button" className="sf-btn" data-testid="sf-report-cancel" onClick={() => setDialog(null)}>Cancel</button>
            <button type="button" className="sf-btn sf-btn--primary" data-testid="sf-report-submit" disabled={actionBusy} onClick={() => void submitReport()}>
              Send report
            </button>
          </div>
        </SfDialog>
      )}

      {mic.dialog}
    </section>
  );
};
