// DecisionLog — the business's permission-decision log, for its Owner: who did (or was refused) what, under
// which permission, in which shop, and who approved it where approval was required. Newest first; "Show
// older" asks the backend for the rows before the oldest one shown (`before`). Read-only — the log is
// append-only on the server and nothing here can change it.
import React, { useState } from 'react';
import { usePermissionDecisions } from '../../../../hooks/useGovernance';
import type { CommerceSession } from '../../../../api/commerce';
import type { ShopRef } from '../../../../api/governance';
import PersonId from './PersonId';
import Refusal from './Refusal';
import { formatWhen, outcomeLabel, roleLabel, scopeLabel } from './teamText';
import RadarLoader from '../../../ui/RadarLoader';

interface DecisionLogProps {
  session: CommerceSession;
  businessId: string;
  shops: ShopRef[];
  me: string | null;
}

const DecisionLog: React.FC<DecisionLogProps> = ({ session, businessId, shops, me }) => {
  const [shopId, setShopId] = useState('');
  const { data, isLoading, isError, error, hasNextPage, fetchNextPage, isFetchingNextPage } =
    usePermissionDecisions(session, businessId, shopId || undefined);

  const rows = data?.pages.flatMap((p) => p.decisions) ?? [];

  return (
    <section className="team__panel" aria-labelledby="team-log-h">
      <div className="team__panel-head">
        <h2 id="team-log-h">Activity log</h2>
        {shops.length > 0 && (
          <label className="team__filter">
            Shop
            <select value={shopId} onChange={(e) => setShopId(e.target.value)} data-testid="log-shop">
              <option value="">All</option>
              {shops.map((s) => <option key={s.shop_id} value={s.shop_id}>{s.name}</option>)}
            </select>
          </label>
        )}
      </div>
      <p className="team__note">
        Every sensitive action and every refusal, with the person who acted. This record cannot be edited.
      </p>

      {isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the log…</p>}
      {isError && rows.length === 0 && <Refusal error={error} lead="Couldn’t load the log." />}
      {data && rows.length === 0 && (
        <p className="team__state" role="status" data-testid="log-empty">Nothing has been recorded yet.</p>
      )}

      {rows.length > 0 && (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="log-table">
            <caption className="team__sr">Permission decisions of this business, newest first</caption>
            <thead>
              <tr>
                <th scope="col">When</th>
                <th scope="col">Person</th>
                <th scope="col">Role</th>
                <th scope="col">Scope</th>
                <th scope="col">Permission</th>
                <th scope="col">Result</th>
                <th scope="col">Action</th>
                <th scope="col">Approved by</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((d) => (
                <tr key={d.decision_id} data-testid="log-row" data-effect={d.effect}>
                  <td>{formatWhen(d.created_at)}</td>
                  <td><PersonId uuid={d.actor_user_uuid} me={me} /></td>
                  <td>{roleLabel(d.actor_role)}{d.duty_profile ? ` (${d.duty_profile})` : ''}</td>
                  <td>{scopeLabel(d.shop_id, shops)}</td>
                  <td><code className="team__id">{d.permission}</code></td>
                  <td>
                    {d.effect === 'performed' ? 'Done' : 'Refused'}
                    <span className="team__sub">{outcomeLabel(d.outcome)}{d.reason ? ` — ${d.reason}` : ''}</span>
                  </td>
                  <td>
                    <code className="team__id">{d.operation_ref}</code>
                    {d.detail && <span className="team__sub">{d.detail}</span>}
                  </td>
                  <td><PersonId uuid={d.approver_user_uuid} me={me} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {isError && rows.length > 0 && <Refusal error={error} lead="Couldn’t load older entries." />}
      {hasNextPage && (
        <button
          type="button"
          className="seller-btn seller-btn--ghost team__btn"
          disabled={isFetchingNextPage}
          onClick={() => { void fetchNextPage(); }}
          data-testid="log-older"
        >
          {isFetchingNextPage ? 'Loading…' : 'Show older'}
        </button>
      )}
    </section>
  );
};

export default DecisionLog;
