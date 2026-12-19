// ShopOperationsPage (/trade/sell/shops/:shopId[/:section]) — one branch's business workspace for its Owner and
// members (M9 / WP-C9): orders (the default section), catalogue, offers, stock and its ledger, transfers, money,
// branch profile and storefront showcase, opening hours — in the WorkspaceShell (section rail + Weespas memos).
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
import { useParams } from 'react-router';
import { useMyBusinessPermissions } from '../hooks/useGovernance';
import { useSuppliers } from '../hooks/useShopOperations';
import type { CommerceSession } from '../api/commerce';
import type { PermissionsMineOut } from '../api/governance';
import { OPS_PERMISSION } from '../api/shopOperations';
import WorkspaceShell from '../components/trade/workspace/WorkspaceShell';
import BranchPanel from '../components/trade/seller/ops/BranchPanel';
import HoursPanel from '../components/trade/seller/ops/HoursPanel';
import CataloguePanel from '../components/trade/seller/ops/CataloguePanel';
import OffersPanel from '../components/trade/seller/ops/OffersPanel';
import InventoryPanel from '../components/trade/seller/ops/InventoryPanel';
import TransfersPanel from '../components/trade/seller/ops/TransfersPanel';
import ShopOrdersPanel from '../components/trade/seller/ops/ShopOrdersPanel';
import ShopMoneyPanel from '../components/trade/seller/finance/ShopMoneyPanel';
import { SHOP_OPS_TABS, type ShopOpsTab } from '../components/trade/ops/opsPaths';
import { permits } from '../components/trade/ops/opsText';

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

/** What each section is called, and the line under its title. */
const SECTION_HEAD: Record<ShopOpsTab, [string, string]> = {
  orders: ['Orders', 'What customers ordered from this shop, and the moves the service allows next.'],
  catalogue: ['Catalogue', 'Items, variants and their publication — what the storefront shows.'],
  offers: ['Offers', 'Reductions the shop runs; prices are always calculated by the service.'],
  stock: ['Stock', 'Quantities and the append-only ledger of every movement.'],
  transfers: ['Transfers', 'Stock moved between the shops of this business.'],
  money: ['Money', 'Payments, refunds and receipts recorded against orders.'],
  branch: ['Branch & storefront', 'The shop’s profile, location details, ordering settings and storefront showcase.'],
  hours: ['Opening hours', 'The week, exceptions and what “open now” means for customers.'],
};

const ShopOperationsPage: React.FC = () => {
  const { shopId = '', tab } = useParams<{ shopId: string; tab?: string }>();
  const active = (SHOP_OPS_TABS as readonly string[]).includes(tab ?? '') ? (tab as ShopOpsTab) : 'orders';
  const [title, subtitle] = SECTION_HEAD[active];
  return (
    <WorkspaceShell shopId={shopId} section={active} title={title} subtitle={subtitle}>
      {({ session, mine, me, shops, businessWide }) => {
        const props: TabProps = { session, shopId, mine, me };
        return (
          <div role="region" aria-label={title} id="ops-tabpanel" data-testid={`ops-section-${active}`}>
            {active === 'branch' && <BranchPanel {...props} />}
            {active === 'hours' && <HoursPanel {...props} />}
            {active === 'catalogue' && <CataloguePanel {...props} />}
            {active === 'offers' && <OffersPanel {...props} />}
            {active === 'stock' && <StockTab {...props} businessWide={businessWide} />}
            {active === 'transfers' && <TransfersPanel {...props} shops={shops} />}
            {active === 'orders' && <ShopOrdersPanel {...props} />}
            {active === 'money' && <ShopMoneyPanel {...props} />}
          </div>
        );
      }}
    </WorkspaceShell>
  );
};

export default ShopOperationsPage;
