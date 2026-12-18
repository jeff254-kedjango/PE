// ShopFloorChatWindow — the customer's floating chat, mounted ONCE (App.tsx) so it stays usable
// while browsing the rest of the app.
//
//   expanded   a non-modal dialog, bottom-right (a full-width bottom sheet on a phone)
//   minimised  a small bubble with the unread count — never covers the page
//   closed     nothing but incoming prompts and (during a call) the call panel
//
// Always present while signed in: the quick prompts on screen (each removed at its server-counted
// expiry — see ShopFloorContext), the polite live region, and the microphone indicator.
import React, { useEffect, useRef, useState } from 'react';
import {
  callBase, callEnd, conversationBase, sfMessageOf, SF_LIVE_CALL_STATES, SF_REPORT_REASONS,
  type SfConversation, type SfReportReason, type SfSettings, type SfVisibility,
} from '../../api/shopfloor';
import { useShopFloorOptional, type SfPromptCard, type ShopFloorValue } from './ShopFloorContext';
import { ShopFloorCallPanel } from './ShopFloorCallPanel';
import { ShopFloorThread } from './ShopFloorThread';
import { useMicConsent } from './MicConsent';
import { DevBadge, MicIndicator, SfAvatar, SfDialog } from './ui';
import './shopfloor.css';

const VISIBILITY_TEXT: Record<SfVisibility, string> = {
  pseudonymous: 'a visitor (your name and photo are hidden)',
  named: 'your name and photo',
  hidden: 'hidden — shops cannot see you',
};

const VISIBILITY_CHOICE: Record<SfVisibility, string> = {
  pseudonymous: 'A visitor — shops see that someone is there, not your name or photo',
  named: 'Your name and photo',
  hidden: 'Hidden — shops cannot see you on their floor',
};

/** How shops see the customer right now — always visible in the window header. */
export const PrivacyIndicator: React.FC<{ settings: SfSettings | null }> = ({ settings }) => (
  <p className="sf-privacy" data-testid="sf-privacy-indicator">
    {settings ? (
      <>
        <span data-testid="sf-privacy-visibility">Shown to shops as: {VISIBILITY_TEXT[settings.presence_visibility] ?? VISIBILITY_TEXT.pseudonymous}</span>
        <span data-testid="sf-privacy-phone">
          Phone number: {settings.share_phone_with_shops ? 'shared with shops you talk to' : 'not shared'}
        </span>
      </>
    ) : (
      <span>Checking how shops see you…</span>
    )}
  </p>
);

const PromptCard: React.FC<{
  prompt: SfPromptCard;
  onOpen: () => void;
  onDismiss: () => void;
  onReport: () => void;
}> = ({ prompt, onOpen, onDismiss, onReport }) => {
  const [, setTick] = useState(0);
  useEffect(() => {
    const id = setInterval(() => setTick((n) => n + 1), 250);
    return () => clearInterval(id);
  }, []);
  const left = Math.max(0, Math.ceil((prompt.hideAt - performance.now()) / 1000));
  return (
    <div className="sf-prompt" data-testid="sf-prompt" data-prompt-id={prompt.id} role="group"
      aria-label={`Message from ${prompt.sender?.name || 'shop staff'} at ${prompt.shop?.name || 'a shop'}`}>
      <div className="sf-prompt__sender" data-testid="sf-prompt-sender">
        <SfAvatar src={prompt.sender?.avatar} name={prompt.sender?.name} size={32} />
        <span>
          <strong>{prompt.sender?.name || 'Shop staff'}</strong>
          {prompt.sender?.role_title ? <span className="sf-prompt__role"> · {prompt.sender.role_title}</span> : null}
          <span className="sf-prompt__shop">{prompt.shop?.name || 'A shop'}</span>
        </span>
        <DevBadge development={prompt.shop ? prompt.shop.development_data : null} />
      </div>
      <p className="sf-prompt__body" data-testid="sf-prompt-body">{prompt.body}</p>
      <p className="sf-prompt__countdown">
        Disappears in <span data-testid="sf-prompt-countdown">{left}</span> s unless you open it
      </p>
      <div className="sf-prompt__actions">
        <button type="button" className="sf-btn sf-btn--small sf-btn--primary" data-testid="sf-prompt-open" onClick={onOpen}>Open chat</button>
        <button type="button" className="sf-btn sf-btn--small" data-testid="sf-prompt-dismiss" onClick={onDismiss}>Dismiss</button>
        <button type="button" className="sf-btn sf-btn--small" data-testid="sf-prompt-report" onClick={onReport}>Report</button>
      </div>
    </div>
  );
};

const PrivacySettings: React.FC<{ floor: ShopFloorValue; onClose: () => void }> = ({ floor, onClose }) => {
  const settings = floor.settings;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const save = async (patch: Parameters<ShopFloorValue['saveSettings']>[0]) => {
    setBusy(true);
    setError(null);
    try {
      await floor.saveSettings(patch);
    } catch (err) {
      setError(sfMessageOf(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <SfDialog testId="sf-privacy-popover" title="How shops see you" onCancel={onClose}>
      <fieldset className="sf-fieldset" disabled={busy || !settings}>
        <legend>On a shop's floor you are shown as</legend>
        {(['pseudonymous', 'named', 'hidden'] as const).map((v) => (
          <label key={v} className="sf-check">
            <input type="radio" name="sf-visibility" value={v} data-testid={`sf-privacy-visibility-${v}`}
              checked={settings?.presence_visibility === v} onChange={() => void save({ presence_visibility: v })} />
            <span>{VISIBILITY_CHOICE[v]}</span>
          </label>
        ))}
      </fieldset>
      <label className="sf-check">
        <input type="checkbox" data-testid="sf-privacy-phone-toggle" disabled={busy || !settings}
          checked={!!settings?.share_phone_with_shops} onChange={(e) => void save({ share_phone_with_shops: e.target.checked })} />
        <span>Share my phone number with shops I talk to</span>
      </label>
      <p className="sf-dialog__text" data-testid="sf-privacy-interim">
        These defaults are interim: a visitor without a name, and no phone number, until the owner of Weespas decides
        otherwise. Your choice here applies from now on.
      </p>
      {error && <p role="alert" className="sf-dialog__error">{error}</p>}
      <div className="sf-dialog__actions">
        <button type="button" className="sf-btn sf-btn--primary" data-testid="sf-privacy-close" onClick={onClose}>Done</button>
      </div>
    </SfDialog>
  );
};

export const ShopFloorChatWindow: React.FC = () => {
  const floor = useShopFloorOptional();
  const [privacyOpen, setPrivacyOpen] = useState(false);
  const [reporting, setReporting] = useState<{ id: string; who: string } | null>(null);
  const [reportReason, setReportReason] = useState<SfReportReason>('spam');
  const windowRef = useRef<HTMLDivElement>(null);
  const previousState = useRef(floor?.windowState ?? 'closed');
  const active: SfConversation | null = floor
    ? (floor.conversations.find((c) => c.id === floor.activeConversationId)
      ?? (!floor.activeConversationId && floor.conversations.length === 1 ? floor.conversations[0] : null))
    : null;
  const mic = useMicConsent(active?.shop?.name || 'this shop');
  const windowState = floor?.windowState ?? 'closed';

  useEffect(() => {
    if (previousState.current !== 'expanded' && windowState === 'expanded') windowRef.current?.focus();
    previousState.current = windowState;
  }, [windowState]);

  if (!floor) return null;
  const { token, call } = floor;
  if (!token) return <div className="sf-root"><MicIndicator /></div>;

  const ownCallId = call.call?.id ?? null;
  const callConversation = call.call ? floor.conversations.find((c) => c.id === call.call?.conversation_id) : null;
  const callLive = !!call.call && SF_LIVE_CALL_STATES.includes(call.call.state);
  const orphanCalls = floor.calls.filter((c) => c.id !== ownCallId && SF_LIVE_CALL_STATES.includes(c.state));
  const title = active ? `Chat with ${active.shop?.name || 'this shop'}` : 'Your shop chats';
  const showBack = !!active && floor.conversations.length > 1;

  const startCall = async () => {
    if (!active || callLive || call.busy) return;
    if (!(await mic.request('call'))) return;
    await call.start(active.id);
  };

  const callPanel = (call.call || call.error) ? (
    <ShopFloorCallPanel call={call} withName={callConversation?.shop?.name || active?.shop?.name || 'the shop'} />
  ) : null;

  const onWindowKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape' && !e.defaultPrevented) {
      e.preventDefault();
      floor.minimise();
    }
  };

  return (
    <div className="sf-root" data-testid="sf-root">
      <div className="sf-visually-hidden" aria-live="polite" role="status" data-testid="sf-live">{floor.liveText}</div>
      <MicIndicator className="sf-root__mic" />

      <div className="sf-prompts" data-testid="sf-prompts">
        {floor.promptNotice && (
          <p className="sf-prompt-notice" role="status" data-testid="sf-prompt-notice">
            {floor.promptNotice}
            <button type="button" className="sf-link" aria-label="Dismiss this notice" onClick={floor.clearPromptNotice}>Dismiss</button>
          </p>
        )}
        {floor.prompts.map((p) => (
          <PromptCard
            key={p.id}
            prompt={p}
            onOpen={() => void floor.openPromptCard(p.id)}
            onDismiss={() => floor.dismissPromptCard(p.id)}
            onReport={() => setReporting({ id: p.id, who: `${p.sender?.name || 'shop staff'} at ${p.shop?.name || 'a shop'}` })}
          />
        ))}
      </div>

      {orphanCalls.map((c) => (
        <div key={c.id} className="sf-call" data-testid="sf-call-orphan" role="group" aria-label="Voice call in progress elsewhere">
          <p>You have a voice call in progress in another tab or window.</p>
          <button type="button" className="sf-btn sf-btn--small sf-btn--danger" data-testid="sf-call-orphan-end"
            onClick={() => void callEnd(token, callBase('customer', c.id)).catch(() => undefined)}>
            End that call
          </button>
        </div>
      ))}

      {windowState !== 'expanded' && callPanel}

      {windowState === 'minimised' && (
        <div className="sf-window sf-window--minimised" data-testid="sf-window" data-state="minimised">
          <button type="button" className="sf-bubble" data-testid="sf-window-expand" onClick={floor.expand}
            aria-label={`Open your shop chats${floor.unreadTotal ? `, ${floor.unreadTotal} unread` : ''}`}>
            <span aria-hidden="true">💬</span>
            <span className="sf-bubble__label">Chat</span>
            {floor.unreadTotal > 0 && <span className="sf-unread" data-testid="sf-unread">{floor.unreadTotal}</span>}
          </button>
        </div>
      )}

      {windowState === 'expanded' && (
        <div
          ref={windowRef}
          className="sf-window sf-window--expanded"
          data-testid="sf-window"
          data-state="expanded"
          role="dialog"
          aria-modal="false"
          aria-label={title}
          tabIndex={-1}
          onKeyDown={onWindowKeyDown}
        >
          <header className="sf-window__header">
            {showBack && (
              <button type="button" className="sf-icon-btn" data-testid="sf-back" aria-label="All conversations" onClick={floor.showList}>
                <span aria-hidden="true">←</span>
              </button>
            )}
            <div className="sf-window__title">
              {active && <SfAvatar src={active.shop?.avatar_url} name={active.shop?.name} size={28} />}
              <h2 data-testid="sf-window-title">{active ? active.shop?.name || 'Shop' : 'Your shop chats'}</h2>
              {active && <DevBadge development={active.shop?.development_data} />}
            </div>
            <button type="button" className="sf-icon-btn" data-testid="sf-privacy-settings" aria-label="Privacy settings: how shops see you"
              onClick={() => setPrivacyOpen(true)}>
              <span aria-hidden="true">🔒</span>
            </button>
            <button type="button" className="sf-icon-btn" data-testid="sf-window-minimise" aria-label="Minimise chat" onClick={floor.minimise}>
              <span aria-hidden="true">–</span>
            </button>
            <button type="button" className="sf-icon-btn" data-testid="sf-window-close" aria-label="Close chat" onClick={floor.close}>
              <span aria-hidden="true">×</span>
            </button>
          </header>
          <PrivacyIndicator settings={floor.settings} />
          {callPanel}

          {active ? (
            <ShopFloorThread
              key={active.id}
              token={token}
              side="customer"
              base={conversationBase('customer', active.id)}
              conversation={active}
              onConversation={floor.patchConversation}
              announce={floor.announce}
              micBusy={callLive}
              toolbar={(
                <button type="button" className="sf-btn sf-btn--small" data-testid="sf-call-start"
                  disabled={callLive || call.busy || active.blocked} onClick={() => void startCall()}>
                  Call this shop
                </button>
              )}
            />
          ) : floor.activeConversationId ? (
            <p className="sf-window__empty" role="status">Opening the conversation…</p>
          ) : floor.conversations.length === 0 ? (
            <p className="sf-window__empty" data-testid="sf-empty">
              You have no shop chats yet. Open a shop and choose “Chat with this shop”.
            </p>
          ) : (
            <ul className="sf-list" data-testid="sf-conversation-list" aria-label="Your shop chats">
              {floor.conversations.map((c) => (
                <li key={c.id}>
                  <button type="button" className="sf-list__item" data-testid="sf-conversation-item" data-conversation-id={c.id}
                    onClick={() => floor.openConversation(c.id)}>
                    <SfAvatar src={c.shop?.avatar_url} name={c.shop?.name} size={32} />
                    <span className="sf-list__name">{c.shop?.name || 'Shop'}</span>
                    <DevBadge development={c.shop?.development_data} />
                    {c.blocked && <span className="sf-list__state">Blocked</span>}
                    {!c.blocked && c.state === 'ended' && <span className="sf-list__state">Ended</span>}
                    {c.unread > 0 && (
                      <span className="sf-unread" data-testid="sf-conversation-unread" aria-label={`${c.unread} unread`}>{c.unread}</span>
                    )}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {privacyOpen && <PrivacySettings floor={floor} onClose={() => setPrivacyOpen(false)} />}
      {mic.dialog}
      {reporting && (
        <SfDialog testId="sf-prompt-report-dialog" title={`Report ${reporting.who}`} onCancel={() => setReporting(null)}>
          <p className="sf-dialog__text">
            The shop is reported to Weespas and blocked. The text of the prompt is not kept, so it is not part of the report.
          </p>
          <label className="sf-field">
            <span>Reason</span>
            <select data-testid="sf-prompt-report-reason" value={reportReason} onChange={(e) => setReportReason(e.target.value as SfReportReason)}>
              {SF_REPORT_REASONS.map((reason) => (
                <option key={reason} value={reason}>{reason.charAt(0).toUpperCase() + reason.slice(1)}</option>
              ))}
            </select>
          </label>
          <div className="sf-dialog__actions">
            <button type="button" className="sf-btn" data-testid="sf-prompt-report-cancel" onClick={() => setReporting(null)}>Cancel</button>
            <button type="button" className="sf-btn sf-btn--primary" data-testid="sf-prompt-report-submit"
              onClick={() => { const id = reporting.id; setReporting(null); void floor.reportPromptCard(id, reportReason); }}>
              Report and block
            </button>
          </div>
        </SfDialog>
      )}
    </div>
  );
};

export default ShopFloorChatWindow;
