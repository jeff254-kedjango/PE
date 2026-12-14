// SuppliersPage (/trade/sell/businesses/:businessId/suppliers) — the suppliers of one business (M9 / WP-C9,
// shop-operations.md §7.6).
//
// AUTHORISATION IS THE BACKEND'S. The page asks GET /businesses/{id}/permissions/mine first: a refusal (the
// uniform 404 for a person with no role there) is the page; an answer that does not allow
// `inventory.supplier.manage` is said so and nothing is requested. Supplier data is private to the business
// and is rendered only here, from the member route — and that route can still refuse (a membership limited
// to one shop is answered 403), which is then what the page shows.
import React from 'react';
import { useParams } from 'react-router';
import { useMyBusinessPermissions, useMyMemberships } from '../hooks/useGovernance';
import type { CommerceSession } from '../api/commerce';
import type { ShopRef } from '../api/governance';
import { OPS_PERMISSION } from '../api/shopOperations';
import TeamShell from '../components/trade/seller/team/TeamShell';
import { roleLabel } from '../components/trade/seller/team/teamText';
import SuppliersPanel from '../components/trade/seller/ops/SuppliersPanel';
import { NotAllowed, OpsRefusal, ProvisionalNotice } from '../components/trade/ops/OpsRefusal';
import { permits } from '../components/trade/ops/opsText';
import '../components/trade/ops/ops.css';
import RadarLoader from '../components/ui/RadarLoader';

const Suppliers: React.FC<{ session: CommerceSession; businessId: string }> = ({ session, businessId }) => {
  const mine = useMyBusinessPermissions(session, businessId);
  const memberships = useMyMemberships(session);
  const permitted = mine.data;

  if (mine.isLoading) return <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Checking your role in this business…</p>;
  if (mine.isError || !permitted) return <OpsRefusal error={mine.error} lead="This page cannot be shown." />;

  const here = (memberships.data?.authorities ?? []).filter((a) => a.business_id === businessId);
  const shops: ShopRef[] = [];
  for (const a of here) for (const s of a.shops) if (!shops.some((x) => x.shop_id === s.shop_id)) shops.push(s);
  const name = here.find((a) => a.business_name)?.business_name;

  return (
    <>
      <p className="team__note" data-testid="suppliers-role">
        {name ? <strong>{name}</strong> : 'This business'}{' · '}your role: {roleLabel(permitted.role)}
      </p>
      <ProvisionalNotice mine={permitted} />
      {permits(permitted, OPS_PERMISSION.supplierManage)
        ? <SuppliersPanel session={session} businessId={businessId} shops={shops} />
        : <NotAllowed mine={permitted} what="seeing or managing suppliers" permission={OPS_PERMISSION.supplierManage} />}
    </>
  );
};

const SuppliersPage: React.FC = () => {
  const { businessId = '' } = useParams<{ businessId: string }>();
  return (
    <TeamShell title="Suppliers" eyebrow="Shop operations" backToRoles admin gateText="Sign in to see your business’s suppliers.">
      {(session) => <Suppliers session={session} businessId={businessId} />}
    </TeamShell>
  );
};

export default SuppliersPage;
