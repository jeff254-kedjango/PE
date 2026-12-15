// The client boundary for the staff-and-roles tests: every NETWORK function of api/governance.ts replaced by
// a vi.fn(), everything else (the error class, constants, pure helpers) left real. Used from a vi.mock
// factory, so this file must not import api/governance itself:
//
//   vi.mock('<path>/api/governance', async (importOriginal) => {
//     const { mockGovernanceApi } = await import('<path>/test-utils/governanceMock');
//     return mockGovernanceApi(await importOriginal());
//   });
//
// A call a test did not arrange rejects loudly, so a screen that asks the backend for something it should
// not have asked for fails the test instead of passing on an undefined answer.
import { vi } from 'vitest';

export const GOVERNANCE_NETWORK_FUNCTIONS = [
  'governanceRequest',
  'retryWithApproval',
  'getPermissionCatalogue',
  'getMyMemberships',
  'getMyShopPermissions',
  'getMyBusinessPermissions',
  'createInvitation',
  'listBusinessInvitations',
  'revokeInvitation',
  'listMyInvitations',
  'acceptInvitation',
  'declineInvitation',
  'listMembers',
  'revokeMembership',
  'deactivateMembership',
  'reactivateMembership',
  'listShopApprovals',
  'getApproval',
  'decideApproval',
  'cancelApproval',
  'listPermissionDecisions',
] as const;

export function mockGovernanceApi<T extends object>(actual: T): T {
  const mocked: Record<string, unknown> = { ...(actual as Record<string, unknown>) };
  for (const name of GOVERNANCE_NETWORK_FUNCTIONS) {
    mocked[name] = vi.fn(() => Promise.reject(new Error(`unexpected call: ${name}`)));
  }
  return mocked as T;
}
