// TeamPage (/trade/sell/team) — the member side of staff and roles: the signed-in person's own roles in
// force (GET /me/memberships) and the invitations addressed to them (GET /me/invitations). Everything here
// is the caller's own record; the page needs no authority and shows none it was not given.
import React from 'react';
import { useMyMemberships, usePermissionCatalogue } from '../hooks/useGovernance';
import type { CommerceSession } from '../api/commerce';
import TeamShell from '../components/trade/seller/team/TeamShell';
import MyRoles from '../components/trade/seller/team/MyRoles';
import MyInvitations from '../components/trade/seller/team/MyInvitations';
import Refusal from '../components/trade/seller/team/Refusal';
import RadarLoader from '../components/ui/RadarLoader';

const TeamContent: React.FC<{ session: CommerceSession }> = ({ session }) => {
  const memberships = useMyMemberships(session);
  // Only for duty-profile titles; the page works without it (the key is shown instead).
  const catalogue = usePermissionCatalogue(session);
  const profiles = catalogue.data?.duty_profiles;

  return (
    <>
      <MyInvitations session={session} profiles={profiles} />
      {memberships.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading your roles…</p>}
      {memberships.isError && <Refusal error={memberships.error} lead="Couldn’t load your roles." />}
      {memberships.data && <MyRoles data={memberships.data} profiles={profiles} />}
    </>
  );
};

const TeamPage: React.FC = () => (
  <TeamShell title="My roles and invitations">
    {(session) => <TeamContent session={session} />}
  </TeamShell>
);

export default TeamPage;
