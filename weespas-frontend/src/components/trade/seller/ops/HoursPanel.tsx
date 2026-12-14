// HoursPanel — one branch's weekly opening hours and its date exceptions (shop-operations.md §4.5–4.7).
//
// What is shown as "the hours in force" is the server's own answer (GET /shops/{id}/branch): the intervals,
// which of them run overnight, and whether the shop is open now. The editor only collects times and sends
// them; it never works out "open", "overnight" or "next change" itself. Saving replaces the weekly schedule
// of THIS shop; an exception replaces the schedule of one date.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import { useBranch, useBranchChange } from '../../../../hooks/useShopOperations';
import { useServerForm } from '../../../../hooks/useServerForm';
import type { CommerceSession } from '../../../../api/commerce';
import type { PermissionsMineOut } from '../../../../api/governance';
import { OPS_PERMISSION, type WeeklyInterval, type WeeklyIntervalIn } from '../../../../api/shopOperations';
import OpenStatus from '../../ops/OpenStatus';
import OpsField from '../../ops/OpsField';
import { NotAllowed, OpsRefusal } from '../../ops/OpsRefusal';
import ConfirmAction from '../../ops/ConfirmAction';
import { permits, weekdayName } from '../../ops/opsText';
import RadarLoader from '../../../ui/RadarLoader';

interface HoursPanelProps {
  session: CommerceSession;
  shopId: string;
  mine: PermissionsMineOut;
}

const DAYS = [0, 1, 2, 3, 4, 5, 6];
const MAX_PER_DAY = 3;
const editable = (weekly: WeeklyInterval[]): WeeklyIntervalIn[] => weekly.map(({ weekday, opens, closes }) => ({ weekday, opens, closes }));
const emptyException = { date: '', closed: true, opens: '', closes: '', note: '' };

const HoursPanel: React.FC<HoursPanelProps> = ({ session, shopId, mine }) => {
  const { toast } = useToast();
  const canRead = permits(mine, OPS_PERMISSION.storefrontRead);
  const canManage = permits(mine, OPS_PERMISSION.hoursManage);
  const branch = useBranch(session, shopId, canRead);
  const save = useBranchChange(session, shopId);
  const [acting, setActing] = useState<'weekly' | 'exception' | null>(null);
  const [exception, setException] = useState(emptyException);

  // The editor starts from the hours in force and is not wiped by a re-read while it is being edited.
  const saved = branch.data?.hours.weekly;
  const [draftOrNone, setDraft, acceptDraft] = useServerForm(saved ? editable(saved) : undefined);
  const draft = draftOrNone ?? [];

  if (!canRead) return <NotAllowed mine={mine} what="seeing this branch’s opening hours" permission={OPS_PERMISSION.storefrontRead} />;
  if (branch.isLoading) return <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the opening hours…</p>;
  if (branch.isError || !branch.data) return <OpsRefusal error={branch.error} lead="Couldn’t load the opening hours." />;

  const { hours, status, settings } = branch.data;
  const busy = save.isPending;
  const failed = (which: typeof acting) => (save.isError && acting === which ? <OpsRefusal error={save.error} lead="Not saved." /> : null);

  const setRow = (index: number, patch: Partial<WeeklyIntervalIn>) =>
    setDraft(draft.map((row, i) => (i === index ? { ...row, ...patch } : row)));

  const submitWeekly = (e: React.FormEvent) => {
    e.preventDefault();
    setActing('weekly');
    save.mutate({ kind: 'weekly', weekly: draft }, {
      onSuccess: (answer) => { toast.success('Weekly hours saved.'); if (answer) acceptDraft(editable(answer.hours.weekly)); },
    });
  };
  const submitException = (e: React.FormEvent) => {
    e.preventDefault();
    if (!exception.date) return;
    setActing('exception');
    const note = exception.note.trim() || null;
    save.mutate(
      {
        kind: 'exception',
        date: exception.date,
        // A time left empty is sent as missing: the backend answers `exception-interval-required`.
        body: exception.closed ? { closed: true, note } : { closed: false, opens: exception.opens || null, closes: exception.closes || null, note },
      },
      { onSuccess: () => { toast.success('Exception saved.'); setException(emptyException); } },
    );
  };
  const removeException = (date: string) => {
    setActing('exception');
    save.mutate({ kind: 'exception-remove', date }, { onSuccess: () => toast.success('Exception removed.') });
  };

  return (
    <section className="team__panel" aria-labelledby="ops-hours-h" data-testid="hours-panel">
      <div className="team__panel-head"><h2 id="ops-hours-h">Opening hours</h2></div>
      <OpenStatus status={status} />
      <p className="team__note">Times are in the shop’s timezone ({settings.timezone}).</p>

      <div className="team__table-wrap">
        <table className="team__table" data-testid="hours-weekly">
          <caption className="team__sr">The weekly hours in force, as the service holds them</caption>
          <thead><tr><th scope="col">Day</th><th scope="col">Hours in force</th></tr></thead>
          <tbody>
            {DAYS.map((d) => {
              const intervals = hours.weekly.filter((w) => w.weekday === d);
              return (
                <tr key={d} data-testid="hours-day" data-weekday={d}>
                  <th scope="row">{weekdayName(d)}</th>
                  <td>
                    {intervals.length === 0 ? <span className="team__muted">No hours</span>
                      : intervals.map((w) => `${w.opens}–${w.closes}${w.overnight ? ' (overnight, ends the next day)' : ''}`).join(', ')}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {hours.weekly.length === 0 && (
          <p className="team__state" role="status" data-testid="hours-empty">No weekly hours are set for this branch yet.</p>
        )}
      </div>

      {canManage ? (
        <form className="ops__form" onSubmit={submitWeekly} aria-labelledby="ops-weekly-h" data-testid="hours-weekly-form">
          <h3 id="ops-weekly-h">Change the weekly hours</h3>
          <p className="team__note">
            Up to {MAX_PER_DAY} intervals a day. A closing time at or before the opening time is sent as it is — the
            service treats it as running into the next day. A day without an interval has no hours.
          </p>
          {DAYS.map((d) => {
            const rows = draft.map((row, index) => ({ row, index })).filter(({ row }) => row.weekday === d);
            return (
              <fieldset key={d} className="team__fieldset" data-testid="hours-edit-day" data-weekday={d}>
                <legend>{weekdayName(d)}</legend>
                {rows.map(({ row, index }, n) => (
                  <div key={index} className="ops__inline">
                    <label className="team__sr" htmlFor={`hours-${d}-${n}-opens`}>{weekdayName(d)} interval {n + 1} opens</label>
                    <input id={`hours-${d}-${n}-opens`} type="time" required value={row.opens} disabled={busy}
                           onChange={(e) => setRow(index, { opens: e.target.value })} />
                    <span aria-hidden="true">–</span>
                    <label className="team__sr" htmlFor={`hours-${d}-${n}-closes`}>{weekdayName(d)} interval {n + 1} closes</label>
                    <input id={`hours-${d}-${n}-closes`} type="time" required value={row.closes} disabled={busy}
                           onChange={(e) => setRow(index, { closes: e.target.value })} />
                    <button type="button" className="seller-btn seller-btn--tertiary team__btn" disabled={busy}
                            onClick={() => setDraft(draft.filter((_, i) => i !== index))}>
                      Remove<span className="team__sr"> {weekdayName(d)} interval {n + 1}</span>
                    </button>
                  </div>
                ))}
                {rows.length < MAX_PER_DAY && (
                  <div>
                    <button type="button" className="seller-btn seller-btn--ghost team__btn" disabled={busy} data-testid="hours-add"
                            onClick={() => setDraft([...draft, { weekday: d, opens: '08:00', closes: '18:00' }])}>
                      Add hours<span className="team__sr"> on {weekdayName(d)}</span>
                    </button>
                  </div>
                )}
              </fieldset>
            );
          })}
          <div className="ops__actions">
            <button type="submit" className="seller-btn seller-btn--primary" disabled={busy} data-testid="hours-weekly-save">
              Save weekly hours
            </button>
          </div>
          {failed('weekly')}
        </form>
      ) : (
        <p className="team__note" data-testid="hours-readonly">Your role here does not include changing the opening hours.</p>
      )}

      <h3>Date exceptions</h3>
      {hours.exceptions.length === 0 ? (
        <p className="team__state" role="status" data-testid="exceptions-empty">No exceptions from today onwards.</p>
      ) : (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="exceptions-table">
            <caption className="team__sr">Dates on which the weekly hours are replaced</caption>
            <thead>
              <tr>
                <th scope="col">Date</th><th scope="col">That day</th><th scope="col">Note</th>
                {canManage && <th scope="col"><span className="team__sr">Actions</span></th>}
              </tr>
            </thead>
            <tbody>
              {hours.exceptions.map((x) => (
                <tr key={x.date} data-testid="exception-row" data-date={x.date}>
                  <th scope="row">{x.date}</th>
                  <td>{x.closed ? 'Closed' : `${x.opens}–${x.closes}`}</td>
                  <td>{x.note ?? '—'}</td>
                  {canManage && (
                    <td>
                      <ConfirmAction compact disabled={busy} testId="exception-remove" prompt={`Remove the exception on ${x.date}?`}
                                     confirmLabel="Remove" onConfirm={() => removeException(x.date)}>
                        Remove<span className="team__sr"> the exception on {x.date}</span>
                      </ConfirmAction>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {canManage && (
        <form className="ops__form" onSubmit={submitException} aria-labelledby="ops-exception-h" data-testid="exception-form">
          <h3 id="ops-exception-h">Add or replace an exception</h3>
          <div className="ops__row">
            <OpsField id="exception-date" label="Date" type="date" required value={exception.date} disabled={busy}
                      onChange={(v) => setException({ ...exception, date: v })} />
            <label className="seller-toggle">
              <input type="checkbox" checked={exception.closed} disabled={busy} data-testid="exception-closed"
                     onChange={(e) => setException({ ...exception, closed: e.target.checked })} />
              Closed all day
            </label>
            {!exception.closed && (
              <>
                <OpsField id="exception-opens" label="Opens" type="time" narrow value={exception.opens} disabled={busy}
                          onChange={(v) => setException({ ...exception, opens: v })} />
                <OpsField id="exception-closes" label="Closes" type="time" narrow value={exception.closes} disabled={busy}
                          onChange={(v) => setException({ ...exception, closes: v })} />
              </>
            )}
            <OpsField id="exception-note" label="Note" hint="optional" maxLength={200} value={exception.note} disabled={busy}
                      onChange={(v) => setException({ ...exception, note: v })} />
          </div>
          <div className="ops__actions">
            <button type="submit" className="seller-btn seller-btn--primary" disabled={busy} data-testid="exception-save">Save exception</button>
          </div>
          {failed('exception')}
        </form>
      )}
    </section>
  );
};

export default HoursPanel;
