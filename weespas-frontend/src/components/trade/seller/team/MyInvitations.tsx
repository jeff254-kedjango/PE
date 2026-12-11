// MyInvitations — invitations that name the signed-in person (GET /me/invitations): accept or decline a
// pending one. There is no invitation link: this list IS how an invited person finds an invitation.
//
// Accept / Decline are shown for an invitation the backend reports as `pending`. The answer can still be
// refused (it expired a moment ago, the Owner withdrew it, a Manager was appointed meanwhile): the refusal
// is shown and the list is re-read, so it then shows the state the server holds.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import { useAnswerInvitation, useMyInvitations } from '../../../../hooks/useGovernance';
import type { CommerceSession } from '../../../../api/commerce';
import type { DutyProfileOut, InvitationOut } from '../../../../api/governance';
import Refusal from './Refusal';
import { dutyProfileLabel, formatWhen, roleLabel, stateLabel } from './teamText';
import RadarLoader from '../../../ui/RadarLoader';

interface MyInvitationsProps {
  session: CommerceSession;
  profiles?: DutyProfileOut[];
}

const MyInvitations: React.FC<MyInvitationsProps> = ({ session, profiles }) => {
  const { toast } = useToast();
  const [showAll, setShowAll] = useState(false);
  const { data, isLoading, isError, error } = useMyInvitations(session, showAll ? undefined : 'pending');
  const answer = useAnswerInvitation(session);
  // The invitation the last refused answer was about — the refusal is shown on its row.
  const [refusedId, setRefusedId] = useState<string | null>(null);

  const respond = (inv: InvitationOut, what: 'accept' | 'decline') => {
    if (answer.isPending) return;
    setRefusedId(null);
    answer.mutate(
      { invitationId: inv.invitation_id, answer: what },
      {
        onSuccess: () => toast.success(what === 'accept'
          ? `You are now ${roleLabel(inv.role)} at ${inv.business_name}.`
          : 'Invitation declined.'),
        onError: () => setRefusedId(inv.invitation_id),
      },
    );
  };

  const invitations = data?.invitations ?? [];

  return (
    <section className="team__panel" aria-labelledby="team-my-invitations-h">
      <div className="team__panel-head">
        <h2 id="team-my-invitations-h">My invitations</h2>
        <label className="seller-toggle">
          <input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)}
                 data-testid="my-invitations-all" />
          Include answered and expired
        </label>
      </div>

      {isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading your invitations…</p>}
      {isError && <Refusal error={error} lead="Couldn’t load your invitations." />}
      {data && invitations.length === 0 && (
        <p className="team__state" role="status" data-testid="my-invitations-empty">
          {showAll ? 'You have no invitations.' : 'No invitation is waiting for your answer.'}
        </p>
      )}
      {/* A refusal for an invitation the re-read list no longer shows (e.g. filtered out once expired). */}
      {answer.isError && refusedId && !invitations.some((i) => i.invitation_id === refusedId) && (
        <Refusal error={answer.error} lead="Your answer was not recorded." />
      )}

      {invitations.length > 0 && (
        <ul className="team__cards" data-testid="my-invitations-list">
          {invitations.map((inv) => (
            <li key={inv.invitation_id} className="team__card" data-testid="my-invitation" data-state={inv.state}>
              <div className="team__card-main">
                <strong>{inv.business_name}</strong>
                <span>
                  {roleLabel(inv.role)}
                  {inv.role === 'staff' ? ` — ${dutyProfileLabel(inv.duty_profile, profiles)}` : ''}
                  {' · '}{inv.shop_id ? 'one shop of the business' : 'the whole business'}
                </span>
                <span className="team__sub">
                  {inv.state === 'pending'
                    ? `Answer by ${formatWhen(inv.expires_at)}`
                    : stateLabel(inv.state, 'Withdrawn by the business')}
                  {inv.membership_ends_at ? ` · the role would end ${formatWhen(inv.membership_ends_at)}` : ''}
                </span>
              </div>
              {inv.state === 'pending' && (
                <div className="team__card-actions">
                  <button type="button" className="seller-btn seller-btn--primary team__btn" disabled={answer.isPending}
                          onClick={() => respond(inv, 'accept')} data-testid="my-invitation-accept">
                    Accept<span className="team__sr"> the {roleLabel(inv.role)} role at {inv.business_name}</span>
                  </button>
                  <button type="button" className="seller-btn seller-btn--ghost team__btn" disabled={answer.isPending}
                          onClick={() => respond(inv, 'decline')} data-testid="my-invitation-decline">
                    Decline<span className="team__sr"> the {roleLabel(inv.role)} role at {inv.business_name}</span>
                  </button>
                </div>
              )}
              {answer.isError && refusedId === inv.invitation_id && (
                <Refusal error={answer.error} lead="Your answer was not recorded." context={{ scope: inv.shop_id ? 'shop' : 'business' }} />
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
};

export default MyInvitations;
