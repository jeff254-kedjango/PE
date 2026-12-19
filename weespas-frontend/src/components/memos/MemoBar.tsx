// MemoBar — Weespas memos shown as open items until the person closes them.
//
// Platform staff send memos (admin → Memos). A memo pinned to the business workspace appears at the top of the
// shop's workspace (the POS / operations pages); an "everywhere" memo appears under the navigation on every
// page. Each stays until its reader closes it — closing is recorded server-side, so it stays closed on every
// device — or until it is withdrawn or its window ends.
//
// What a memo says is rendered as text only. A memo link is followed only when it is a path inside this app
// or an https URL (the backend validates the same rule; this is the second check, not the first).
import React from 'react';
import { Link } from 'react-router';
import { useMemos } from '../../hooks/useMemos';
import type { Memo } from '../../api/memos';
import './MemoBar.css';

function safeLink(url: string | null | undefined): { internal: boolean; href: string } | null {
  if (!url) return null;
  if (url.startsWith('/') && !url.startsWith('//')) return { internal: true, href: url };
  try {
    const u = new URL(url);
    return u.protocol === 'https:' ? { internal: false, href: u.toString() } : null;
  } catch {
    return null;
  }
}

const SEVERITY_LABEL: Record<string, string> = { info: 'Memo', important: 'Important', critical: 'Action needed' };

export const MemoItem: React.FC<{ memo: Memo; onClose: () => void }> = ({ memo, onClose }) => {
  const link = safeLink(memo.link_url);
  const label = memo.link_label || 'Open';
  return (
    <article className={`memo memo--${memo.severity}`} role={memo.severity === 'critical' ? 'alert' : 'status'} data-testid="memo" data-memo-id={memo.id}>
      <span className="memo__mark" aria-hidden="true">{memo.severity === 'info' ? 'i' : '!'}</span>
      <div className="memo__text">
        <p className="memo__eyebrow">{SEVERITY_LABEL[memo.severity] ?? 'Memo'} · from Weespas</p>
        <h3 className="memo__title">{memo.title}</h3>
        {memo.body && <p className="memo__body">{memo.body}</p>}
      </div>
      {link && (link.internal
        ? <Link to={link.href} className="memo__action" data-testid="memo-link">{label}</Link>
        : <a href={link.href} className="memo__action" target="_blank" rel="noopener noreferrer" data-testid="memo-link">{label}</a>)}
      <button type="button" className="memo__close" onClick={onClose} aria-label={`Close the memo: ${memo.title}`} data-testid="memo-close">×</button>
    </article>
  );
};

const MemoBar: React.FC<{ placement: 'workspace' | 'everywhere'; className?: string }> = ({ placement, className }) => {
  const { memos, dismiss } = useMemos(placement);
  if (!memos.length) return null;
  return (
    <section className={`memo-bar memo-bar--${placement}${className ? ` ${className}` : ''}`} aria-label="Memos from Weespas" data-testid={`memo-bar-${placement}`}>
      {memos.map((m) => <MemoItem key={m.id} memo={m} onClose={() => dismiss(m.id)} />)}
    </section>
  );
};

export default MemoBar;
