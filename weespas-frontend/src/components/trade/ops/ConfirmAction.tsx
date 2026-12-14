// ConfirmAction — a destructive shop-administration action that asks once before it runs.
//
// The first press only opens an inline "Are you sure?" step (the prompt, the confirm button, and
// "Keep" — which takes focus, so a stray Enter never confirms). Nothing is sent until the confirm
// button is pressed; the action itself (and the permission check that decided to offer it) is the
// caller's, unchanged.
import React, { useEffect, useRef, useState } from 'react';
import './ops.css';

interface ConfirmActionProps {
  /** The button's content (may include visually-hidden context for its accessible name). */
  children: React.ReactNode;
  /** The question asked in the confirm step, e.g. "End this offer now?". */
  prompt: string;
  /** The confirm button's text, e.g. "End now". */
  confirmLabel: string;
  onConfirm: () => void;
  disabled?: boolean;
  /** data-testid of the first button; the confirm button gets `${testId}-confirm`. */
  testId?: string;
  /** Row-sized (team__btn) rather than form-sized. */
  compact?: boolean;
}

const ConfirmAction: React.FC<ConfirmActionProps> = ({
  children, prompt, confirmLabel, onConfirm, disabled = false, testId, compact = false,
}) => {
  const [asking, setAsking] = useState(false);
  const keepRef = useRef<HTMLButtonElement>(null);
  const size = compact ? ' team__btn' : '';

  useEffect(() => {
    if (asking) keepRef.current?.focus();
  }, [asking]);

  if (!asking) {
    return (
      <button type="button" className={`seller-btn seller-btn--danger${size}`} disabled={disabled}
              data-testid={testId} onClick={() => setAsking(true)}>
        {children}
      </button>
    );
  }

  return (
    <span className="ops-confirm" role="group" aria-label={prompt} data-testid={testId ? `${testId}-ask` : undefined}>
      <span className="ops-confirm__prompt">{prompt}</span>
      <button type="button" className={`seller-btn seller-btn--danger-solid${size}`} disabled={disabled}
              data-testid={testId ? `${testId}-confirm` : undefined}
              onClick={() => { setAsking(false); onConfirm(); }}>
        {confirmLabel}
      </button>
      <button type="button" ref={keepRef} className={`seller-btn seller-btn--ghost${size}`} onClick={() => setAsking(false)}>
        Keep
      </button>
    </span>
  );
};

export default ConfirmAction;
