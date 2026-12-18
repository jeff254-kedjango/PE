/** Seller console: one shop's digital shop floor (WP-C12). Mounted in App.tsx. */
export function shopFloorPath(shopId: string): string {
  return `/trade/sell/shops/${encodeURIComponent(shopId)}/floor`;
}
