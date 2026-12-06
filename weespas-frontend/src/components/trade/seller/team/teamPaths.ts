// The staff-and-roles routes of the seller console (mounted in App.tsx).
export const TEAM_PATH = '/trade/sell/team';

export function businessTeamPath(businessId: string): string {
  return `${TEAM_PATH}/businesses/${encodeURIComponent(businessId)}`;
}

export function shopTeamPath(shopId: string): string {
  return `${TEAM_PATH}/shops/${encodeURIComponent(shopId)}`;
}
