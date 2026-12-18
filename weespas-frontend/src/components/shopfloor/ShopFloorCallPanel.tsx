// The call panel — the same for the customer and for the member who answered. It shows the state
// in words, who answered, the elapsed time, mute and end, and the fixed line that the call is
// not recorded. The other side is played through a hidden <audio autoplay>.
import React from 'react';
import { SF_LIVE_CALL_STATES, type SfCallState } from '../../api/shopfloor';
import type { ShopFloorCall } from '../../hooks/useShopFloorCall';
import { formatElapsed, useNow } from './ui';

const STATE_TEXT: Record<SfCallState, string> = {
  ringing: 'Ringing…',
  accepted: 'Connecting…',
  connected: 'Connected',
  ended: 'Call ended',
  missed: 'No answer',
  declined: 'Call declined',
  failed: 'The call could not connect',
};

export const ShopFloorCallPanel: React.FC<{ call: ShopFloorCall; withName: string }> = ({ call, withName }) => {
  const doc = call.call;
  const now = useNow(!!doc && call.connectedAt !== null);
  if (!doc) {
    return call.error ? (
      <p className="sf-call__error" role="alert" data-testid="sf-call-error">{call.error}</p>
    ) : null;
  }
  const live = SF_LIVE_CALL_STATES.includes(doc.state);
  return (
    <div className="sf-call" data-testid="sf-call-panel" data-state={doc.state} role="group" aria-label={`Voice call with ${withName}`}>
      <p className="sf-call__state" role="status">
        <strong>Voice call with {withName}</strong>
        <span data-testid="sf-call-state">{STATE_TEXT[doc.state] ?? doc.state}</span>
        {call.connectedAt !== null && (
          <span data-testid="sf-call-elapsed">{formatElapsed(now - call.connectedAt)}</span>
        )}
      </p>
      {doc.answered_by && (
        <p className="sf-call__who" data-testid="sf-call-answered-by">
          Answered by {doc.answered_by.name || 'shop staff'}
          {doc.answered_by.role_title ? ` · ${doc.answered_by.role_title}` : ''}
        </p>
      )}
      <p className="sf-call__note" data-testid="sf-call-not-recorded">This call is not recorded.</p>
      {call.error && <p className="sf-call__error" role="alert" data-testid="sf-call-error">{call.error}</p>}
      <div className="sf-call__actions">
        {live ? (
          <>
            <button type="button" className="sf-btn sf-btn--small" data-testid="sf-call-mute" aria-pressed={call.muted}
              onClick={call.toggleMute}>
              {call.muted ? 'Unmute microphone' : 'Mute microphone'}
            </button>
            <button type="button" className="sf-btn sf-btn--small sf-btn--danger" data-testid="sf-call-end" onClick={() => void call.end()}>
              End call
            </button>
          </>
        ) : (
          <button type="button" className="sf-btn sf-btn--small" data-testid="sf-call-dismiss" onClick={call.dismiss}>
            Close
          </button>
        )}
      </div>
      {/* the other side's voice; nothing is recorded */}
      <audio ref={call.remoteAudioRef} autoPlay hidden data-testid="sf-call-audio" />
    </div>
  );
};
