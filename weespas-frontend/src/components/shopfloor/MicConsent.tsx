// The microphone consent dialog. Asked once per chat-window / console session (remembered in
// memory only — see mic.ts); it states the purpose, and nothing asks the browser for the
// microphone before "Allow" is pressed.
import React, { useCallback, useRef, useState } from 'react';
import { giveMicConsent, micConsentGiven } from './mic';
import { SfDialog } from './ui';

export type MicPurpose = 'voice-note' | 'call';

const PURPOSE: Record<MicPurpose, string> = {
  'voice-note': 'to record a voice note that you can listen to, then send or discard',
  call: 'for a live voice call. The call is not recorded',
};

/**
 * `request(purpose)` resolves true once consent has been given (at once if it already was in this
 * session), false if the dialog was cancelled. Render `dialog` somewhere in the tree.
 */
export function useMicConsent(otherParty: string): {
  request: (purpose: MicPurpose) => Promise<boolean>;
  dialog: React.ReactNode;
} {
  const [purpose, setPurpose] = useState<MicPurpose | null>(null);
  const resolver = useRef<((ok: boolean) => void) | null>(null);

  const request = useCallback((p: MicPurpose) => {
    if (micConsentGiven()) return Promise.resolve(true);
    resolver.current?.(false);
    return new Promise<boolean>((resolve) => {
      resolver.current = resolve;
      setPurpose(p);
    });
  }, []);

  const settle = (ok: boolean) => {
    if (ok) giveMicConsent();
    setPurpose(null);
    const resolve = resolver.current;
    resolver.current = null;
    resolve?.(ok);
  };

  const dialog = purpose ? (
    <SfDialog testId="sf-mic-consent" title="Use your microphone?" onCancel={() => settle(false)}>
      <p className="sf-dialog__text">
        Your microphone will be used {PURPOSE[purpose]}, in your conversation with {otherParty}. An indicator is shown
        for as long as the microphone is on.
      </p>
      <div className="sf-dialog__actions">
        <button type="button" className="sf-btn" data-testid="sf-mic-consent-cancel" onClick={() => settle(false)}>
          Cancel
        </button>
        <button type="button" className="sf-btn sf-btn--primary" data-testid="sf-mic-consent-accept" onClick={() => settle(true)}>
          Allow microphone
        </button>
      </div>
    </SfDialog>
  ) : null;

  return { request, dialog };
}
