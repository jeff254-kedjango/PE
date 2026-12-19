// ShopPage — /shop/:key, THE storefront of a shop (§8). One route, one component, one page on which a
// customer browses, fills a basket and places the order (components/trade/Storefront.tsx).
//
// The `:key` param carries either:
//   * a handle prefixed with "@"  (canonical shareable URL, e.g. /shop/@mama-mboga)
//   * a bare sellerId              (legacy fallback for shops without a handle)
// When arrived via sellerId AND the resolved storefront has a handle, we Navigate replace to /shop/@<handle>.
// `?branch=<shop id>` selects one shop of a business with several; the branch chips keep it in the URL.
//
// The old per-shop basket address /trade/shops/:shopId is no longer a page of its own: ShopByIdRedirect
// (mounted on that route) asks the shop's public profile who sells there and replaces the URL with this page,
// that shop selected — so every link, notification and bookmark to the old page still lands in the shop.
import React from 'react';
import { Link, Navigate, useParams, useSearchParams } from 'react-router';
import { useAuth } from '../context/AuthContext';
import { useCommerceSession } from '../hooks/useCommerceSession';
import { useStorefront, useStorefrontByHandle } from '../hooks/useStorefront';
import { useShopProfile } from '../hooks/useShopProfile';
import { storefrontPath } from '../components/trade/ops/opsPaths';
import Storefront from '../components/trade/Storefront';
import RadarLoader from '../components/ui/RadarLoader';
import './ShopPage.css';

const ShopPageShell: React.FC<{ children: React.ReactNode; name?: string }> = ({ children, name }) => (
  <div className="shop-page" data-testid="shop-page">
    <nav className="shop-page__crumbs" aria-label="Breadcrumb">
      <Link to="/trade" className="shop-page__back" data-testid="shop-page-back">Trade</Link>
      <span aria-hidden="true">/</span>
      <span aria-current="page">{name ?? 'Shop'}</span>
    </nav>
    {children}
  </div>
);

const ShopPage: React.FC = () => {
  const { key = '' } = useParams<{ key: string }>();
  const [params, setParams] = useSearchParams();
  const { session } = useCommerceSession();
  const branchId = params.get('branch');
  const onBranchChange = (id: string) => setParams((p) => { const n = new URLSearchParams(p); n.set('branch', id); return n; }, { replace: true });

  // Handle path: "@handle" — the "@" is a marker only, stripped before it reaches the API.
  if (key.startsWith('@')) {
    return <ShopByHandleInner handle={key.slice(1)} session={session} branchId={branchId} onBranchChange={onBranchChange} />;
  }
  // Legacy sellerId path — resolve once, redirect to the canonical handle URL if the shop has one.
  return <ShopBySellerIdInner sellerId={key} session={session} branchId={branchId} onBranchChange={onBranchChange} search={params.toString()} />;
};

interface InnerProps {
  session: ReturnType<typeof useCommerceSession>['session'];
  branchId: string | null;
  onBranchChange: (id: string) => void;
}

const ShopByHandleInner: React.FC<InnerProps & { handle: string }> = ({ handle, session, branchId, onBranchChange }) => {
  const q = useStorefrontByHandle(session, handle || null);      // dedupes with the Storefront's own read
  return (
    <ShopPageShell name={q.data?.shops.find((s) => s.shop.id === branchId)?.shop.name ?? q.data?.shops[0]?.shop.name ?? q.data?.display_name}>
      <Storefront session={session} entry={{ handle }} branchId={branchId} onBranchChange={onBranchChange} />
    </ShopPageShell>
  );
};

const ShopBySellerIdInner: React.FC<InnerProps & { sellerId: string; search: string }> = ({ sellerId, session, branchId, onBranchChange, search }) => {
  const q = useStorefront(session, sellerId || null);
  const handle = q.data?.shops[0]?.shop.handle ?? null;
  if (handle) {
    // `replace` so the back button still points at wherever the buyer came from; the branch is kept.
    return <Navigate to={`/shop/@${encodeURIComponent(handle)}${search ? `?${search}` : ''}`} replace />;
  }
  return (
    <ShopPageShell name={q.data?.shops.find((s) => s.shop.id === branchId)?.shop.name ?? q.data?.shops[0]?.shop.name ?? q.data?.display_name}>
      <Storefront session={session} entry={{ sellerId }} branchId={branchId} onBranchChange={onBranchChange} />
    </ShopPageShell>
  );
};

/** /trade/shops/:shopId — the former basket page. Resolves the shop to its storefront and replaces the URL. */
export const ShopByIdRedirect: React.FC = () => {
  const { shopId = '' } = useParams<{ shopId: string }>();
  const { isAuthenticated } = useAuth();
  const { session } = useCommerceSession();
  const profile = useShopProfile(session, shopId, !!shopId && !!session);
  if (!isAuthenticated) {
    return (
      <div className="shop-page shop-page--gate" data-testid="shop-redirect-gate">
        <h1>Order from this shop</h1>
        <p>Sign in to see this shop’s items and order from it.</p>
        <Link to="/login?next=trade" className="st-btn st-btn--primary">Sign in</Link>
      </div>
    );
  }
  if (profile.data) return <Navigate to={storefrontPath(profile.data.seller_id, shopId)} replace />;
  if (profile.isError) {
    return (
      <div className="shop-page shop-page--gate" role="alert" data-testid="shop-redirect-error">
        <h1>This shop cannot be shown</h1>
        <p>It may have closed, or the link is wrong.</p>
        <Link to="/trade" className="st-btn st-btn--ghost">Back to Trade</Link>
      </div>
    );
  }
  return <p className="shop-page shop-page--gate" role="status"><RadarLoader size="sm" decorative inline />Opening the shop…</p>;
};

export default ShopPage;
