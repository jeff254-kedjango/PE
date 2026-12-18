// DelegationsPanel — financial delegations of one shop (Commerce M10 / WP-C10; docs/commerce/financial-authority.md).
//
// A delegation is a Manager lending EXACT payment actions to ONE Staff member of the shop, from a start to an
// expiry, with a reason. What this screen offers follows the financial-authority answer and nothing else:
//   * "Delegations you hold" — the delegations the caller received here (`authority.delegations`), with their
//     state as the service reports it and every use the caller made of them;
//   * the shop's delegations — only when `staff.delegation.read` is `allowed` for the caller;
//   * Grant — only when `staff.delegation.grant` is `allowed`; the actions offered are exactly the ones the answer
//     lists as lendable (`delegable`). The server refuses anything wider, and that refusal is shown;
//   * Revoke — only when `staff.delegation.revoke` is `allowed` (the Owner; a Manager who may grant), with a reason.
// Under default deny (no Owner-approved financial authority) a Manager can lend nothing: the screen says why.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import type { CommerceSession } from '../../../../api/commerce';
import type { PermissionsMineOut } from '../../../../api/governance';
import {
  DELEGATION_STATES, FIN_PERMISSION, REASON_MAX, REASON_MIN, type Delegation, type FinancialAuthority,
} from '../../../../api/finance';
import { useMembers } from '../../../../hooks/useGovernance';
import { useDelegation, useDelegationChange, useDelegations } from '../../../../hooks/useFinance';
import PersonId from '../team/PersonId';
import { formatWhen, roleLabel } from '../team/teamText';
import { formatMoney, permits } from '../../ops/opsText';
import RadarLoader from '../../../ui/RadarLoader';
import { delegationStateLabel, denialReason, localInputToIso, permissionLabel, recordTypeLabel } from './financeText';
import { FinanceRefusal } from './FinanceParts';

interface DelegationsPanelProps {
  session: CommerceSession;
  shopId: string;
  authority: FinancialAuthority;
  mine: PermissionsMineOut;
  me: string | null;
}

const allowed = (authority: FinancialAuthority, permission: string) => authority.permissions[permission] === 'allowed';

const Actions: React.FC<{ actions: string[] }> = ({ actions }) => (
  <ul className="team__list" data-testid="delegation-actions">
    {actions.map((k) => <li key={k} data-action={k}>{permissionLabel(k)}</li>)}
  </ul>
);

const Uses: React.FC<{ delegation: Delegation }> = ({ delegation: d }) => {
  if (d.uses === null) return null;
  if (d.uses.length === 0) return <p className="team__state" role="status" data-testid="delegation-no-uses">This delegation has not been used.</p>;
  return (
    <div className="team__table-wrap">
      <table className="team__table" data-testid="delegation-uses">
        <caption className="team__sr">Every financial record written under this delegation</caption>
        <thead><tr><th scope="col">When</th><th scope="col">Record</th><th scope="col">Amount</th><th scope="col">Order</th></tr></thead>
        <tbody>
          {d.uses.map((u) => (
            <tr key={u.record_id} data-testid="delegation-use">
              <td>{formatWhen(u.at)}</td>
              <th scope="row">{recordTypeLabel(u.record_type)}<span className="team__sub">{permissionLabel(u.permission)}</span></th>
              <td className="ops__num">{formatMoney(u.amount_cents, u.currency)}</td>
              <td><code className="team__id">{u.shop_order_id}</code></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

/** The delegations the caller RECEIVED in this shop, and what each lends right now. */
const Held: React.FC<{ authority: FinancialAuthority }> = ({ authority }) => {
  if (authority.role !== 'staff' && authority.delegations.length === 0) return null;
  return (
    <div data-testid="delegations-held">
      <h3>Delegations you hold in this shop</h3>
      {authority.delegations.length === 0 && (
        <p className="team__state" role="status" data-testid="delegations-held-none">
          You hold no delegation here. A Staff member records money only under a delegation from the shop’s Manager.
        </p>
      )}
      {authority.delegations.map((d) => (
        <div key={d.id} className="team__detail" data-testid="delegation-held" data-delegation-id={d.id} data-state={d.state}>
          <p className="ops__state">
            {delegationStateLabel(d.state)}
            <span className="team__sub">from {formatWhen(d.starts_at)} until {formatWhen(d.expires_at)} · lent by <PersonId uuid={d.granted_by} /></span>
          </p>
          <Actions actions={d.actions} />
          <p className="team__sub">Reason given: {d.reason}</p>
          {d.revocation && <p className="team__refusal" data-testid="delegation-revocation">Revoked {formatWhen(d.revocation.revoked_at)} by {roleLabel(d.revocation.revoked_role)}. Reason: {d.revocation.reason}</p>}
          <Uses delegation={d} />
        </div>
      ))}
      <p className="team__note">What a delegation lends is decided by the service at the moment of each action — the list of what you may do now is above.</p>
    </div>
  );
};

const GrantForm: React.FC<DelegationsPanelProps> = ({ session, shopId, authority, mine }) => {
  const { toast } = useToast();
  const change = useDelegationChange(session, shopId);
  const canList = permits(mine, 'staff.member.read');
  const members = useMembers(session, mine.business_id, false, canList);
  const staff = (members.data?.members ?? []).filter((m) => m.role === 'staff' && m.state === 'active' && (!m.shop_id || m.shop_id === shopId));
  const lendable = authority.delegable ?? [];
  const [person, setPerson] = useState('');
  const [actions, setActions] = useState<string[]>([]);
  const [starts, setStarts] = useState('');
  const [expires, setExpires] = useState('');
  const [reason, setReason] = useState('');

  const expiresIso = localInputToIso(expires);
  const startsIso = localInputToIso(starts);
  const trimmed = reason.trim();
  const valid = person.trim() !== '' && actions.length > 0 && expiresIso !== null && (starts === '' || startsIso !== null)
    && trimmed.length >= REASON_MIN;
  const busy = change.isPending;
  const toggle = (k: string) => setActions((now) => (now.includes(k) ? now.filter((x) => x !== k) : [...now, k]));

  if (lendable.length === 0) {
    return (
      <p className="team__note" data-testid="delegation-nothing-lendable">
        The service lists no payment action you may lend right now, so there is nothing to delegate.
      </p>
    );
  }

  return (
    <form className="ops__form" aria-label="Lend payment actions to a Staff member" data-testid="delegation-grant-form"
          onSubmit={(e) => {
            e.preventDefault();
            if (!valid || busy || !expiresIso) return;
            change.mutate(
              { kind: 'grant', body: { staff_user_uuid: person.trim(), actions, expires_at: expiresIso, ...(startsIso ? { starts_at: startsIso } : {}), reason: trimmed } },
              { onSuccess: () => { toast.success('Delegation granted.'); setActions([]); setReason(''); setStarts(''); setExpires(''); } },
            );
          }}>
      <h3>Lend payment actions to a Staff member</h3>
      <p className="team__note">
        A delegation lends exactly the actions you tick to one Staff member of this shop until it expires or is revoked. It
        can never lend more than you hold, and the Staff member cannot lend it on.
      </p>
      <div className="seller-field">
        <label htmlFor="delegation-staff">Staff member</label>
        {staff.length > 0 ? (
          <select id="delegation-staff" value={person} required disabled={busy} onChange={(e) => setPerson(e.target.value)} data-testid="delegation-staff">
            <option value="">Choose a Staff member of this shop…</option>
            {staff.map((m) => <option key={m.membership_id ?? m.user_uuid} value={m.user_uuid}>{m.user_uuid}{m.duty_profile ? ` — ${m.duty_profile}` : ''}</option>)}
          </select>
        ) : (
          <>
            <input id="delegation-staff" type="text" maxLength={255} value={person} required disabled={busy}
                   placeholder="the Staff member’s Weespas user ID" onChange={(e) => setPerson(e.target.value)} data-testid="delegation-staff" />
            <span className="seller-field__hint" data-testid="delegation-staff-hint">
              {members.isLoading ? 'Loading the shop’s Staff…'
                : canList && members.data ? 'The service lists no active Staff member for this shop. '
                  : 'The service does not give you the list of Staff here. '}
              The service checks that the person is an active Staff member of this shop.
            </span>
          </>
        )}
      </div>
      <fieldset className="seller-field" data-testid="delegation-lendable">
        <legend>Actions to lend <span className="seller-field__hint">(the ones the service says you may lend now)</span></legend>
        {lendable.map((k) => (
          <label key={k} className="seller-toggle">
            <input type="checkbox" checked={actions.includes(k)} disabled={busy} onChange={() => toggle(k)} data-testid="delegation-action" data-action={k} />
            {permissionLabel(k)}
          </label>
        ))}
      </fieldset>
      <div className="seller-field seller-field--narrow">
        <label htmlFor="delegation-starts">Starts <span className="seller-field__hint">(optional — now if left empty)</span></label>
        <input id="delegation-starts" type="datetime-local" value={starts} disabled={busy} onChange={(e) => setStarts(e.target.value)} data-testid="delegation-starts" />
      </div>
      <div className="seller-field seller-field--narrow">
        <label htmlFor="delegation-expires">Expires <span className="seller-field__hint">(required — your device’s clock)</span></label>
        <input id="delegation-expires" type="datetime-local" value={expires} required disabled={busy} onChange={(e) => setExpires(e.target.value)} data-testid="delegation-expires" />
      </div>
      <div className="seller-field">
        <label htmlFor="delegation-reason">Reason <span className="seller-field__hint">(required, {REASON_MIN}–{REASON_MAX} characters)</span></label>
        <textarea id="delegation-reason" className="seller-field__textarea" required minLength={REASON_MIN} maxLength={REASON_MAX} value={reason}
                  disabled={busy} onChange={(e) => setReason(e.target.value)} data-testid="delegation-reason" />
      </div>
      <div className="ops__actions">
        <button type="submit" className="seller-btn seller-btn--primary" disabled={!valid || busy} data-testid="delegation-grant">
          {busy ? 'Granting…' : 'Grant the delegation'}
        </button>
      </div>
      {change.isError && <FinanceRefusal error={change.error} lead="Nothing was granted." />}
    </form>
  );
};

const DelegationDetail: React.FC<DelegationsPanelProps & { delegationId: string; onClose: () => void }> = ({ session, shopId, authority, me, delegationId, onClose }) => {
  const { toast } = useToast();
  const query = useDelegation(session, shopId, delegationId);
  const change = useDelegationChange(session, shopId);
  const [revoking, setRevoking] = useState(false);
  const [reason, setReason] = useState('');
  const d = query.data;
  const trimmed = reason.trim();
  const live = !!d && (d.state === 'active' || d.state === 'scheduled');
  const canRevoke = allowed(authority, FIN_PERMISSION.delegationRevoke);

  return (
    <div className="team__detail" role="region" aria-label="Delegation" data-testid="delegation-detail">
      <div className="team__panel-head">
        <h3>Delegation</h3>
        <button type="button" className="seller-btn seller-btn--tertiary team__btn" onClick={onClose}>Close</button>
      </div>
      {query.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the delegation…</p>}
      {query.isError && <FinanceRefusal error={query.error} lead="Couldn’t load this delegation." />}
      {d && (
        <>
          <dl className="team__dl">
            <dt>State</dt><dd data-testid="delegation-detail-state" data-state={d.state}>{delegationStateLabel(d.state)}</dd>
            <dt>Staff member</dt><dd><PersonId uuid={d.staff_user_uuid} me={me} /></dd>
            <dt>Lent by</dt><dd><PersonId uuid={d.granted_by} me={me} /></dd>
            <dt>From</dt><dd>{formatWhen(d.starts_at)}</dd>
            <dt>Until</dt><dd>{formatWhen(d.expires_at)}</dd>
            <dt>Reason</dt><dd>{d.reason}</dd>
            <dt>Actions lent</dt><dd><Actions actions={d.actions} /></dd>
            {d.revocation && (
              <>
                <dt>Revoked</dt>
                <dd data-testid="delegation-revocation">
                  {formatWhen(d.revocation.revoked_at)} by {roleLabel(d.revocation.revoked_role)} (<PersonId uuid={d.revocation.revoked_by} me={me} />). Reason: {d.revocation.reason}
                </dd>
              </>
            )}
          </dl>
          <Uses delegation={d} />
          {live && canRevoke && !revoking && (
            <button type="button" className="seller-btn seller-btn--danger" onClick={() => setRevoking(true)} data-testid="delegation-revoke-open">Revoke this delegation…</button>
          )}
          {live && canRevoke && revoking && (
            <form className="ops__form" aria-label="Revoke the delegation" data-testid="delegation-revoke-form"
                  onSubmit={(e) => {
                    e.preventDefault();
                    change.mutate({ kind: 'revoke', delegationId, reason: trimmed },
                      { onSuccess: () => { toast.success('Delegation revoked. It lends nothing from now on.'); setRevoking(false); setReason(''); } });
                  }}>
              <div className="seller-field">
                <label htmlFor="delegation-revoke-reason">Reason <span className="seller-field__hint">(required, {REASON_MIN}–{REASON_MAX} characters)</span></label>
                <textarea id="delegation-revoke-reason" className="seller-field__textarea" required minLength={REASON_MIN} maxLength={REASON_MAX}
                          value={reason} disabled={change.isPending} onChange={(e) => setReason(e.target.value)} data-testid="delegation-revoke-reason" />
              </div>
              <div className="ops__actions">
                <button type="submit" className="seller-btn seller-btn--danger" disabled={change.isPending || trimmed.length < REASON_MIN} data-testid="delegation-revoke-confirm">
                  {change.isPending ? 'Revoking…' : 'Revoke the delegation'}
                </button>
                <button type="button" className="seller-btn seller-btn--ghost" disabled={change.isPending} onClick={() => setRevoking(false)}>Keep it</button>
              </div>
            </form>
          )}
          {live && !canRevoke && (
            <p className="team__note" data-testid="delegation-no-revoke">
              The service does not allow you to revoke delegations here: {denialReason(authority, FIN_PERMISSION.delegationRevoke)}.
            </p>
          )}
          {change.isError && <FinanceRefusal error={change.error} lead="Nothing was changed." />}
        </>
      )}
    </div>
  );
};

const DelegationsPanel: React.FC<DelegationsPanelProps> = (props) => {
  const { session, shopId, authority, me } = props;
  const canRead = allowed(authority, FIN_PERMISSION.delegationRead);
  const canGrant = allowed(authority, FIN_PERMISSION.delegationGrant);
  const [state, setState] = useState('');
  const [open, setOpen] = useState<string | null>(null);
  const list = useDelegations(session, shopId, state || undefined, canRead);
  const rows = list.data?.items ?? [];

  return (
    <section className="team__panel" aria-labelledby="finance-delegations-h" data-testid="delegations-panel">
      <div className="team__panel-head">
        <h2 id="finance-delegations-h">Delegations</h2>
        {canRead && (
          <label className="team__filter">
            State
            <select value={state} onChange={(e) => setState(e.target.value)} data-testid="delegations-state">
              <option value="">Any</option>
              {DELEGATION_STATES.map((s) => <option key={s} value={s}>{delegationStateLabel(s)}</option>)}
            </select>
          </label>
        )}
      </div>

      <Held authority={authority} />

      {canGrant ? <GrantForm {...props} /> : authority.role !== 'staff' && (
        <p className="team__note" data-testid="delegation-grant-denied" data-reason={authority.reasons[FIN_PERMISSION.delegationGrant] ?? ''}>
          {authority.role === 'owner'
            ? 'The Owner does not lend payment actions: a Manager lends part of the authority the Owner approved for it. The Owner can revoke any delegation.'
            : `The service does not allow you to lend payment actions: ${denialReason(authority, FIN_PERMISSION.delegationGrant)}.`}
        </p>
      )}

      {!canRead && authority.role !== 'staff' && (
        <p className="team__note" data-testid="delegations-read-denied" data-reason={authority.reasons[FIN_PERMISSION.delegationRead] ?? ''}>
          The service does not give you the shop’s delegations: {denialReason(authority, FIN_PERMISSION.delegationRead)}. Nothing was requested.
        </p>
      )}
      {canRead && (
        <>
          <h3>Delegations of this shop</h3>
          {list.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the delegations…</p>}
          {list.isError && <FinanceRefusal error={list.error} lead="Couldn’t load the delegations." />}
          {list.data && rows.length === 0 && (
            <p className="team__state" role="status" data-testid="delegations-empty">
              {state ? `No delegation in state “${delegationStateLabel(state)}”.` : 'No delegation has been granted in this shop.'}
            </p>
          )}
          {rows.length > 0 && (
            <div className="team__table-wrap">
              <table className="team__table" data-testid="delegations-table">
                <caption className="team__sr">Financial delegations of this shop, newest first</caption>
                <thead>
                  <tr>
                    <th scope="col">Staff member</th><th scope="col">Actions lent</th><th scope="col">From</th><th scope="col">Until</th>
                    <th scope="col">State</th><th scope="col">Lent by</th><th scope="col"><span className="team__sr">Open</span></th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((d) => (
                    <tr key={d.id} data-testid="delegation-row" data-delegation-id={d.id} data-state={d.state} aria-current={open === d.id ? 'true' : undefined}>
                      <th scope="row"><PersonId uuid={d.staff_user_uuid} me={me} /></th>
                      <td>{d.actions.map(permissionLabel).join('; ')}</td>
                      <td>{formatWhen(d.starts_at)}</td>
                      <td>{formatWhen(d.expires_at)}</td>
                      <td>{delegationStateLabel(d.state)}</td>
                      <td><PersonId uuid={d.granted_by} me={me} /></td>
                      <td>
                        <button type="button" className="seller-btn seller-btn--ghost team__btn" onClick={() => setOpen(d.id)} data-testid="delegation-open">
                          View<span className="team__sr"> the delegation to {d.staff_user_uuid}</span>
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {open && <DelegationDetail key={open} {...props} delegationId={open} onClose={() => setOpen(null)} />}
        </>
      )}
    </section>
  );
};

export default DelegationsPanel;
