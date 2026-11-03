import React, { useEffect, useId, useRef, useState } from 'react';
import './CodeEntryForm.css';

export const CODE_LENGTH = 6;

interface CodeEntryFormProps {
  /** Where the code went, already safe to show (a masked hint or the number the user typed). */
  sentTo: React.ReactNode;
  /** Verify the code. Reject (throw) to show an error; the form stays usable for a retry. */
  onVerify: (code: string) => Promise<void> | void;
  /** Ask for a new code. Resolve with the new timings, or reject to show an error. */
  onResend: () => Promise<{ expiresIn?: number; resendAfter?: number } | void>;
  /** Seconds the current code is valid for, counted from when this form mounted. */
  expiresIn: number;
  /** Seconds before a new code may be requested. */
  resendAfter: number;
  /** A request is in flight elsewhere (shared auth loading flag). */
  busy: boolean;
  /** Error from the last verify/resend, already human-readable. */
  error: string;
  /** Seconds the server asked us to wait (429) — extends the resend countdown. */
  retryAfter?: number;
  submitLabel: string;
  busyLabel: string;
  /** Optional "use a different number / edit details" escape hatch. */
  onBack?: () => void;
  backLabel?: string;
}

function clock(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${s.toString().padStart(2, '0')}`;
}

/**
 * The "enter the 6-digit code" step shared by sign-in and sign-up.
 *
 * - The code only ever comes from the user's phone: nothing here can display one.
 * - Verify and Resend are disabled while a request is in flight, and a ref guards against a
 *   double submit landing inside the same tick (before the disabled state has rendered).
 * - Resend is disabled for the cooldown the server announced. That is a courtesy: the server
 *   enforces the limit regardless and its 429 is shown if the button is somehow pressed early.
 * - Expiry is shown in words (not just a colour or a ticking clock) and announced once.
 */
const CodeEntryForm: React.FC<CodeEntryFormProps> = ({
  sentTo,
  onVerify,
  onResend,
  expiresIn,
  resendAfter,
  busy,
  error,
  retryAfter,
  submitLabel,
  busyLabel,
  onBack,
  backLabel = 'Go back',
}) => {
  const [code, setCode] = useState('');
  const [localError, setLocalError] = useState('');
  const [notice, setNotice] = useState('');
  const [resendIn, setResendIn] = useState(Math.max(0, Math.ceil(resendAfter)));
  const [expiresLeft, setExpiresLeft] = useState(Math.max(0, Math.ceil(expiresIn)));
  const [working, setWorking] = useState(false);
  const inFlight = useRef(false);
  // Set when focus should return to the code field once it is enabled again (a disabled
  // input cannot take focus, so this can't be done while the request is still in flight).
  const refocus = useRef(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const baseId = useId();
  const inputId = `${baseId}-code`;
  const hintId = `${baseId}-hint`;
  const errorId = `${baseId}-error`;

  // One 1-second tick drives both countdowns.
  useEffect(() => {
    const timer = setInterval(() => {
      setResendIn((s) => (s > 0 ? s - 1 : 0));
      setExpiresLeft((s) => (s > 0 ? s - 1 : 0));
    }, 1000);
    return () => clearInterval(timer);
  }, []);

  // A server-imposed wait (429) pushes the resend countdown out.
  useEffect(() => {
    if (retryAfter && retryAfter > 0) {
      setResendIn((s) => Math.max(s, Math.ceil(retryAfter)));
    }
  }, [retryAfter]);

  // Move focus to the code field when this step appears (it replaced the previous form).
  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  const expired = expiresLeft <= 0;
  const disabled = busy || working;
  const shownError = localError || error;

  // After a failed verify or a resend, put the cursor back in the code field so a keyboard or
  // screen-reader user can retry without hunting for it.
  useEffect(() => {
    if (!disabled && refocus.current) {
      refocus.current = false;
      inputRef.current?.focus();
    }
  }, [disabled]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (inFlight.current || disabled) return;
    setNotice('');
    if (code.length !== CODE_LENGTH) {
      setLocalError(`Enter the full ${CODE_LENGTH}-digit code.`);
      inputRef.current?.focus();
      return;
    }
    setLocalError('');
    inFlight.current = true;
    setWorking(true);
    try {
      await onVerify(code);
    } catch {
      // The parent renders the message via `error`; clear the field and refocus for a retry.
      setCode('');
      refocus.current = true;
    } finally {
      inFlight.current = false;
      setWorking(false);
    }
  };

  const handleResend = async () => {
    if (inFlight.current || disabled || resendIn > 0) return;
    setLocalError('');
    setNotice('');
    inFlight.current = true;
    setWorking(true);
    try {
      const next = await onResend();
      setCode('');
      setResendIn(Math.max(0, Math.ceil(next?.resendAfter ?? resendAfter)));
      setExpiresLeft(Math.max(0, Math.ceil(next?.expiresIn ?? expiresIn)));
      setNotice('We sent a new code. The previous code no longer works.');
    } catch {
      // Message comes from the parent via `error` (and `retryAfter` for a 429).
    } finally {
      inFlight.current = false;
      refocus.current = true;
      setWorking(false);
    }
  };

  return (
    <form className="code-entry" onSubmit={handleSubmit} noValidate aria-busy={disabled}>
      <p className="code-entry__sent" id={hintId}>
        Enter the {CODE_LENGTH}-digit code we sent to <strong>{sentTo}</strong>.
      </p>

      {shownError && (
        <div className="code-entry__alert" role="alert" id={errorId}>
          <span className="code-entry__alert-icon" aria-hidden="true">!</span>
          <span>{shownError}</span>
        </div>
      )}

      {/* Announced politely, once per change: a new code was sent / the code has expired. */}
      <div className="code-entry__status" role="status" aria-live="polite">
        {notice && <p className="code-entry__notice">{notice}</p>}
        {expired ? (
          <p className="code-entry__expired">
            <span className="code-entry__alert-icon" aria-hidden="true">!</span>
            This code has expired. Request a new one to continue.
          </p>
        ) : null}
      </div>

      <label className="code-entry__label" htmlFor={inputId}>
        Verification code
      </label>
      <input
        id={inputId}
        ref={inputRef}
        className="code-entry__input"
        type="text"
        name="one-time-code"
        inputMode="numeric"
        pattern="[0-9]*"
        autoComplete="one-time-code"
        maxLength={CODE_LENGTH}
        placeholder="••••••"
        value={code}
        onChange={(e) => {
          setCode(e.target.value.replace(/\D/g, '').slice(0, CODE_LENGTH));
          if (localError) setLocalError('');
        }}
        aria-describedby={shownError ? `${hintId} ${errorId}` : hintId}
        aria-invalid={shownError ? true : undefined}
        disabled={disabled}
      />

      {!expired && (
        // Not a live region: a clock that changes every second must not be read out each tick.
        <p className="code-entry__timer">Code expires in {clock(expiresLeft)}</p>
      )}

      <button type="submit" className="code-entry__submit" disabled={disabled || expired}>
        {disabled ? busyLabel : submitLabel}
      </button>

      <button
        type="button"
        className="code-entry__resend"
        onClick={handleResend}
        disabled={disabled || resendIn > 0}
      >
        {resendIn > 0 ? `Send a new code in ${resendIn}s` : "Didn't get it? Send a new code"}
      </button>

      {onBack && (
        <button type="button" className="code-entry__back" onClick={onBack} disabled={disabled}>
          {backLabel}
        </button>
      )}
    </form>
  );
};

export default CodeEntryForm;
