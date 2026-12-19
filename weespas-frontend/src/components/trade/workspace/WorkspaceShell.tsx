// WorkspaceShell — the frame of ONE shop's business workspace (the staff "POS" side): a section rail on the left,
// Weespas memos pinned to the workspace on top, then the section itself.
//
//   rail     the shop (logo initial, name, the caller's role AS THE BACKEND RETURNED IT) and every section of
//            running it — orders first. A section that is a page of its own (shop floor, team, suppliers) is a
//            link to that page; the storefront link opens what customers see.
//   memos    MemoBar placement "workspace": open items from Weespas until the reader closes them.
//
// AUTHORISATION IS THE BACKEND'S (unchanged from the tabs this replaces): the shell first asks
// GET /shops/{id}/permissions/mine. Refused → the refusal is the page and nothing else is requested. The rail
// shows navigation only; every section asks for and offers only what that answer allows.
import React from 'react';
import { Link } from 'react-router';
import { useAuth } from '../../../context/AuthContext';
import { useCommerceSession } from '../../../hooks/useCommerceSession';
import { useMyMemberships, useMyShopPermissions } from '../../../hooks/useGovernance';
import type { CommerceSession } from '../../../api/commerce';
import type { PermissionsMineOut, ShopRef } from '../../../api/governance';
import PageMeta from '../../ui/PageMeta';
import Icon from '../../ui/Icon';
import RadarLoader from '../../ui/RadarLoader';
import MemoBar from '../../memos/MemoBar';
import { OpsRefusal, ProvisionalNotice } from '../ops/OpsRefusal';
import { shopBasketPath, shopOpsPath, suppliersPath, type ShopOpsTab } from '../ops/opsPaths';
import { shopTeamPath } from '../seller/team/teamPaths';
import { roleLabel } from '../seller/team/teamText';
import { shopFloorPath } from '../../shopfloor/paths';
import '../seller/sellerForm.css';
import '../../../pages/SellerConsolePage.css';
import '../seller/team/team.css';
import '../ops/ops.css';
import './workspace.css';

export type WorkspaceSection = ShopOpsTab | 'floor' | 'team';

export interface WorkspaceContext {
  session: CommerceSession;
  shopId: string;
  mine: PermissionsMineOut;
  me: string | null;
  /** The shops of this business the caller has a role in (for transfers). */
  shops: ShopRef[];
  shopName: string | undefined;
  /** The caller's authority covers the whole business (not one shop only). */
  businessWide: boolean;
}

type IconName = React.ComponentProps<typeof Icon>['name'];
interface RailItem { id: WorkspaceSection | 'suppliers' | 'storefront'; label: string; icon: IconName; to: string }

function railGroups(shopId: string, businessId: string, businessWide: boolean): { title: string; items: RailItem[] }[] {
  const tab = (id: ShopOpsTab, label: string, icon: IconName): RailItem => ({ id, label, icon, to: shopOpsPath(shopId, id) });
  return [
    { title: 'Sell', items: [tab('orders', 'Orders', 'cart'), tab('catalogue', 'Catalogue', 'grid'), tab('offers', 'Offers', 'poll'), tab('stock', 'Stock', 'sliders'), tab('transfers', 'Transfers', 'share')] },
    { title: 'Customers', items: [{ id: 'floor', label: 'Shop floor', icon: 'chat', to: shopFloorPath(shopId) }] },
    { title: 'Money', items: [tab('money', 'Money', 'money')] },
    {
      title: 'Shop',
      items: [
        tab('branch', 'Branch & storefront', 'store'),
        tab('hours', 'Hours', 'calendar'),
        { id: 'team', label: 'Team & approvals', icon: 'user', to: shopTeamPath(shopId) },
        ...(businessWide ? [{ id: 'suppliers' as const, label: 'Suppliers', icon: 'trade' as IconName, to: suppliersPath(businessId) }] : []),
      ],
    },
  ];
}

const Rail: React.FC<{ ctx: WorkspaceContext; active: WorkspaceSection }> = ({ ctx, active }) => {
  const groups = railGroups(ctx.shopId, ctx.mine.business_id, ctx.businessWide);
  const name = ctx.shopName ?? 'This shop';
  return (
    <aside className="ws-rail" aria-label="Shop workspace">
      <div className="ws-rail__shop" data-testid="shop-ops-role">
        <span className="ws-rail__logo" aria-hidden="true">{name.slice(0, 1).toUpperCase()}</span>
        <div className="ws-rail__shop-text">
          <strong>{name}</strong><span className="team__sr"> · </span>
          <span>your role: {roleLabel(ctx.mine.role)}</span>
        </div>
      </div>
      <nav className="ws-rail__nav" aria-label="Sections of this shop">
        {groups.map((g) => (
          <div key={g.title} className="ws-rail__group">
            <p className="ws-rail__group-title">{g.title}</p>
            {g.items.map((item) => (
              // A plain Link: the active section is the shell's own `section` (the default section of the bare
              // workspace address included), so `aria-current` is set here rather than by route matching.
              <Link
                key={item.id}
                to={item.to}
                replace={item.to.startsWith(shopOpsPath(ctx.shopId))}
                className={`ws-rail__item${item.id === active ? ' ws-rail__item--active' : ''}`}
                aria-current={item.id === active ? 'page' : undefined}
                data-testid={`ws-nav-${item.id}`}
              >
                <Icon name={item.icon} size={18} />
                <span>{item.label}</span>
              </Link>
            ))}
          </div>
        ))}
      </nav>
      <Link to={shopBasketPath(ctx.shopId)} className="ws-rail__storefront" data-testid="shop-ops-public">
        <Icon name="eye" size={18} />
        <span>What customers see</span>
      </Link>
    </aside>
  );
};

const WorkspaceBody: React.FC<{
  session: CommerceSession; shopId: string; section: WorkspaceSection; title: string; subtitle?: string;
  children: (ctx: WorkspaceContext) => React.ReactNode;
}> = ({ session, shopId, section, title, subtitle, children }) => {
  const mine = useMyShopPermissions(session, shopId);
  const memberships = useMyMemberships(session);
  const permitted = mine.data;

  if (mine.isLoading) return <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Checking your role in this shop…</p>;
  if (mine.isError || !permitted) return <div className="ws-refusal"><OpsRefusal error={mine.error} lead="This page cannot be shown." /></div>;

  const here = (memberships.data?.authorities ?? []).filter((a) => a.business_id === permitted.business_id);
  const shops: ShopRef[] = [];
  for (const a of here) for (const s of a.shops) if (!shops.some((x) => x.shop_id === s.shop_id)) shops.push(s);
  const ctx: WorkspaceContext = {
    session, shopId, mine: permitted, me: memberships.data?.user_uuid ?? null, shops,
    shopName: shops.find((s) => s.shop_id === shopId)?.name, businessWide: here.some((a) => !a.shop_id),
  };

  return (
    <div className="ws">
      <Rail ctx={ctx} active={section} />
      <main className="ws-main">
        <MemoBar placement="workspace" className="ws-memos" />
        <header className="ws-head">
          <div>
            <p className="ws-head__eyebrow">{ctx.shopName ?? 'Shop'} · workspace</p>
            <h1 className="ws-head__title">{title}</h1>
            {subtitle && <p className="ws-head__sub">{subtitle}</p>}
          </div>
        </header>
        <ProvisionalNotice mine={permitted} />
        <div className="ws-content team">{children(ctx)}</div>
      </main>
    </div>
  );
};

interface WorkspaceShellProps {
  shopId: string;
  section: WorkspaceSection;
  title: string;
  subtitle?: string;
  gateText?: string;
  children: (ctx: WorkspaceContext) => React.ReactNode;
}

const WorkspaceShell: React.FC<WorkspaceShellProps> = ({ shopId, section, title, subtitle, gateText = 'Sign in to run your shop.', children }) => {
  const { isAuthenticated } = useAuth();
  const { session, isLoading, error } = useCommerceSession();

  if (!isAuthenticated) {
    return (
      <div className="seller-console seller-console--gate">
        <PageMeta title={title} description="Run your shop on Weespas." />
        <h1>{title}</h1>
        <p>{gateText}</p>
        <Link to="/login?next=trade/sell" className="seller-btn seller-btn--primary">Sign in</Link>
      </div>
    );
  }
  return (
    <div className="seller-console seller-console--admin ws-root">
      <PageMeta title={title} description="Run your shop on Weespas." />
      {isLoading && <p className="seller-console__state" role="status"><RadarLoader size="sm" decorative inline />Connecting…</p>}
      {error && <p className="seller-console__state seller-console__state--error" role="alert">Couldn’t start a seller session. {error.message}</p>}
      {session && <WorkspaceBody session={session} shopId={shopId} section={section} title={title} subtitle={subtitle}>{children}</WorkspaceBody>}
    </div>
  );
};

export default WorkspaceShell;
