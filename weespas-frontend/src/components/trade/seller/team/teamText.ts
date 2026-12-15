// Words for the staff-and-roles screens (M8 / WP-C8): labels for what the backend returns, and one plain
// sentence for each refusal it can answer with. Nothing here decides anything — it only says, in the
// console's language, what the API said.
import { DownstreamAuthError } from '../../../../api/config';
import { GovernanceApiError, type ShopRef } from '../../../../api/governance';

const ROLE_LABELS: Record<string, string> = { owner: 'Owner', manager: 'Manager', staff: 'Staff' };

/** "Owner" / "Manager" / "Staff"; an unknown word is shown as the backend sent it. */
export function roleLabel(role: string): string {
  return ROLE_LABELS[role] ?? role;
}

const STATE_LABELS: Record<string, string> = {
  active: 'Active',
  deactivated: 'Deactivated',
  expired: 'Expired',
  revoked: 'Removed',
  pending: 'Pending',
  accepted: 'Accepted',
  declined: 'Declined',
  approved: 'Approved',
  rejected: 'Rejected',
  cancelled: 'Cancelled',
  voided: 'Voided',
  used: 'Used',
};

/** A membership / invitation / approval state. `revokedWord`: an invitation is "Withdrawn", a member "Removed". */
export function stateLabel(state: string, revokedWord = 'Removed'): string {
  if (state === 'revoked') return revokedWord;
  return STATE_LABELS[state] ?? state;
}

const OUTCOME_LABELS: Record<string, string> = {
  allowed: 'Allowed',
  denied: 'Not allowed',
  approval_required: 'Needs approval',
};

export function outcomeLabel(outcome: string): string {
  return OUTCOME_LABELS[outcome] ?? outcome;
}

/** A duty-profile key as a title, from the backend's catalogue when it is loaded; else the key itself. */
export function dutyProfileLabel(
  key: string | null | undefined,
  profiles?: ReadonlyArray<{ key: string; title: string }>,
): string {
  if (!key) return '—';
  return profiles?.find((p) => p.key === key)?.title ?? key;
}

/** "Whole business", or the shop's name when the backend gave one for this id (else the id). */
export function scopeLabel(shopId: string | null | undefined, shops?: ReadonlyArray<ShopRef>): string {
  if (!shopId) return 'Whole business';
  const name = shops?.find((s) => s.shop_id === shopId)?.name;
  return name ? `Shop: ${name}` : `Shop ${shopId}`;
}

/** A timestamp for a table cell; '—' when there is none. */
export function formatWhen(iso: string | null | undefined): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString('en-KE', { dateStyle: 'medium', timeStyle: 'short' });
}

export interface RefusalContext {
  /** What a membership / invitation would cover — words the manager-exists sentence. */
  scope?: 'business' | 'shop';
}

const NOT_FOUND =
  'Nothing to show here. Either this does not exist, or your account has no role in it — the service ' +
  'gives the same answer for both.';

/** One plain sentence for whatever a governance call threw. The backend's code is authoritative; this only
 *  words it. An unknown code is reported as such, with the code, never guessed at. */
export function refusalMessage(err: unknown, context: RefusalContext = {}): string {
  if (err instanceof DownstreamAuthError) {
    return 'Your seller session needs to be renewed. Reload the page and try again.';
  }
  if (!(err instanceof GovernanceApiError)) {
    return 'Couldn’t reach the service. Check your connection and try again.';
  }
  const where = context.scope === 'shop' ? 'This shop' : context.scope === 'business' ? 'This business' : 'This business or shop';
  switch (err.code) {
    case 'not-found':
      return NOT_FOUND;
    case 'permission-denied':
      return err.permission
        ? `Your role does not allow this (permission: ${err.permission}).`
        : 'Your role does not allow this.';
    case 'approval-required':
      return 'This needs approval. A request was filed for the Owner or a Manager of the shop to decide'
        + (err.approvalId ? ` (request ${err.approvalId}).` : '.');
    case 'approval-invalid':
      return 'That approval cannot be used: it must be approved, not expired, not used before, and for exactly this request.';
    case 'self-approval':
      return 'You cannot decide your own request. The Owner or another Manager of the shop must decide it.';
    case 'grant-beyond-authority':
      return 'You cannot give a role beyond your own authority.';
    case 'outside-scope':
      return 'That is outside the shop or business your Manager role covers. Nothing was changed.';
    case 'membership-deactivated':
      return 'This person is already deactivated.';
    case 'membership-not-deactivated':
      return 'This person is not deactivated — there is nothing to reactivate.';
    case 'deactivation-staff-only':
      return 'Only a Staff member can be deactivated. A Manager is appointed and removed by the Owner.';
    case 'invitation-pending':
      return 'This person already has a pending invitation here. Withdraw it first, or wait for their answer.';
    case 'membership-exists':
      return 'This person already has a role here. To change it, remove them first, then invite them again.';
    case 'manager-exists':
      return `${where} already has a Manager. Remove the current Manager first, then invite the new one — `
        + 'replacing a Manager is two steps.';
    case 'invitation-not-pending':
      return 'This invitation is no longer pending — it was already answered, withdrawn or has expired.';
    case 'invitation-not-acceptable':
      return 'This invitation can no longer be accepted. Ask the business Owner for a new one.';
    case 'invitation-expired':
      return 'This invitation has expired. Ask the business Owner for a new one.';
    case 'membership-not-active':
      return 'This person’s role had already ended — there is nothing to remove.';
    case 'approval-not-pending':
      return 'This request is no longer pending — it was already decided, cancelled or has expired.';
    case 'approval-not-decidable':
      return 'This request can no longer be decided.';
    case 'approval-expired':
      return 'This request has expired. The person who asked must try the action again to file a new one.';
    case 'role-invalid':
      return 'Choose a role: Manager or Staff.';
    case 'duty-profile-required':
      return 'A Staff member needs a duty profile. Choose one.';
    case 'duty-profile-not-allowed':
      return 'A Manager has no duty profile. Remove it and try again.';
    case 'invitee-invalid':
      return 'That is not a valid Weespas user ID. Check it with the person you are inviting.';
    case 'invitee-is-owner':
      return 'You cannot invite yourself or the business Owner.';
    case 'shop-not-in-business':
      return 'That shop does not belong to this business.';
    case 'expiry-invalid':
      return 'The invitation’s lifetime is outside what the service allows (1 to 720 hours).';
    case 'membership-end-invalid':
      return 'The role’s end date must be later than the moment the invitation expires.';
    case 'validation':
      return 'The service did not accept what was sent. Check the fields and try again.';
    case 'unavailable':
      return 'The service cannot confirm your session right now. Try again in a moment.';
    default:
      return `The service refused this (${err.status} ${err.code}).`;
  }
}

/** The backend's code for an error, for a data attribute / test — '' when it carries none. */
export function refusalCode(err: unknown): string {
  return err instanceof GovernanceApiError ? err.code : '';
}

/** The backend marks the provisional policy with this prefix (commerce/core/permissions.py policy_label):
 *  the detailed grid then still awaits the Project Owner's decision. */
export function isSafeMinimum(policy: string): boolean {
  return policy.trim().toLowerCase().startsWith('safe-minimum');
}
