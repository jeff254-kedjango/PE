// MembersPanel — the people of a business, for its Owner: the Owner first, then each Manager / Staff member
// with role, scope, duty profile, dates and state. "Include ended" adds expired and removed memberships (the
// history the backend keeps). Removing a member asks for a reason and a confirmation.
//
// The Remove control is SHOWN only when the backend's introspection says `staff.member.remove` is allowed
// (canRemove). That is presentation: the backend decides again on the request, and its refusal is displayed.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import { useMembers, useRevokeMembership } from '../../../../hooks/useGovernance';
import type { CommerceSession } from '../../../../api/commerce';
import { REASON_MAX_LEN, type DutyProfileOut, type MemberOut, type ShopRef } from '../../../../api/governance';
import SellerModal from '../SellerModal';
import PersonId from './PersonId';
import Refusal from './Refusal';
import { dutyProfileLabel, formatWhen, roleLabel, scopeLabel, stateLabel } from './teamText';
import RadarLoader from '../../../ui/RadarLoader';

interface MembersPanelProps {
  session: CommerceSession;
  businessId: string;
  shops: ShopRef[];
  profiles?: DutyProfileOut[];
  me: string | null;
  /** From GET /businesses/{id}/permissions/mine: `staff.member.remove` === 'allowed'. */
  canRemove: boolean;
}

const MembersPanel: React.FC<MembersPanelProps> = ({ session, businessId, shops, profiles, me, canRemove }) => {
  const { toast } = useToast();
  const [includeEnded, setIncludeEnded] = useState(false);
  const { data, isLoading, isError, error } = useMembers(session, businessId, includeEnded);
  const revoke = useRevokeMembership(session, businessId);
  const [removing, setRemoving] = useState<MemberOut | null>(null);
  const [reason, setReason] = useState('');

  const openRemove = (m: MemberOut) => {
    revoke.reset();
    setReason('');
    setRemoving(m);
  };
  const closeRemove = () => {
    if (revoke.isPending) return;
    setRemoving(null);
  };
  const confirmRemove = () => {
    if (!removing?.membership_id || revoke.isPending) return;
    revoke.mutate(
      { membershipId: removing.membership_id, reason: reason.trim() || undefined },
      {
        onSuccess: () => {
          toast.success('Removed. They are refused on their next request.');
          setRemoving(null);
        },
      },
    );
  };

  const members = data?.members ?? [];

  return (
    <section className="team__panel" aria-labelledby="team-members-h">
      <div className="team__panel-head">
        <h2 id="team-members-h">Members</h2>
        <label className="seller-toggle">
          <input
            type="checkbox"
            checked={includeEnded}
            onChange={(e) => setIncludeEnded(e.target.checked)}
            data-testid="members-include-ended"
          />
          Include ended
        </label>
      </div>

      {isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading members…</p>}
      {isError && <Refusal error={error} lead="Couldn’t load the members." />}

      {data && (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="members-table">
            <caption className="team__sr">People with a role in this business</caption>
            <thead>
              <tr>
                <th scope="col">Person</th>
                <th scope="col">Role</th>
                <th scope="col">Scope</th>
                <th scope="col">Duty profile</th>
                <th scope="col">Since</th>
                <th scope="col">Ends</th>
                <th scope="col">State</th>
                {canRemove && <th scope="col"><span className="team__sr">Actions</span></th>}
              </tr>
            </thead>
            <tbody>
              {members.map((m) => (
                <tr key={m.membership_id ?? `owner-${m.user_uuid}`} data-testid="member-row" data-role={m.role}>
                  <td><PersonId uuid={m.user_uuid} me={me} /></td>
                  <td>{roleLabel(m.role)}</td>
                  <td>{scopeLabel(m.shop_id, shops)}</td>
                  <td>{m.role === 'staff' ? dutyProfileLabel(m.duty_profile, profiles) : '—'}</td>
                  <td>{formatWhen(m.granted_at)}</td>
                  <td>{m.role === 'owner' ? '—' : m.ends_at ? formatWhen(m.ends_at) : 'No end date'}</td>
                  <td>
                    {stateLabel(m.state)}
                    {m.state === 'revoked' && (
                      <span className="team__sub">
                        {formatWhen(m.revoked_at)}{m.revocation_reason ? ` — ${m.revocation_reason}` : ''}
                      </span>
                    )}
                  </td>
                  {canRemove && (
                    <td>
                      {m.membership_id && m.state === 'active' && (
                        <button
                          type="button"
                          className="seller-btn seller-btn--danger team__btn"
                          onClick={() => openRemove(m)}
                          data-testid="member-remove"
                        >
                          Remove<span className="team__sr"> {roleLabel(m.role)} {m.user_uuid}</span>
                        </button>
                      )}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
          {members.filter((m) => m.role !== 'owner').length === 0 && (
            <p className="team__state" role="status" data-testid="members-empty">
              {includeEnded
                ? 'Nobody else has ever had a role in this business.'
                : 'Nobody else has a role in this business yet. Invite a Manager or a Staff member.'}
            </p>
          )}
        </div>
      )}

      {removing && (
        <SellerModal
          title={`Remove this ${roleLabel(removing.role)}?`}
          busy={revoke.isPending}
          onClose={closeRemove}
          footer={
            <>
              <button type="button" className="seller-btn seller-btn--ghost" disabled={revoke.isPending} onClick={closeRemove}>
                Keep
              </button>
              <button
                type="button"
                className="seller-btn seller-btn--danger"
                disabled={revoke.isPending}
                onClick={confirmRemove}
                data-testid="member-remove-confirm"
              >
                {revoke.isPending ? 'Removing…' : 'Remove'}
              </button>
            </>
          }
        >
          <div className="seller-confirm">
            <p className="seller-confirm__msg">
              <PersonId uuid={removing.user_uuid} me={me} /> will lose the {roleLabel(removing.role)} role
              ({scopeLabel(removing.shop_id, shops)}) and is refused on their next request. The record of the
              role is kept. To give this person a different role later, invite them again.
            </p>
            <div className="seller-field">
              <label htmlFor="member-remove-reason">
                Reason <span className="seller-field__hint">(optional — kept with the record)</span>
              </label>
              <textarea
                id="member-remove-reason"
                className="seller-field__textarea"
                maxLength={REASON_MAX_LEN}
                value={reason}
                disabled={revoke.isPending}
                onChange={(e) => setReason(e.target.value)}
              />
            </div>
            {revoke.isError && <Refusal error={revoke.error} lead="Not removed." />}
          </div>
        </SellerModal>
      )}
    </section>
  );
};

export default MembersPanel;
