// ShopOperationsPage (/trade/sell/shops/:shopId[/:tab]) — one branch's core operations for its Owner and
// members (M9 / WP-C9): profile and settings, opening hours, catalogue, offers, stock and its ledger,
// transfers, orders.
//
// AUTHORISATION IS THE BACKEND'S. The page first asks GET /shops/{id}/permissions/mine for THIS request:
//   * refused (the uniform 404 for a person with no role in the shop, or any other refusal) → the refusal is
//     the page. Nothing else is requested and nothing of the shop is shown — whoever typed the address.
//   * answered → each tab asks for, and offers, only what that answer marks `allowed`; where it does not,
//     the tab says so and requests nothing. Nothing is read from the URL, localStorage or a displayed role.
// Showing a control is presentation only: every request is authorised again by the backend, and a refusal
// at that point is displayed in place (and makes the page ask the backend for the caller's authority again).
//
// PRIVACY: stock quantities, the ledger, supplier data and order figures are rendered here only, from the
// member routes. The customer pages use the public shapes (contract §10).
import React from 'react';
import { Link, useNavigate, useParams } from 'react-router';
import { useMyBusinessPermissions, useMyMemberships, useMyShopPermissions } from '../hooks/useGovernance';
import { useSuppliers } from '../hooks/useShopOperations';
import type { CommerceSession } from '../api/commerce';
import type { PermissionsMineOut, ShopRef } from '../api/governance';
import { OPS_PERMISSION } from '../api/shopOperations';
import TeamShell from '../components/trade/seller/team/TeamShell';
import { shopTeamPath } from '../components/trade/seller/team/teamPaths';
import { roleLabel } from '../components/trade/seller/team/teamText';
import BranchPanel from '../components/trade/seller/ops/BranchPanel';
import HoursPanel from '../components/trade/seller/ops/HoursPanel';
import CataloguePanel from '../components/trade/seller/ops/CataloguePanel';
import OffersPanel from '../components/trade/seller/ops/OffersPanel';
import InventoryPanel from '../components/trade/seller/ops/InventoryPanel';
import TransfersPanel from '../components/trade/seller/ops/TransfersPanel';
import ShopOrdersPanel from '../components/trade/seller/ops/ShopOrdersPanel';
import ShopMoneyPanel from '../components/trade/seller/finance/ShopMoneyPanel';
import { OpsRefusal, ProvisionalNotice } from '../components/trade/ops/OpsRefusal';
import { SHOP_OPS_TABS, shopBasketPath, shopOpsPath, suppliersPath, type ShopOpsTab } from '../components/trade/ops/opsPaths';
import { permits } from '../components/trade/ops/opsText';
import '../components/trade/ops/ops.css';
import RadarLoader from '../components/ui/RadarLoader';
import { shopFloorPath } from '../components/shopfloor/paths';

const TAB_LABELS: Record<ShopOpsTab, string> = {
  branch: 'Branch', hours: 'Hours', catalogue: 'Catalogue', offers: 'Offers', stock: 'Stock', transfers: 'Transfers', orders: 'Orders', money: 'Money',
};

interface TabProps {
  session: CommerceSession;
  shopId: string;
  mine: PermissionsMineOut;
  me: string | null;
}

/** The Stock tab, with the business's suppliers as an optional field of an adjustment — asked for only when
 *  the backend allows adjusting stock here, lists the caller's authority as business-wide AND allows
 *  `inventory.supplier.manage` in the business. */
const StockTab: React.FC<TabProps & { businessWide: boolean }> = ({ session, shopId, mine, me, businessWide }) => {
  // Suppliers are only an optional field of the adjustment form: nothing is asked unless that form is offered.
  const wanted = businessWide && permits(mine, OPS_PERMISSION.stockAdjust);
  const business = useMyBusinessPermissions(session, wanted ? mine.business_id : null);
  const allowed = wanted && !!business.data && permits(business.data, OPS_PERMISSION.supplierManage);
  const suppliers = useSuppliers(session, mine.business_id, false, allowed);
  return <InventoryPanel session={session} shopId={shopId} mine={mine} me={me} suppliers={suppliers.data?.suppliers} />;
};

const ShopOperations: React.FC<{ session: CommerceSession; shopId: string; tab: ShopOpsTab }> = ({ session, shopId, tab }) => {
  const navigate = useNavigate();
  const mine = useMyShopPermissions(session, shopId);
  const memberships = useMyMemberships(session);
  const permitted = mine.data;

  if (mine.isLoading) return <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Checking your role in this shop…</p>;
  if (mine.isError || !permitted) return <OpsRefusal error={mine.error} lead="This page cannot be shown." />;

  const me = memberships.data?.user_uuid ?? null;
  const here = (memberships.data?.authorities ?? []).filter((a) => a.business_id === permitted.business_id);
  const shops: ShopRef[] = [];
  for (const a of here) for (const s of a.shops) if (!shops.some((x) => x.shop_id === s.shop_id)) shops.push(s);
  const shopName = shops.find((s) => s.shop_id === shopId)?.name;
  const businessWide = here.some((a) => !a.shop_id);
  const props: TabProps = { session, shopId, mine: permitted, me };

  return (
    <>
      <p className="team__note" data-testid="shop-ops-role">
        {shopName ? <strong>{shopName}</strong> : 'This shop'}{' · '}your role: {roleLabel(permitted.role)}
      </p>
      <nav className="team-nav" aria-label="Related pages">
        <Link to={shopBasketPath(shopId)} className="seller-btn seller-btn--tertiary team__btn" data-testid="shop-ops-public">What customers see</Link>
        <Link to={shopTeamPath(shopId)} className="seller-btn seller-btn--tertiary team__btn">Permissions and approvals</Link>
        <Link to={shopFloorPath(shopId)} className="seller-btn seller-btn--tertiary team__btn" data-testid="shop-ops-floor">Shop floor</Link>
        {businessWide && <Link to={suppliersPath(permitted.business_id)} className="seller-btn seller-btn--tertiary team__btn" data-testid="shop-ops-suppliers">Suppliers</Link>}
      </nav>
      <ProvisionalNotice mine={permitted} />

      <div className="team__tabs" role="tablist" aria-label="Operations of this shop">
        {SHOP_OPS_TABS.map((t) => (
          <button key={t} type="button" role="tab" id={`ops-tab-${t}`} aria-selected={tab === t} aria-controls="ops-tabpanel"
                  className="team__tab" onClick={() => navigate(shopOpsPath(shopId, t), { replace: true })}>
            {TAB_LABELS[t]}
          </button>
        ))}
      </div>

      <div role="tabpanel" id="ops-tabpanel" aria-labelledby={`ops-tab-${tab}`} className="team">
        {tab === 'branch' && <BranchPanel {...props} />}
        {tab === 'hours' && <HoursPanel {...props} />}
        {tab === 'catalogue' && <CataloguePanel {...props} />}
        {tab === 'offers' && <OffersPanel {...props} />}
        {tab === 'stock' && <StockTab {...props} businessWide={businessWide} />}
        {tab === 'transfers' && <TransfersPanel {...props} shops={shops} />}
        {tab === 'orders' && <ShopOrdersPanel {...props} />}
        {tab === 'money' && <ShopMoneyPanel {...props} />}
      </div>
    </>
  );
};

const ShopOperationsPage: React.FC = () => {
  const { shopId = '', tab } = useParams<{ shopId: string; tab?: string }>();
  const active = (SHOP_OPS_TABS as readonly string[]).includes(tab ?? '') ? (tab as ShopOpsTab) : 'branch';
  return (
    <TeamShell title="Run the shop" eyebrow="Shop operations" backToRoles admin gateText="Sign in to run your shop.">
      {(session) => <ShopOperations session={session} shopId={shopId} tab={active} />}
    </TeamShell>
  );
};

export default ShopOperationsPage;
