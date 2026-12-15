// TeamNav — the staff-and-roles entries in the seller console header, drawn from the backend's
// introspection and from nothing else:
//
//   * "Manage people" — one per business GET /me/memberships lists the caller as OWNER of.
//   * "Manage staff" — one per business it lists the caller as MANAGER of and not as Owner (OD-30, decided
//     2026-12-08: a Manager manages the Staff of the shop or business its role covers). A person the backend
//     lists as neither — a Staff member, a stranger — gets no management entry.
//   * "My roles" — when the backend lists any authority in force, or an invitation is waiting for the
//     caller's answer (GET /me/invitations?state=pending), which is then counted on the link.
//
// While the answer is loading, or if it could not be had, NOTHING is shown (no entry is ever assumed).
// These links are navigation, not authorisation: each page they lead to asks the backend again, and a
// person who types the address of a page they have no authority for is shown the backend's refusal.
import React from 'react';
import { Link } from 'react-router';
import { useMyInvitations, useMyMemberships } from '../../../../hooks/useGovernance';
import type { CommerceSession } from '../../../../api/commerce';
import { TEAM_PATH, businessTeamPath } from './teamPaths';

interface TeamNavProps {
  session: CommerceSession | null;
}

const TeamNav: React.FC<TeamNavProps> = ({ session }) => {
  const memberships = useMyMemberships(session);
  const invitations = useMyInvitations(session, 'pending');

  const authorities = memberships.data?.authorities ?? [];
  const owned = authorities.filter((a) => a.role === 'owner');
  const managed = authorities.filter((a, i, all) => a.role === 'manager'
    && !owned.some((o) => o.business_id === a.business_id)
    && all.findIndex((x) => x.role === 'manager' && x.business_id === a.business_id) === i);
  const waiting = invitations.data?.invitations.filter((i) => i.state === 'pending').length ?? 0;
  const showMine = authorities.length > 0 || waiting > 0;

  if (owned.length === 0 && managed.length === 0 && !showMine) return null;

  return (
    <nav className="team-nav" aria-label="Staff and roles" data-testid="team-nav">
      {owned.map((a) => (
        <Link key={a.business_id} to={businessTeamPath(a.business_id)} className="seller-btn seller-btn--ghost"
              data-testid="team-nav-manage">
          Manage people{owned.length > 1 ? `: ${a.business_name ?? a.business_id}` : ''}
        </Link>
      ))}
      {managed.map((a) => (
        <Link key={`staff-${a.business_id}`} to={businessTeamPath(a.business_id)} className="seller-btn seller-btn--ghost"
              data-testid="team-nav-manage-staff">
          Manage staff{managed.length > 1 ? `: ${a.business_name ?? a.business_id}` : ''}
        </Link>
      ))}
      {showMine && (
        <Link to={TEAM_PATH} className="seller-btn seller-btn--ghost" data-testid="team-nav-mine">
          My roles{waiting > 0 ? ` (${waiting} invitation${waiting === 1 ? '' : 's'})` : ''}
        </Link>
      )}
    </nav>
  );
};

export default TeamNav;
