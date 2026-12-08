// How every shop-operations screen shows what the backend answered when it said no (or could not be
// reached), and how it says that the backend's introspection does not allow a section. One alert, one plain
// sentence, the backend's code kept on the element for support and tests.
import React from 'react';
import type { PermissionsMineOut } from '../../../api/governance';
import { isSafeMinimum, refusalCode, roleLabel } from '../seller/team/teamText';
import { opsRefusalMessage } from './opsText';

export const OpsRefusal: React.FC<{ error: unknown; lead?: string }> = ({ error, lead }) => (
  <p className="team__refusal" role="alert" data-testid="ops-refusal" data-code={refusalCode(error)}>
    {lead ? `${lead} ` : ''}{opsRefusalMessage(error)}
  </p>
);

/** A section the backend's introspection does not allow for the caller: said plainly, nothing requested. */
export const NotAllowed: React.FC<{ mine: PermissionsMineOut; what: string; permission: string }> = ({ mine, what, permission }) => (
  <p className="team__refusal" role="alert" data-testid="ops-not-allowed" data-permission={permission}>
    The service reports that your role here ({roleLabel(mine.role)}) does not include {what}. Nothing was requested.
  </p>
);

/** Under the provisional policy the detailed grid is not decided: said as that, never as a rule. */
export const ProvisionalNotice: React.FC<{ mine: PermissionsMineOut }> = ({ mine }) => {
  if (!isSafeMinimum(mine.policy) || mine.role === 'owner') return null;
  return (
    <p className="team__notice" role="note" data-testid="ops-provisional">
      The detailed permission grid has not been decided yet (awaiting the Project Owner’s decision). Until it
      is, the most restrictive rules apply
      {mine.role === 'staff' ? ': the service currently refuses shop operations to Staff.' : '.'}
      <span className="team__sub">Policy in force: {mine.policy}</span>
    </p>
  );
};

export const LoadMore: React.FC<{ query: { hasNextPage: boolean; isFetchingNextPage: boolean; fetchNextPage: () => unknown }; what: string }> = ({ query, what }) => (
  query.hasNextPage ? (
    <button type="button" className="seller-btn seller-btn--ghost team__btn" disabled={query.isFetchingNextPage}
            onClick={() => { void query.fetchNextPage(); }} data-testid="ops-load-more">
      {query.isFetchingNextPage ? 'Loading…' : `Load older ${what}`}
    </button>
  ) : null
);
