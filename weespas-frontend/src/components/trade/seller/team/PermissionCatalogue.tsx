// PermissionCatalogue — a read-only view of GET /permissions/catalogue: the areas, their permissions, and
// the outcome in force for the Owner, a Manager and each Staff duty profile, exactly as the backend returns
// them. Reference data; it describes no business and no person, and nothing here can change it.
//
// The backend names the policy in force (`policy`). While that is the safe minimum, the detailed grid has
// not been decided by the Project Owner (OD-29 / OD-30) and the view says so — taken from the backend's
// label, not assumed.
import React from 'react';
import { usePermissionCatalogue } from '../../../../hooks/useGovernance';
import type { CommerceSession } from '../../../../api/commerce';
import Refusal from './Refusal';
import { isSafeMinimum, outcomeLabel } from './teamText';
import RadarLoader from '../../../ui/RadarLoader';

interface PermissionCatalogueProps {
  session: CommerceSession;
}

const PermissionCatalogue: React.FC<PermissionCatalogueProps> = ({ session }) => {
  const { data, isLoading, isError, error } = usePermissionCatalogue(session);

  return (
    <section className="team__panel" aria-labelledby="team-catalogue-h">
      <div className="team__panel-head">
        <h2 id="team-catalogue-h">Permissions</h2>
      </div>

      {isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the permission catalogue…</p>}
      {isError && <Refusal error={error} lead="Couldn’t load the permission catalogue." />}

      {data && (
        <>
          <p className="team__note" data-testid="catalogue-policy">
            Policy in force: <strong>{data.policy}</strong>
          </p>
          {isSafeMinimum(data.policy) && (
            <p className="team__notice" role="note" data-testid="catalogue-awaiting">
              The detailed permission grid has not been decided yet (awaiting the Project Owner’s decision).
              Until it is, the most restrictive rules apply — they are what this table shows.
            </p>
          )}

          <h3>Staff duty profiles</h3>
          <ul className="team__profiles" data-testid="catalogue-profiles">
            {data.duty_profiles.map((p) => (
              <li key={p.key}>
                <strong>{p.title}</strong>{' '}
                {p.permissions.length === 0
                  ? <span className="team__muted">— no shop permissions in force</span>
                  : <span>— {p.permissions.length} permission{p.permissions.length === 1 ? '' : 's'}: {p.permissions.join(', ')}</span>}
              </li>
            ))}
          </ul>

          {data.areas.map((area) => (
            <div key={area.key} className="team__area" data-testid="catalogue-area">
              <h3>{area.title}</h3>
              {area.permissions.length === 0 ? (
                <p className="team__state">No permissions in this area.</p>
              ) : (
                <div className="team__table-wrap">
                  <table className="team__table team__table--grid">
                    <caption className="team__sr">{area.title}: outcome for each role and duty profile</caption>
                    <thead>
                      <tr>
                        <th scope="col">Permission</th>
                        <th scope="col">Status</th>
                        <th scope="col">Owner</th>
                        <th scope="col">Manager</th>
                        {data.duty_profiles.map((p) => (
                          <th key={p.key} scope="col">Staff: {p.title}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {area.permissions.map((perm) => (
                        <tr key={perm.key} data-testid="catalogue-permission">
                          <th scope="row">
                            {perm.title}
                            <span className="team__sub"><code className="team__id">{perm.key}</code></span>
                          </th>
                          <td>{perm.planned ? `Planned (${perm.planned})` : 'In use'}</td>
                          <td data-outcome={perm.owner}>{outcomeLabel(perm.owner)}</td>
                          <td data-outcome={perm.manager}>{outcomeLabel(perm.manager)}</td>
                          {data.duty_profiles.map((p) => {
                            const outcome = perm.staff[p.key];
                            return (
                              <td key={p.key} data-outcome={outcome ?? ''}>
                                {outcome ? outcomeLabel(outcome) : '—'}
                              </td>
                            );
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          ))}
          {data.areas.length === 0 && (
            <p className="team__state" role="status">The catalogue is empty.</p>
          )}
        </>
      )}
    </section>
  );
};

export default PermissionCatalogue;
