// src/components/admin/MemosManager.tsx
//
// Admin panel for platform memos: short notices shown to every signed-in user as dismissible banners
// (weespas/routers/memos.py). Two halves, in the conventions of FeaturedManager:
//   1. Compose — title, body, severity, placement (business workspace only, or everywhere), an optional link
//      with its label, and an optional start / end. The server validates everything again.
//   2. All memos — newest first, with their state; an active or scheduled memo can be withdrawn.
import React, { useCallback, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useToast } from '../../context/ToastContext';
import {
  createMemo, listAllMemos, withdrawMemo,
  type AdminMemo, type MemoCreatePayload, type MemoPlacement, type MemoSeverity, type MemoStatus,
} from '../../api/memos';

export const TITLE_MAX = 120;
export const BODY_MAX = 1000;

const SEVERITIES: { value: MemoSeverity; label: string }[] = [
  { value: 'info', label: 'Info' },
  { value: 'important', label: 'Important' },
  { value: 'critical', label: 'Critical' },
];
const PLACEMENTS: { value: MemoPlacement; label: string }[] = [
  { value: 'everywhere', label: 'Everywhere in the app' },
  { value: 'workspace', label: 'Business workspace only' },
];
const STATUS_LABEL: Record<MemoStatus, string> = {
  scheduled: 'Scheduled', active: 'Active', ended: 'Ended', withdrawn: 'Withdrawn',
};

/** Client-side mirror of the server's link rule: a relative path ("/…", not "//…") or an https URL. */
export function isAllowedMemoLink(url: string): boolean {
  if (/[\s\\]/.test(url)) return false;
  if (url.startsWith('/')) return !url.startsWith('//');
  try {
    const u = new URL(url);
    return u.protocol === 'https:' && !!u.hostname && !u.username && !u.password;
  } catch {
    return false;
  }
}

/** `<input type="datetime-local">` value (local time) → ISO string (UTC), or null when empty. */
function localToIso(value: string): string | null {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

function when(iso: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleString();
}

const EMPTY_FORM = {
  title: '', body: '', severity: 'info' as MemoSeverity, placement: 'everywhere' as MemoPlacement,
  linkUrl: '', linkLabel: '', startsAt: '', endsAt: '',
};

const MemosManager: React.FC<{ token: string }> = ({ token }) => {
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [form, setForm] = useState(EMPTY_FORM);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [processing, setProcessing] = useState<string | null>(null);

  const { data: memos, isLoading, isError } = useQuery({
    queryKey: ['adminMemos'],
    queryFn: () => listAllMemos(token),
  });

  const set = <K extends keyof typeof EMPTY_FORM>(k: K, v: (typeof EMPTY_FORM)[K]) =>
    setForm((f) => ({ ...f, [k]: v }));

  const refresh = useCallback(() => {
    queryClient.invalidateQueries({ queryKey: ['adminMemos'] });
    queryClient.invalidateQueries({ queryKey: ['memos'] });
  }, [queryClient]);

  const validate = (): string | null => {
    if (!form.title.trim()) return 'A title is required.';
    if (!form.body.trim()) return 'A message is required.';
    const link = form.linkUrl.trim();
    if (link && !isAllowedMemoLink(link)) return 'The link must be a path starting with "/" or an https:// address.';
    if (form.linkLabel.trim() && !link) return 'A link label needs a link.';
    const start = localToIso(form.startsAt);
    const end = localToIso(form.endsAt);
    if (end && new Date(end).getTime() <= new Date(start ?? Date.now()).getTime()) {
      return 'The end must be later than the start.';
    }
    return null;
  };

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const problem = validate();
    setError(problem);
    if (problem) return;
    const payload: MemoCreatePayload = {
      title: form.title.trim(),
      body: form.body.trim(),
      severity: form.severity,
      placement: form.placement,
      link_url: form.linkUrl.trim() || null,
      link_label: form.linkUrl.trim() ? form.linkLabel.trim() || null : null,
      starts_at: localToIso(form.startsAt),
      ends_at: localToIso(form.endsAt),
    };
    setSubmitting(true);
    try {
      await createMemo(token, payload);
      toast.success('Memo sent.');
      setForm(EMPTY_FORM);
      refresh();
    } catch {
      setError('Could not send this memo. Check the fields and try again.');
    } finally {
      setSubmitting(false);
    }
  };

  const onWithdraw = async (m: AdminMemo) => {
    setProcessing(m.id);
    try {
      await withdrawMemo(token, m.id);
      toast.success(`"${m.title}" withdrawn.`);
      refresh();
    } catch {
      toast.error('Could not withdraw this memo. Please try again.');
    } finally {
      setProcessing(null);
    }
  };

  return (
    <section className="admin-section memos-manager">
      <div className="admin-section__header">
        <div>
          <h3 className="admin-section__title">Memos</h3>
          <p className="admin-section__hint">
            Short notices every signed-in user sees as a banner until they close it — either everywhere in the
            app or only in the business workspace (point of sale / operations).
          </p>
        </div>
      </div>

      {/* ---- Compose ---- */}
      <div className="featured-block">
        <h4 className="featured-block__title">New memo</h4>
        <form className="memo-form" onSubmit={onSubmit} noValidate>
          <label className="memo-form__field">
            <span>Title</span>
            <input
              type="text"
              className="featured-search__input"
              value={form.title}
              maxLength={TITLE_MAX}
              onChange={(e) => set('title', e.target.value)}
            />
          </label>
          <label className="memo-form__field">
            <span>Message</span>
            <textarea
              className="featured-search__input"
              rows={3}
              value={form.body}
              maxLength={BODY_MAX}
              onChange={(e) => set('body', e.target.value)}
            />
            <small className="featured-muted">{form.body.length}/{BODY_MAX}</small>
          </label>
          <label className="memo-form__field">
            <span>Severity</span>
            <select
              className="featured-duration"
              value={form.severity}
              onChange={(e) => set('severity', e.target.value as MemoSeverity)}
            >
              {SEVERITIES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
            </select>
          </label>
          <label className="memo-form__field">
            <span>Show</span>
            <select
              className="featured-duration"
              value={form.placement}
              onChange={(e) => set('placement', e.target.value as MemoPlacement)}
            >
              {PLACEMENTS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
            </select>
          </label>
          <label className="memo-form__field">
            <span>Link (optional)</span>
            <input
              type="text"
              className="featured-search__input"
              placeholder="/path or https://…"
              value={form.linkUrl}
              onChange={(e) => set('linkUrl', e.target.value)}
            />
          </label>
          <label className="memo-form__field">
            <span>Link label (optional)</span>
            <input
              type="text"
              className="featured-search__input"
              maxLength={60}
              value={form.linkLabel}
              onChange={(e) => set('linkLabel', e.target.value)}
            />
          </label>
          <label className="memo-form__field">
            <span>Starts (optional — now if empty)</span>
            <input
              type="datetime-local"
              className="featured-search__input"
              value={form.startsAt}
              onChange={(e) => set('startsAt', e.target.value)}
            />
          </label>
          <label className="memo-form__field">
            <span>Ends (optional — until withdrawn if empty)</span>
            <input
              type="datetime-local"
              className="featured-search__input"
              value={form.endsAt}
              onChange={(e) => set('endsAt', e.target.value)}
            />
          </label>
          {error && <p className="featured-muted memo-form__error" role="alert">{error}</p>}
          <button className="stats-action-btn stats-action-btn--primary" type="submit" disabled={submitting}>
            {submitting ? 'Sending…' : 'Send memo'}
          </button>
        </form>
      </div>

      {/* ---- All memos ---- */}
      <div className="featured-block">
        <h4 className="featured-block__title">All memos{memos ? ` (${memos.length})` : ''}</h4>
        {isLoading && <p className="featured-muted">Loading…</p>}
        {isError && <p className="featured-muted">Could not load memos.</p>}
        {memos && memos.length === 0 && <p className="featured-muted">No memos yet.</p>}
        <ul className="featured-list">
          {memos?.map((m) => (
            <li key={m.id} className="featured-row">
              <div className="featured-row__main">
                <span className="featured-row__title">{m.title}</span>
                <span className="featured-row__meta">
                  {STATUS_LABEL[m.status]} · {m.severity} · {m.placement === 'workspace' ? 'Business workspace' : 'Everywhere'}
                </span>
                <span className="featured-row__expiry">
                  {when(m.starts_at)} → {m.ends_at ? when(m.ends_at) : 'until withdrawn'}
                </span>
              </div>
              {(m.status === 'active' || m.status === 'scheduled') && (
                <button
                  className="stats-action-btn"
                  disabled={processing === m.id}
                  onClick={() => onWithdraw(m)}
                  aria-label={`Withdraw ${m.title}`}
                >
                  {processing === m.id ? 'Working…' : 'Withdraw'}
                </button>
              )}
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
};

export default MemosManager;
