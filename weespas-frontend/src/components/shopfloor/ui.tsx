// Small shared pieces of the shop-floor UI: the focus-trapped dialog used for every consent and
// confirmation, the microphone indicator, avatars and time formatting.
import React, { useEffect, useId, useRef, useState } from 'react';
import TrustedImage from '../ui/TrustedImage';
import { useMicState } from './mic';

const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** m:ss */
export function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

/** Re-renders every `everyMs` while `active`; returns Date.now(). */
export function useNow(active: boolean, everyMs = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), everyMs);
    return () => clearInterval(id);
  }, [active, everyMs]);
  return now;
}

interface DialogProps {
  testId: string;
  title: string;
  onCancel: () => void;
  children: React.ReactNode;
}

/**
 * A modal dialog: role="dialog", aria-modal, labelled by its title; focus moves in, Tab cycles
 * inside, Escape cancels, and focus returns to whatever had it before.
 */
export const SfDialog: React.FC<DialogProps> = ({ testId, title, onCancel, children }) => {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const cancelRef = useRef(onCancel);
  cancelRef.current = onCancel;

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const node = ref.current;
    const first = node?.querySelector<HTMLElement>(FOCUSABLE);
    (first ?? node)?.focus();
    return () => {
      if (previous && typeof previous.focus === 'function' && document.contains(previous)) previous.focus();
    };
  }, []);

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      cancelRef.current();
      return;
    }
    if (e.key !== 'Tab') return;
    const items = Array.from(ref.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? []);
    if (items.length === 0) {
      e.preventDefault();
      return;
    }
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (e.shiftKey && (active === first || !ref.current?.contains(active))) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && (active === last || !ref.current?.contains(active))) {
      e.preventDefault();
      first.focus();
    }
  };

  return (
    <div className="sf-dialog__backdrop">
      <div
        ref={ref}
        className="sf-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid={testId}
        tabIndex={-1}
        onKeyDown={onKeyDown}
      >
        <h2 id={titleId} className="sf-dialog__title">{title}</h2>
        {children}
      </div>
    </div>
  );
};

let indicatorOwner: symbol | null = null;

/**
 * The microphone indicator: a red dot, the words, and the elapsed time — shown for as long as any
 * microphone track is live (a voice note being recorded, or a call), and removed only when the
 * tracks have been stopped. Several surfaces mount one; only the first shows it, so there is
 * exactly one on the page.
 */
export const MicIndicator: React.FC<{ className?: string }> = ({ className }) => {
  const mic = useMicState();
  const me = useRef(Symbol('mic-indicator'));
  const [owner, setOwner] = useState(false);
  const now = useNow(mic.live > 0);

  useEffect(() => {
    const id = me.current;
    if (indicatorOwner === null) {
      indicatorOwner = id;
      setOwner(true);
    }
    return () => {
      if (indicatorOwner === id) indicatorOwner = null;
    };
  }, []);

  const visible = owner && mic.live > 0;
  return (
    <div className={`sf-mic-live${className ? ` ${className}` : ''}`} aria-live="polite">
      {visible && (
        <span className="sf-mic-indicator" data-testid="sf-mic-indicator">
          <span className="sf-mic-indicator__dot" aria-hidden="true" />
          Microphone on · {formatElapsed(now - (mic.since ?? now))}
        </span>
      )}
    </div>
  );
};

/** A round avatar: the image when there is one the app may load, otherwise the initial. Decorative (the name is beside it). */
export const SfAvatar: React.FC<{ src?: string | null; name?: string | null; size?: number }> = ({ src, name, size = 28 }) => {
  const style = { width: size, height: size };
  const initial = (
    <span className="sf-avatar sf-avatar--initial" style={style} aria-hidden="true">
      {(name ?? '?').trim().charAt(0).toUpperCase() || '?'}
    </span>
  );
  if (!src) return initial;
  return <TrustedImage className="sf-avatar" src={src} alt="" style={style} fallback={initial} />;
};

/** "Development data" / "Provenance unknown" — nothing for a real shop. */
export const DevBadge: React.FC<{ development: boolean | null | undefined }> = ({ development }) => {
  if (development === false) return null;
  return (
    <span className="sf-dev-badge" data-testid="sf-dev-badge">
      {development === true ? 'Development data' : 'Provenance unknown'}
    </span>
  );
};
