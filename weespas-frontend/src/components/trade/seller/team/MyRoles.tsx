// MyRoles — where the signed-in person holds authority now (GET /me/memberships): each business they own
// and each membership in force, with the shops it covers. Only authority in force is listed by the backend;
// an ended or removed role simply is not there.
//
// The links are navigation only. "Manage people" is offered where the backend lists the person as Owner,
// "Manage staff" where it lists the person as Manager (OD-30, decided 2026-12-08: a Manager manages the Staff
// of the shop or business its role covers); the management page asks the backend again — what the person may
// see and do there is the backend's answer — and shows its refusal if the answer has changed.
import React from 'react';
import { Link } from 'react-router';
import type { DutyProfileOut, MyMembershipsOut } from '../../../../api/governance';
import { businessTeamPath, shopTeamPath } from './teamPaths';
import { shopOpsPath } from '../../ops/opsPaths';
import { dutyProfileLabel, formatWhen, roleLabel } from './teamText';

interface MyRolesProps {
  data: MyMembershipsOut;
  profiles?: DutyProfileOut[];
}

const MyRoles: React.FC<MyRolesProps> = ({ data, profiles }) => (
  <section className="team__panel" aria-labelledby="team-my-roles-h">
    <div className="team__panel-head">
      <h2 id="team-my-roles-h">My roles</h2>
    </div>
    <p className="team__note">
      Your Weespas user ID: <code className="team__id" data-testid="my-user-id">{data.user_uuid}</code>
      <span className="team__sub">A business Owner needs this ID to invite you.</span>
    </p>

    {data.authorities.length === 0 ? (
      <p className="team__state" role="status" data-testid="my-roles-empty">
        You have no role in any business right now.
      </p>
    ) : (
      <ul className="team__cards" data-testid="my-roles-list">
        {data.authorities.map((a) => (
          <li key={a.membership_id ?? `owner-${a.business_id}`} className="team__card" data-testid="my-role" data-role={a.role}>
            <div className="team__card-main">
              <strong>{a.business_name ?? `Business ${a.business_id}`}</strong>
              <span>
                {roleLabel(a.role)}
                {a.role === 'staff' ? ` — ${dutyProfileLabel(a.duty_profile, profiles)}` : ''}
                {' · '}{a.shop_id ? 'one shop' : 'the whole business'}
              </span>
              <span className="team__sub">
                {a.granted_at ? `Since ${formatWhen(a.granted_at)}` : ''}
                {a.role !== 'owner' ? ` · ${a.ends_at ? `ends ${formatWhen(a.ends_at)}` : 'no end date'}` : ''}
              </span>
              {a.shops.length === 0 ? (
                <span className="team__sub">No shop is covered yet.</span>
              ) : (
                <ul className="team__shops">
                  {a.shops.map((s) => (
                    <li key={s.shop_id}>
                      <span>{s.name}</span>{' '}
                      <Link to={shopTeamPath(s.shop_id)} data-testid="my-role-shop-link">
                        My permissions and approvals<span className="team__sr"> in {s.name}</span>
                      </Link>
                      {' · '}
                      <Link to={shopOpsPath(s.shop_id)} data-testid="my-role-shop-ops">
                        Run the shop<span className="team__sr"> {s.name}</span>
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </div>
            {a.role === 'owner' && (
              <div className="team__card-actions">
                <Link to={businessTeamPath(a.business_id)} className="seller-btn seller-btn--primary team__btn"
                      data-testid="my-role-manage">
                  Manage people<span className="team__sr"> of {a.business_name ?? a.business_id}</span>
                </Link>
              </div>
            )}
            {a.role === 'manager' && (
              <div className="team__card-actions">
                <Link to={businessTeamPath(a.business_id)} className="seller-btn seller-btn--primary team__btn"
                      data-testid="my-role-manage-staff">
                  Manage staff<span className="team__sr"> of {a.business_name ?? a.business_id}</span>
                </Link>
              </div>
            )}
          </li>
        ))}
      </ul>
    )}
  </section>
);

export default MyRoles;
