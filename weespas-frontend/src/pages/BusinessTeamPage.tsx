// BusinessTeamPage (/trade/sell/team/businesses/:businessId) — the Owner's staff-and-role management for one
// business: members, invitations (invite / pending / withdraw), the activity log, the permission catalogue.
//
// AUTHORISATION IS THE BACKEND'S. The page first asks GET /businesses/{id}/permissions/mine:
//   * refused (the uniform 404 for a person with no role there, or any other refusal) → the refusal is the
//     page. No management request is made and no data is shown — whoever typed the address.
//   * answered → each section is offered only where that answer says the permission is `allowed`
//     (staff.member.read, staff.invitation.read / .create / .revoke, staff.member.remove, staff.audit.read).
//     Where it does not, the section says so and asks for nothing.
// Showing a section or a control is presentation only: every request is authorised again by the backend, and
// a refusal at that point is displayed in place.
import React, { useState } from 'react';
import { useParams } from 'react-router';
import {
  useMyBusinessPermissions,
  useMyMemberships,
  usePermissionCatalogue,
} from '../hooks/useGovernance';
import type { CommerceSession } from '../api/commerce';
import type { PermissionsMineOut } from '../api/governance';
import TeamShell from '../components/trade/seller/team/TeamShell';
import MembersPanel from '../components/trade/seller/team/MembersPanel';
import InviteForm from '../components/trade/seller/team/InviteForm';
import InvitationsPanel from '../components/trade/seller/team/InvitationsPanel';
import DecisionLog from '../components/trade/seller/team/DecisionLog';
import PermissionCatalogue from '../components/trade/seller/team/PermissionCatalogue';
import Refusal from '../components/trade/seller/team/Refusal';
import { isSafeMinimum, roleLabel } from '../components/trade/seller/team/teamText';
import RadarLoader from '../components/ui/RadarLoader';

type Tab = 'members' | 'invitations' | 'log' | 'permissions';
const TABS: { id: Tab; label: string }[] = [
  { id: 'members', label: 'Members' },
  { id: 'invitations', label: 'Invitations' },
  { id: 'log', label: 'Activity log' },
  { id: 'permissions', label: 'Permissions' },
];

const allowed = (mine: PermissionsMineOut, permission: string) => mine.permissions[permission] === 'allowed';

/** A section the backend's introspection does not allow for the caller: said plainly, nothing requested. */
const NotAllowed: React.FC<{ mine: PermissionsMineOut; what: string; permission: string }> = ({ mine, what, permission }) => (
  <p className="team__refusal" role="alert" data-testid="team-not-allowed" data-permission={permission}>
    The service reports that your role here ({roleLabel(mine.role)}) does not include {what}. Nothing was requested.
  </p>
);

const BusinessTeam: React.FC<{ session: CommerceSession; businessId: string }> = ({ session, businessId }) => {
  const mine = useMyBusinessPermissions(session, businessId);
  const memberships = useMyMemberships(session);
  const [tab, setTab] = useState<Tab>('members');
  const permitted = mine.data;
  // The catalogue is asked for only once the backend has confirmed a role here (duty-profile titles, the
  // invite form's choices, the Permissions tab).
  const catalogue = usePermissionCatalogue(session, !!permitted);

  if (mine.isLoading) return <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Checking your role in this business…</p>;
  if (mine.isError || !permitted) {
    return <Refusal error={mine.error} lead="This page cannot be shown." />;
  }

  const me = memberships.data?.user_uuid ?? null;
  // Names and shops of the business as GET /me/memberships lists them for the caller's authority in it.
  const authority = memberships.data?.authorities.find((a) => a.business_id === businessId && !a.shop_id)
    ?? memberships.data?.authorities.find((a) => a.business_id === businessId);
  const shops = authority?.shops ?? [];
  const profiles = catalogue.data?.duty_profiles;

  return (
    <>
      <p className="team__note" data-testid="business-team-role">
        {authority?.business_name ? <strong>{authority.business_name}</strong> : 'This business'}
        {' · '}your role: {roleLabel(permitted.role)}
      </p>

      <div className="team__tabs" role="tablist" aria-label="Staff and roles of this business">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            id={`team-tab-${t.id}`}
            aria-selected={tab === t.id}
            aria-controls={`team-tabpanel-${t.id}`}
            className="team__tab"
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>

      <div role="tabpanel" id={`team-tabpanel-${tab}`} aria-labelledby={`team-tab-${tab}`} className="team">
        {tab === 'members' && (
          allowed(permitted, 'staff.member.read')
            ? <MembersPanel session={session} businessId={businessId} shops={shops} profiles={profiles} me={me}
                            canRemove={allowed(permitted, 'staff.member.remove')} />
            : <NotAllowed mine={permitted} what="seeing the members" permission="staff.member.read" />
        )}

        {tab === 'invitations' && (
          <>
            {allowed(permitted, 'staff.invitation.create')
              ? <InviteForm session={session} businessId={businessId} shops={shops} profiles={profiles}
                            provisional={isSafeMinimum(permitted.policy)} />
              : <NotAllowed mine={permitted} what="inviting people" permission="staff.invitation.create" />}
            {allowed(permitted, 'staff.invitation.read')
              ? <InvitationsPanel session={session} businessId={businessId} shops={shops} profiles={profiles}
                                  canRevoke={allowed(permitted, 'staff.invitation.revoke')} />
              : <NotAllowed mine={permitted} what="seeing the invitations" permission="staff.invitation.read" />}
          </>
        )}

        {tab === 'log' && (
          allowed(permitted, 'staff.audit.read')
            ? <DecisionLog session={session} businessId={businessId} shops={shops} me={me} />
            : <NotAllowed mine={permitted} what="reading the activity log" permission="staff.audit.read" />
        )}

        {tab === 'permissions' && <PermissionCatalogue session={session} />}
      </div>
    </>
  );
};

const BusinessTeamPage: React.FC = () => {
  const { businessId = '' } = useParams<{ businessId: string }>();
  return (
    <TeamShell title="Manage people" backToRoles admin>
      {(session) => <BusinessTeam session={session} businessId={businessId} />}
    </TeamShell>
  );
};

export default BusinessTeamPage;
