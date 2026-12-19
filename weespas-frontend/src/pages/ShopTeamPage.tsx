// ShopTeamPage (/trade/sell/team/shops/:shopId) — for the Owner or a member of one shop: their effective
// permissions there, and the shop's approval requests.
//
// AUTHORISATION IS THE BACKEND'S. The page first asks GET /shops/{id}/permissions/mine. A refusal — the
// uniform 404 for a person with no role in the shop — is the page: nothing else is requested or shown.
// Otherwise the answer is displayed as returned and decides which approval controls are offered; every
// action is authorised again by the backend.
import React from 'react';
import { useParams } from 'react-router';
import { useMyMemberships, useMyShopPermissions, usePermissionCatalogue } from '../hooks/useGovernance';
import type { CommerceSession } from '../api/commerce';
import WorkspaceShell from '../components/trade/workspace/WorkspaceShell';
import MyPermissions from '../components/trade/seller/team/MyPermissions';
import ApprovalsPanel from '../components/trade/seller/team/ApprovalsPanel';
import Refusal from '../components/trade/seller/team/Refusal';
import RadarLoader from '../components/ui/RadarLoader';

const ShopTeam: React.FC<{ session: CommerceSession; shopId: string }> = ({ session, shopId }) => {
  const mine = useMyShopPermissions(session, shopId);
  const memberships = useMyMemberships(session);
  const permitted = mine.data;
  const catalogue = usePermissionCatalogue(session, !!permitted); // titles only

  if (mine.isLoading) return <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Checking your role in this shop…</p>;
  if (mine.isError || !permitted) {
    return <Refusal error={mine.error} lead="This page cannot be shown." />;
  }

  const me = memberships.data?.user_uuid ?? null;
  const shopName = memberships.data?.authorities
    .flatMap((a) => a.shops)
    .find((s) => s.shop_id === shopId)?.name;

  return (
    <>
      {shopName && <p className="team__note" data-testid="shop-team-name"><strong>{shopName}</strong></p>}
      <ApprovalsPanel
        session={session}
        shopId={shopId}
        me={me}
        canDecide={permitted.permissions['staff.approval.decide'] === 'allowed'}
      />
      <MyPermissions mine={permitted} catalogue={catalogue.data} />
    </>
  );
};

const ShopTeamPage: React.FC = () => {
  const { shopId = '' } = useParams<{ shopId: string }>();
  return (
    <WorkspaceShell shopId={shopId} section="team" title="Permissions and approvals" subtitle="Your effective permissions here, and the shop’s approval requests." gateText="Sign in to see your roles and invitations.">
      {({ session }) => <ShopTeam session={session} shopId={shopId} />}
    </WorkspaceShell>
  );
};

export default ShopTeamPage;
