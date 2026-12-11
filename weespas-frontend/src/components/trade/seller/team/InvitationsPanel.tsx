// InvitationsPanel — the business's invitations, for its Owner: pending by default (any state on request),
// each with what was offered and until when; a pending one can be withdrawn after a confirmation.
//
// The Withdraw control is SHOWN only when the backend's introspection says `staff.invitation.revoke` is
// allowed (canRevoke); the backend decides again on the request and its refusal is displayed.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import { useBusinessInvitations, useRevokeInvitation } from '../../../../hooks/useGovernance';
import type { CommerceSession } from '../../../../api/commerce';
import {
  REASON_MAX_LEN,
  type DutyProfileOut,
  type InvitationOut,
  type InvitationState,
  type ShopRef,
} from '../../../../api/governance';
import SellerModal from '../SellerModal';
import PersonId from './PersonId';
import Refusal from './Refusal';
import { dutyProfileLabel, formatWhen, roleLabel, scopeLabel, stateLabel } from './teamText';
import RadarLoader from '../../../ui/RadarLoader';

const STATES: InvitationState[] = ['pending', 'accepted', 'declined', 'revoked', 'expired'];

interface InvitationsPanelProps {
  session: CommerceSession;
  businessId: string;
  shops: ShopRef[];
  profiles?: DutyProfileOut[];
  /** From GET /businesses/{id}/permissions/mine: `staff.invitation.revoke` === 'allowed'. */
  canRevoke: boolean;
}

const InvitationsPanel: React.FC<InvitationsPanelProps> = ({ session, businessId, shops, profiles, canRevoke }) => {
  const { toast } = useToast();
  const [state, setState] = useState<InvitationState | ''>('pending');
  const { data, isLoading, isError, error } = useBusinessInvitations(session, businessId, state || undefined);
  const revoke = useRevokeInvitation(session, businessId);
  const [withdrawing, setWithdrawing] = useState<InvitationOut | null>(null);
  const [reason, setReason] = useState('');

  const open = (inv: InvitationOut) => {
    revoke.reset();
    setReason('');
    setWithdrawing(inv);
  };
  const close = () => {
    if (revoke.isPending) return;
    setWithdrawing(null);
  };
  const confirm = () => {
    if (!withdrawing || revoke.isPending) return;
    revoke.mutate(
      { invitationId: withdrawing.invitation_id, reason: reason.trim() || undefined },
      {
        onSuccess: () => {
          toast.success('Invitation withdrawn.');
          setWithdrawing(null);
        },
      },
    );
  };

  const invitations = data?.invitations ?? [];

  return (
    <section className="team__panel" aria-labelledby="team-invitations-h">
      <div className="team__panel-head">
        <h3 id="team-invitations-h">Invitations</h3>
        <label className="team__filter">
          Show
          <select value={state} onChange={(e) => setState(e.target.value as InvitationState | '')} data-testid="invitations-state">
            <option value="">All</option>
            {STATES.map((s) => <option key={s} value={s}>{stateLabel(s, 'Withdrawn')}</option>)}
          </select>
        </label>
      </div>

      {isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading invitations…</p>}
      {isError && <Refusal error={error} lead="Couldn’t load the invitations." />}
      {data && invitations.length === 0 && (
        <p className="team__state" role="status" data-testid="invitations-empty">
          {state === 'pending' ? 'No invitation is waiting for an answer.' : 'No invitations to show.'}
        </p>
      )}

      {invitations.length > 0 && (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="invitations-table">
            <caption className="team__sr">Invitations of this business</caption>
            <thead>
              <tr>
                <th scope="col">Invited person</th>
                <th scope="col">Role</th>
                <th scope="col">Scope</th>
                <th scope="col">Duty profile</th>
                <th scope="col">Sent</th>
                <th scope="col">Can be accepted until</th>
                <th scope="col">Role would end</th>
                <th scope="col">State</th>
                {canRevoke && <th scope="col"><span className="team__sr">Actions</span></th>}
              </tr>
            </thead>
            <tbody>
              {invitations.map((inv) => (
                <tr key={inv.invitation_id} data-testid="invitation-row">
                  <td><PersonId uuid={inv.invitee_user_uuid} /></td>
                  <td>{roleLabel(inv.role)}</td>
                  <td>{scopeLabel(inv.shop_id, shops)}</td>
                  <td>{inv.role === 'staff' ? dutyProfileLabel(inv.duty_profile, profiles) : '—'}</td>
                  <td>{formatWhen(inv.created_at)}</td>
                  <td>{formatWhen(inv.expires_at)}</td>
                  <td>{inv.membership_ends_at ? formatWhen(inv.membership_ends_at) : 'No end date'}</td>
                  <td>
                    {stateLabel(inv.state, 'Withdrawn')}
                    {inv.state === 'revoked' && inv.revocation_reason && (
                      <span className="team__sub">{inv.revocation_reason}</span>
                    )}
                  </td>
                  {canRevoke && (
                    <td>
                      {inv.state === 'pending' && (
                        <button
                          type="button"
                          className="seller-btn seller-btn--danger team__btn"
                          onClick={() => open(inv)}
                          data-testid="invitation-withdraw"
                        >
                          Withdraw<span className="team__sr"> invitation to {inv.invitee_user_uuid}</span>
                        </button>
                      )}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {withdrawing && (
        <SellerModal
          title="Withdraw this invitation?"
          busy={revoke.isPending}
          onClose={close}
          footer={
            <>
              <button type="button" className="seller-btn seller-btn--ghost" disabled={revoke.isPending} onClick={close}>
                Keep
              </button>
              <button
                type="button"
                className="seller-btn seller-btn--danger"
                disabled={revoke.isPending}
                onClick={confirm}
                data-testid="invitation-withdraw-confirm"
              >
                {revoke.isPending ? 'Withdrawing…' : 'Withdraw'}
              </button>
            </>
          }
        >
          <div className="seller-confirm">
            <p className="seller-confirm__msg">
              <PersonId uuid={withdrawing.invitee_user_uuid} /> will no longer be able to accept the{' '}
              {roleLabel(withdrawing.role)} role ({scopeLabel(withdrawing.shop_id, shops)}).
            </p>
            <div className="seller-field">
              <label htmlFor="invitation-withdraw-reason">
                Reason <span className="seller-field__hint">(optional — kept with the record)</span>
              </label>
              <textarea
                id="invitation-withdraw-reason"
                className="seller-field__textarea"
                maxLength={REASON_MAX_LEN}
                value={reason}
                disabled={revoke.isPending}
                onChange={(e) => setReason(e.target.value)}
              />
            </div>
            {revoke.isError && <Refusal error={revoke.error} lead="Not withdrawn." />}
          </div>
        </SellerModal>
      )}
    </section>
  );
};

export default InvitationsPanel;
