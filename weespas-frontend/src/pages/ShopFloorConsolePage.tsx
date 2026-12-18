// ShopFloorConsolePage (/trade/sell/shops/:shopId/floor) — a shop's digital shop floor for its
// authorised members (WP-C12): who is in the shop now, a 10-second prompt to one of them, the
// shop's conversations, and incoming voice calls.
//
// Everything shown comes from GET /shopfloor/shops/{shopId}/sync (polled every second while the
// page is open and visible), which opens only what the member's Commerce permissions open: a
// section is rendered only when `capabilities` allows it, and a person who is not a member (or
// holds neither read permission) gets one refusal and nothing else.
//
// A member cannot START a call — there is no control for it; calls are started by the customer.
// A prompt's text is cleared from this page the moment it is sent; afterwards only its outcome
// (pending / opened / expired / dismissed) is shown — the text is not kept anywhere.
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router';
import { useAuth } from '../context/AuthContext';
import {
  conversationBase, declineCall, fetchConversationCustomer, fetchShopSync, sendPrompt, sfMessageOf, ShopFloorError,
  SF_LIVE_CALL_STATES,
  type SfCall, type SfConversation, type SfCustomerProfile, type SfPresenceEntry, type SfPrompt, type SfShopSync,
} from '../api/shopfloor';
import { useShopFloorCall } from '../hooks/useShopFloorCall';
import { ShopFloorCallPanel } from '../components/shopfloor/ShopFloorCallPanel';
import { ShopFloorThread } from '../components/shopfloor/ShopFloorThread';
import { useMicConsent } from '../components/shopfloor/MicConsent';
import { resetMicConsent } from '../components/shopfloor/mic';
import { DevBadge, MicIndicator, SfAvatar } from '../components/shopfloor/ui';
import { shopOpsPath } from '../components/trade/ops/opsPaths';
import '../components/shopfloor/shopfloor.css';

export const CONSOLE_POLL_MS = 1000;
const PROMPT_MAX = 280;

function promptErrorText(err: unknown): string {
  if (err instanceof ShopFloorError) {
    if (err.code === 'rate-limited') {
      const wait = err.retryAfter;
      return wait ? `Too many prompts. Try again in ${Math.max(1, Math.ceil(wait))} s.` : 'Too many prompts. Try again shortly.';
    }
    if (err.code === 'customer-not-present') return 'This customer has left the shop, so the prompt was not sent.';
    if (err.code === 'customer-not-accepting-prompts') return 'This customer is not accepting prompts from this shop.';
  }
  return sfMessageOf(err);
}

const PromptStatus: React.FC<{ prompt: SfPrompt; serverTime: string; onOpenConversation: (id: string) => void }> = ({
  prompt, serverTime, onOpenConversation,
}) => {
  let text: React.ReactNode;
  if (prompt.state === 'pending') {
    const left = Math.max(0, Math.ceil((Date.parse(prompt.expires_at ?? '') - Date.parse(serverTime)) / 1000));
    text = `Prompt on the customer's screen — ${Number.isFinite(left) ? left : 0} s left`;
  } else if (prompt.state === 'opened') {
    text = (
      <>
        Prompt opened.{' '}
        {prompt.conversation_id && (
          <button type="button" className="sf-link" data-testid="sfc-prompt-conversation" onClick={() => onOpenConversation(prompt.conversation_id as string)}>
            Go to the conversation
          </button>
        )}
      </>
    );
  } else if (prompt.state === 'dismissed') {
    text = 'Prompt dismissed by the customer.';
  } else {
    text = 'Prompt expired unopened — it was not kept.';
  }
  return <p className="sfc-prompt-status" data-testid="sfc-prompt-status" data-state={prompt.state} role="status">{text}</p>;
};

const PresenceEntry: React.FC<{
  token: string;
  shopId: string;
  entry: SfPresenceEntry;
  latestPrompt: SfPrompt | undefined;
  serverTime: string;
  canOpenConversations: boolean;
  onOpenConversation: (id: string) => void;
}> = ({ token, shopId, entry, latestPrompt, serverTime, canOpenConversations, onOpenConversation }) => {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputId = `sfc-prompt-${entry.presence_ref}`;

  const send = async () => {
    const body = text.trim();
    if (!body || busy) return;
    setBusy(true);
    setError(null);
    setText('');                    // the text does not stay on this page
    try {
      await sendPrompt(token, shopId, entry.presence_ref, body);
    } catch (err) {
      setError(promptErrorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <li className="sfc-presence__entry" data-testid="sfc-presence-entry" data-ref={entry.presence_ref}>
      <div className="sfc-presence__who">
        <SfAvatar src={entry.avatar} name={entry.label} size={32} />
        <strong data-testid="sfc-presence-label">{entry.label}</strong>
        {!entry.named && <span className="sfc-muted">(name hidden by the customer)</span>}
        {entry.conversation_id && canOpenConversations && (
          <button type="button" className="sf-link" data-testid="sfc-presence-conversation" onClick={() => onOpenConversation(entry.conversation_id as string)}>
            Has a conversation — open it
          </button>
        )}
      </div>
      <form className="sfc-prompt" onSubmit={(e) => { e.preventDefault(); void send(); }}>
        <label htmlFor={inputId}>Quick prompt to {entry.label}</label>
        <div className="sfc-prompt__row">
          <input id={inputId} type="text" data-testid="sfc-prompt-input" maxLength={PROMPT_MAX} value={text} autoComplete="off"
            aria-describedby={`${inputId}-note`} onChange={(e) => setText(e.target.value)} />
          <button type="submit" className="sf-btn sf-btn--primary" data-testid="sfc-prompt-send" disabled={busy || !text.trim()}>
            Send prompt
          </button>
        </div>
        <p id={`${inputId}-note`} className="sfc-muted" data-testid="sfc-prompt-note">
          Shown to the customer for 10 seconds; not kept if unopened
        </p>
      </form>
      {error && <p className="sfc-error" role="alert" data-testid="sfc-prompt-error">{error}</p>}
      {!error && latestPrompt && <PromptStatus prompt={latestPrompt} serverTime={serverTime} onOpenConversation={onOpenConversation} />}
    </li>
  );
};

const CustomerCard: React.FC<{ token: string; shopId: string; conversationId: string }> = ({ token, shopId, conversationId }) => {
  const [profile, setProfile] = useState<SfCustomerProfile | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let alive = true;
    setProfile(null);
    setFailed(false);
    fetchConversationCustomer(token, shopId, conversationId)
      .then((p) => { if (alive) setProfile(p); })
      .catch(() => { if (alive) setFailed(true); });
    return () => { alive = false; };
  }, [token, shopId, conversationId]);
  if (failed) return null;
  if (!profile) return <span className="sfc-muted">Loading customer…</span>;
  return (
    <span className="sfc-customer" data-testid="sfc-customer-card">
      <SfAvatar src={profile.avatar} name={profile.label} size={24} />
      <strong data-testid="sfc-customer-label">{profile.label}</strong>
      <span data-testid="sfc-customer-phone">
        {profile.phone_shared && profile.phone ? `Phone: ${profile.phone}` : 'Phone not shared'}
      </span>
    </span>
  );
};

export const ShopFloorConsole: React.FC<{ token: string; shopId: string }> = ({ token, shopId }) => {
  const [sync, setSync] = useState<SfShopSync | null>(null);
  const [denied, setDenied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [patched, setPatched] = useState<SfConversation | null>(null);
  const [liveText, setLiveText] = useState('');
  const [callNotice, setCallNotice] = useState<string | null>(null);
  const call = useShopFloorCall({ token, side: 'shop', shopId });
  const mic = useMicConsent('a customer of this shop');
  const seen = useRef<{ ringing: Set<string>; unread: Map<string, number> } | null>(null);
  const threadRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    setSync(null);
    setDenied(false);
    setError(null);
    seen.current = null;
    const tick = async () => {
      timer = null;
      if (typeof document === 'undefined' || document.visibilityState !== 'hidden') {
        try {
          const doc = await fetchShopSync(token, shopId);
          if (stopped) return;
          setSync(doc);
          setPatched(null);
          setDenied(false);
          setError(null);
          const ringing = new Set(doc.calls.filter((c) => c.state === 'ringing').map((c) => c.id));
          const unread = new Map(doc.conversations.map((c) => [c.id, c.unread] as const));
          if (seen.current) {
            const newCall = doc.calls.find((c) => c.state === 'ringing' && !seen.current?.ringing.has(c.id));
            const newMessage = doc.conversations.find((c) => c.unread > (seen.current?.unread.get(c.id) ?? 0));
            if (newCall) setLiveText(`Incoming voice call from ${newCall.customer_label || 'a customer'}`);
            else if (newMessage) setLiveText(`New message from ${newMessage.customer?.label || 'a customer'}`);
          }
          seen.current = { ringing, unread };
        } catch (err) {
          if (stopped) return;
          if (err instanceof ShopFloorError && (err.status === 403 || err.status === 404)) {
            setDenied(true);
            setSync(null);
          } else {
            setError(sfMessageOf(err));
          }
        }
      }
      if (!stopped) timer = setTimeout(tick, CONSOLE_POLL_MS);
    };
    void tick();
    return () => {
      stopped = true;
      if (timer !== null) clearTimeout(timer);
    };
  }, [token, shopId]);

  // leaving the console forgets the microphone consent of this session
  useEffect(() => () => resetMicConsent(), []);

  const openConversation = useCallback((id: string) => {
    setActiveId(id);
    setTimeout(() => threadRef.current?.focus(), 0);
  }, []);

  if (denied) {
    return (
      <div className="sfc" data-testid="sfc-root">
        <p className="sfc-denied" role="alert" data-testid="sfc-denied">You do not have access to this shop's floor</p>
        <Link to="/trade/sell" className="sf-link">Back to the seller console</Link>
      </div>
    );
  }
  if (!sync) {
    return (
      <div className="sfc" data-testid="sfc-root">
        {error
          ? <p className="sfc-error" role="alert" data-testid="sfc-error">{error}</p>
          : <p role="status" data-testid="sfc-loading">Opening the shop floor…</p>}
      </div>
    );
  }

  const { capabilities } = sync;
  const conversations = sync.conversations.map((c) => (patched && patched.id === c.id ? patched : c));
  const active = conversations.find((c) => c.id === activeId) ?? null;
  const ownCallId = call.call?.id ?? null;
  const callLive = !!call.call && SF_LIVE_CALL_STATES.includes(call.call.state);
  const ringing = sync.calls.filter((c) => c.state === 'ringing' && c.id !== ownCallId);
  const latestPromptOf = (ref: string) => sync.prompts.find((p) => p.presence_ref === ref);   // newest first

  const accept = async (incoming: SfCall) => {
    setCallNotice(null);
    if (!(await mic.request('call'))) return;
    await call.accept(incoming);
    setActiveId(incoming.conversation_id);
  };
  const decline = async (incoming: SfCall) => {
    setCallNotice(null);
    try {
      await declineCall(token, shopId, incoming.id);
      setSync((doc) => (doc ? { ...doc, calls: doc.calls.filter((c) => c.id !== incoming.id) } : doc));
    } catch (err) {
      setCallNotice(sfMessageOf(err));
    }
  };

  return (
    <div className="sfc" data-testid="sfc-root">
      <div className="sf-visually-hidden" aria-live="polite" role="status" data-testid="sfc-live">{liveText}</div>
      <header className="sfc__header">
        <div>
          <h1 data-testid="sfc-title">Shop floor — {sync.shop.name}</h1>
          <p className="sfc-muted">
            {sync.role_title ? <span data-testid="sfc-role">Your title here: {sync.role_title}. </span> : null}
            Customers see your name, this title and your photo on everything you send.
          </p>
        </div>
        <DevBadge development={sync.shop.development_data} />
        <Link to={shopOpsPath(shopId)} className="sf-link" data-testid="sfc-back">Run the shop</Link>
      </header>
      <MicIndicator />
      {error && <p className="sfc-error" role="alert" data-testid="sfc-error">{error}</p>}

      {capabilities.conversations && (
        <section className="sfc-section" aria-labelledby="sfc-calls-h" data-testid="sfc-calls">
          <h2 id="sfc-calls-h">Calls</h2>
          {ringing.map((c) => (
            <div key={c.id} className="sfc-call-incoming" data-testid="sfc-call-incoming" data-call-id={c.id} role="group"
              aria-label={`Incoming voice call from ${c.customer_label || 'a customer'}`}>
              <strong>Incoming voice call</strong>
              <span>{c.customer_label || 'A customer'} is calling the shop.</span>
              <button type="button" className="sf-btn sf-btn--primary" data-testid="sfc-call-accept" disabled={callLive || call.busy}
                onClick={() => void accept(c)}>
                Answer
              </button>
              <button type="button" className="sf-btn" data-testid="sfc-call-decline" onClick={() => void decline(c)}>Decline</button>
            </div>
          ))}
          {(call.call || call.error) && (
            <ShopFloorCallPanel call={call} withName={call.call?.customer_label || 'the customer'} />
          )}
          {callNotice && <p className="sfc-error" role="alert" data-testid="sfc-call-notice">{callNotice}</p>}
          {ringing.length === 0 && !call.call && <p className="sfc-muted">No incoming calls.</p>}
          <p className="sfc-muted" data-testid="sfc-call-note">
            Calls are started by the customer (staff-initiated calls are not enabled). Calls are not recorded.
          </p>
        </section>
      )}

      {capabilities.presence && (
        <section className="sfc-section" aria-labelledby="sfc-presence-h" data-testid="sfc-presence">
          <h2 id="sfc-presence-h">On the floor now</h2>
          {sync.presence.length === 0 ? (
            <p className="sfc-muted" data-testid="sfc-presence-empty">Nobody is in the shop right now.</p>
          ) : (
            <ul className="sfc-presence">
              {sync.presence.map((entry) => (
                <PresenceEntry key={entry.presence_ref} token={token} shopId={shopId} entry={entry}
                  latestPrompt={latestPromptOf(entry.presence_ref)} serverTime={sync.server_time}
                  canOpenConversations={capabilities.conversations} onOpenConversation={openConversation} />
              ))}
            </ul>
          )}
        </section>
      )}

      {capabilities.conversations && (
        <section className="sfc-section" aria-labelledby="sfc-conversations-h" data-testid="sfc-conversations">
          <h2 id="sfc-conversations-h">Conversations</h2>
          <div className="sfc-conversations">
            {conversations.length === 0 ? (
              <p className="sfc-muted" data-testid="sfc-conversations-empty">No conversations yet.</p>
            ) : (
              <ul className="sfc-conversations__list">
                {conversations.map((c) => (
                  <li key={c.id}>
                    <button type="button" className="sf-list__item" data-testid="sfc-conversation" data-conversation-id={c.id}
                      aria-current={c.id === activeId ? 'true' : undefined} onClick={() => openConversation(c.id)}>
                      <SfAvatar src={c.customer?.avatar} name={c.customer?.label} size={28} />
                      <span className="sf-list__name">{c.customer?.label || 'Customer'}</span>
                      <span className="sf-list__state" data-testid="sfc-conversation-state">
                        {c.blocked ? 'Blocked' : c.state === 'ended' ? 'Ended' : c.customer?.present ? 'In the shop' : 'Open'}
                      </span>
                      {c.unread > 0 && (
                        <span className="sf-unread" data-testid="sfc-conversation-unread" aria-label={`${c.unread} unread`}>{c.unread}</span>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            )}
            <div className="sfc-thread" data-testid="sfc-thread" ref={threadRef} tabIndex={-1}>
              {active ? (
                <ShopFloorThread
                  key={active.id}
                  token={token}
                  side="shop"
                  base={conversationBase('shop', active.id, shopId)}
                  conversation={active}
                  onConversation={setPatched}
                  announce={setLiveText}
                  micBusy={callLive}
                  toolbar={capabilities.profile
                    ? <CustomerCard token={token} shopId={shopId} conversationId={active.id} />
                    : <span className="sfc-customer" data-testid="sfc-customer-label-only"><strong>{active.customer?.label || 'Customer'}</strong></span>}
                />
              ) : (
                <p className="sfc-muted">Choose a conversation to read and reply.</p>
              )}
            </div>
          </div>
        </section>
      )}

      <footer className="sfc-interim" data-testid="sfc-interim">
        <h2>Interim rules</h2>
        <ul>
          {Object.entries(sync.interim ?? {}).map(([key, value]) => (
            <li key={key}><strong>{key.replace(/_/g, ' ')}:</strong> {value}</li>
          ))}
        </ul>
      </footer>
      {mic.dialog}
    </div>
  );
};

const ShopFloorConsolePage: React.FC = () => {
  const { shopId = '' } = useParams<{ shopId: string }>();
  const { token } = useAuth();
  if (!token || !shopId) {
    return (
      <div className="sfc" data-testid="sfc-root">
        <h1>Shop floor</h1>
        <p>Sign in to open your shop's floor.</p>
        <Link to="/login?next=trade/sell" className="sf-btn sf-btn--primary">Sign in</Link>
      </div>
    );
  }
  return <ShopFloorConsole token={token} shopId={shopId} />;
};

export default ShopFloorConsolePage;
