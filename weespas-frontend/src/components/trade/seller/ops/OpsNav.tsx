// OpsNav — the shop-operations entries in the seller console header (M9 / WP-C9), drawn from the backend's
// introspection (GET /me/memberships) and from nothing else:
//
//   * one "Run <shop>" per shop the backend lists under an authority in force for the caller;
//   * one "Suppliers" per business in which that authority is business-wide (suppliers are business records).
//
// While the answer is loading, or if it could not be had, NOTHING is shown. These links are navigation, not
// authorisation: each page asks the backend again (…/permissions/mine) and shows only what that answer
// allows — for a Staff member under the policy in force, that the service refuses the operations.
import React from 'react';
import { Link } from 'react-router';
import { useMyMemberships } from '../../../../hooks/useGovernance';
import type { CommerceSession } from '../../../../api/commerce';
import { shopOpsPath, suppliersPath } from '../../ops/opsPaths';

const OpsNav: React.FC<{ session: CommerceSession | null }> = ({ session }) => {
  const memberships = useMyMemberships(session);
  const authorities = memberships.data?.authorities ?? [];

  const shops = new Map<string, string>();
  for (const a of authorities) for (const s of a.shops) shops.set(s.shop_id, s.name);
  const businesses = new Map<string, string | null>();
  for (const a of authorities) if (!a.shop_id) businesses.set(a.business_id, a.business_name);

  if (shops.size === 0 && businesses.size === 0) return null;

  return (
    <nav className="team-nav" aria-label="Shop operations" data-testid="ops-nav">
      {[...shops].map(([shopId, name]) => (
        <Link key={shopId} to={shopOpsPath(shopId)} className="seller-btn seller-btn--ghost" data-testid="ops-nav-shop" data-shop-id={shopId}>
          Run {name}
        </Link>
      ))}
      {[...businesses].map(([businessId, name]) => (
        <Link key={businessId} to={suppliersPath(businessId)} className="seller-btn seller-btn--ghost" data-testid="ops-nav-suppliers">
          Suppliers{businesses.size > 1 ? `: ${name ?? businessId}` : ''}
        </Link>
      ))}
    </nav>
  );
};

export default OpsNav;
