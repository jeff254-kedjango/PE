// MyPermissions — what the signed-in person may do in one shop (or business), exactly as the backend's
// introspection returned it (PermissionsMineOut): their role, duty profile, the policy in force and the
// outcome of every permission in use. Titles come from the catalogue when it is loaded; the key is always
// shown. Read-only: this is a description of the server's answer, not a setting.
import React from 'react';
import type { CatalogueOut, PermissionsMineOut } from '../../../../api/governance';
import { dutyProfileLabel, isSafeMinimum, outcomeLabel, roleLabel } from './teamText';

interface MyPermissionsProps {
  mine: PermissionsMineOut;
  catalogue?: CatalogueOut;
}

const MyPermissions: React.FC<MyPermissionsProps> = ({ mine, catalogue }) => {
  const titles = new Map<string, string>();
  for (const area of catalogue?.areas ?? []) for (const p of area.permissions) titles.set(p.key, p.title);
  const entries = Object.entries(mine.permissions).sort(([a], [b]) => a.localeCompare(b));
  const allowed = entries.filter(([, o]) => o === 'allowed').length;
  const needsApproval = entries.filter(([, o]) => o === 'approval_required').length;

  return (
    <section className="team__panel" aria-labelledby="team-my-permissions-h">
      <div className="team__panel-head">
        <h2 id="team-my-permissions-h">My permissions here</h2>
      </div>
      <p className="team__note" data-testid="my-permissions-role">
        Your role: <strong>{roleLabel(mine.role)}</strong>
        {mine.role === 'staff' ? ` — ${dutyProfileLabel(mine.duty_profile, catalogue?.duty_profiles)}` : ''}
        {' · '}{mine.shop_id ? 'this shop' : 'the whole business'}
        <span className="team__sub">Policy in force: {mine.policy}</span>
      </p>
      {isSafeMinimum(mine.policy) && (
        <p className="team__notice" role="note">
          The detailed permission grid has not been decided yet (awaiting the Project Owner’s decision). Until
          it is, the most restrictive rules apply.
        </p>
      )}
      <p className="team__note" data-testid="my-permissions-summary">
        {allowed} of {entries.length} permissions allowed{needsApproval ? `, ${needsApproval} need approval` : ''}.
      </p>

      {entries.length === 0 ? (
        <p className="team__state" role="status">No permissions are listed.</p>
      ) : (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="my-permissions-table">
            <caption className="team__sr">Your permissions and their outcome</caption>
            <thead>
              <tr>
                <th scope="col">Permission</th>
                <th scope="col">For you</th>
              </tr>
            </thead>
            <tbody>
              {entries.map(([key, outcome]) => (
                <tr key={key} data-testid="my-permission" data-outcome={outcome}>
                  <th scope="row">
                    {titles.get(key) ?? key}
                    {titles.has(key) && <span className="team__sub"><code className="team__id">{key}</code></span>}
                  </th>
                  <td>{outcomeLabel(outcome)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
};

export default MyPermissions;
