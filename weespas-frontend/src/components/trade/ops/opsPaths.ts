// The shop-operations routes (mounted in App.tsx). Navigation only: every page asks the backend who the
// caller is there and shows its refusal to a person who typed an address they have no authority for.
export const SHOP_OPS_TABS = ['branch', 'hours', 'catalogue', 'offers', 'stock', 'transfers', 'orders', 'money'] as const;
export type ShopOpsTab = (typeof SHOP_OPS_TABS)[number];

/** Seller console: one branch's operations. */
export function shopOpsPath(shopId: string, tab?: ShopOpsTab): string {
  return `/trade/sell/shops/${encodeURIComponent(shopId)}${tab ? `/${tab}` : ''}`;
}

/** Seller console: the suppliers of a business. */
export function suppliersPath(businessId: string): string {
  return `/trade/sell/businesses/${encodeURIComponent(businessId)}/suppliers`;
}

/** Customer: one shop's published items and the caller's basket there. */
export function shopBasketPath(shopId: string): string {
  return `/trade/shops/${encodeURIComponent(shopId)}`;
}

/** Customer: the caller's own shop orders. */
export const MY_ORDERS_PATH = '/trade/orders';

export function myOrderPath(orderId: string): string {
  return `${MY_ORDERS_PATH}/${encodeURIComponent(orderId)}`;
}
