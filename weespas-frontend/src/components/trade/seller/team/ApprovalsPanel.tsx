// ApprovalsPanel — a shop's approval requests. The backend decides what the caller sees: the Owner and a
// Manager covering the shop get the shop's requests; any other member gets their own. A request is filed by
// a refused attempt (403 approval-required), never from this screen.
//
//   * list — filter by state, "only my requests";
//   * detail — what was attempted (operation and the body the server received), who asked, until when;
//   * decide — Approve / Reject with an optional note, in the app, as the signed-in person;
//   * cancel — the requester withdraws their own pending request.
//
// Which controls are SHOWN follows the backend: Approve / Reject when its introspection says
// `staff.approval.decide` is allowed (canDecide) and the request is pending and is not the caller's own;
// Cancel on the caller's own pending request. The backend decides again on every action — Staff are refused
// (permission-denied), the requester is refused (self-approval), a decided or expired request is refused —
// and that refusal is what is displayed.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import { useApproval, useApprovalAction, useShopApprovals } from '../../../../hooks/useGovernance';
import type { CommerceSession } from '../../../../api/commerce';
import { APPROVAL_STATES, REASON_MAX_LEN, type ApprovalState } from '../../../../api/governance';
import PersonId from './PersonId';
import Refusal from './Refusal';
import ConfirmAction from '../../ops/ConfirmAction';
import { formatWhen, roleLabel, stateLabel } from './teamText';
import RadarLoader from '../../../ui/RadarLoader';

interface ApprovalsPanelProps {
  session: CommerceSession;
  shopId: string;
  me: string | null;
  /** From GET /shops/{id}/permissions/mine: `staff.approval.decide` === 'allowed'. */
  canDecide: boolean;
}

const ApprovalsPanel: React.FC<ApprovalsPanelProps> = ({ session, shopId, me, canDecide }) => {
  const { toast } = useToast();
  const [state, setState] = useState<ApprovalState | ''>('pending');
  const [mine, setMine] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [note, setNote] = useState('');
  const list = useShopApprovals(session, shopId, state || undefined, mine);
  const detail = useApproval(session, shopId, selected);
  const act = useApprovalAction(session, shopId);

  const select = (approvalId: string) => {
    act.reset();
    setNote('');
    setSelected(approvalId);
  };

  const run = (action: 'approve' | 'reject' | 'cancel') => {
    if (!selected || act.isPending) return;
    const done = { approve: 'Approved.', reject: 'Rejected.', cancel: 'Request cancelled.' }[action];
    act.mutate(
      action === 'cancel'
        ? { approvalId: selected, action }
        : { approvalId: selected, action, note: note.trim() || undefined },
      { onSuccess: () => { toast.success(done); setNote(''); } },
    );
  };

  const approvals = list.data?.approvals ?? [];
  const a = detail.data;
  const isMine = !!a && !!me && a.requested_by === me;
  const pending = a?.state === 'pending';

  return (
    <section className="team__panel" aria-labelledby="team-approvals-h">
      <div className="team__panel-head">
        <h2 id="team-approvals-h">Approval requests</h2>
        <div className="team__filters">
          <label className="team__filter">
            State
            <select value={state} onChange={(e) => setState(e.target.value as ApprovalState | '')} data-testid="approvals-state">
              <option value="">All</option>
              {APPROVAL_STATES.map((s) => <option key={s} value={s}>{stateLabel(s)}</option>)}
            </select>
          </label>
          <label className="seller-toggle">
            <input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} data-testid="approvals-mine" />
            Only my requests
          </label>
        </div>
      </div>
      <p className="team__note">
        A request appears here when an action that needs approval is attempted. It is decided in the app by the
        Owner or a Manager of the shop — never by the person who asked.
      </p>

      {list.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading requests…</p>}
      {list.isError && <Refusal error={list.error} lead="Couldn’t load the requests." />}
      {list.data && approvals.length === 0 && (
        <p className="team__state" role="status" data-testid="approvals-empty">
          {state === 'pending' ? 'No request is waiting for a decision.' : 'No requests to show.'}
        </p>
      )}

      {approvals.length > 0 && (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="approvals-table">
            <caption className="team__sr">Approval requests of this shop</caption>
            <thead>
              <tr>
                <th scope="col">Asked</th>
                <th scope="col">By</th>
                <th scope="col">Permission</th>
                <th scope="col">Action</th>
                <th scope="col">State</th>
                <th scope="col"><span className="team__sr">Open</span></th>
              </tr>
            </thead>
            <tbody>
              {approvals.map((row) => (
                <tr key={row.approval_id} data-testid="approval-row" aria-current={row.approval_id === selected ? 'true' : undefined}>
                  <td>{formatWhen(row.requested_at)}</td>
                  <td><PersonId uuid={row.requested_by} me={me} /></td>
                  <td><code className="team__id">{row.permission}</code></td>
                  <td><code className="team__id">{row.operation_ref}</code></td>
                  <td>{stateLabel(row.state)}</td>
                  <td>
                    <button type="button" className="seller-btn seller-btn--ghost team__btn" onClick={() => select(row.approval_id)}
                            data-testid="approval-open">
                      View<span className="team__sr"> request {row.approval_id}</span>
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {selected && (
        <div className="team__detail" role="region" aria-label="Request detail" data-testid="approval-detail">
          <div className="team__panel-head">
            <h3>Request</h3>
            <button type="button" className="seller-btn seller-btn--tertiary team__btn" onClick={() => setSelected(null)}>
              Close
            </button>
          </div>
          {detail.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the request…</p>}
          {detail.isError && <Refusal error={detail.error} lead="Couldn’t load this request." />}
          {a && (
            <>
              <dl className="team__dl">
                <dt>State</dt>
                <dd data-testid="approval-detail-state">{stateLabel(a.state)}</dd>
                <dt>Asked by</dt>
                <dd><PersonId uuid={a.requested_by} me={me} /></dd>
                <dt>Asked</dt>
                <dd>{formatWhen(a.requested_at)}</dd>
                <dt>Can be decided until</dt>
                <dd>{formatWhen(a.expires_at)}</dd>
                <dt>Permission</dt>
                <dd><code className="team__id">{a.permission}</code></dd>
                <dt>Action attempted</dt>
                <dd><code className="team__id">{a.operation_ref}</code></dd>
                <dt>What was sent</dt>
                <dd>{a.operation_detail ? <pre className="team__pre">{a.operation_detail}</pre> : '—'}</dd>
                {a.decided_by && (
                  <>
                    <dt>Decided by</dt>
                    <dd>
                      <PersonId uuid={a.decided_by} me={me} />
                      {a.decided_role ? ` (${roleLabel(a.decided_role)})` : ''} · {formatWhen(a.decided_at)}
                    </dd>
                    <dt>Note</dt>
                    <dd>{a.decision_note || '—'}</dd>
                  </>
                )}
                {a.consumed_at && (
                  <>
                    <dt>Used</dt>
                    <dd>{formatWhen(a.consumed_at)}</dd>
                  </>
                )}
              </dl>

              {pending && canDecide && !isMine && (
                <div className="seller-form" data-testid="approval-decide">
                  <div className="seller-field">
                    <label htmlFor="approval-note">
                      Note <span className="seller-field__hint">(optional — kept with the decision)</span>
                    </label>
                    <textarea id="approval-note" className="seller-field__textarea" maxLength={REASON_MAX_LEN}
                              value={note} disabled={act.isPending} onChange={(e) => setNote(e.target.value)} />
                  </div>
                  <div className="team__card-actions">
                    <button type="button" className="seller-btn seller-btn--primary team__btn" disabled={act.isPending}
                            onClick={() => run('approve')} data-testid="approval-approve">
                      Approve
                    </button>
                    <ConfirmAction compact disabled={act.isPending} testId="approval-reject" prompt="Reject this request?"
                                   confirmLabel="Reject" onConfirm={() => run('reject')}>
                      Reject
                    </ConfirmAction>
                  </div>
                </div>
              )}
              {pending && isMine && (
                <div className="team__card-actions">
                  <p className="team__note" data-testid="approval-own-note">
                    You asked for this, so someone else — the Owner or a Manager of the shop — decides it.
                  </p>
                  <button type="button" className="seller-btn seller-btn--ghost team__btn" disabled={act.isPending}
                          onClick={() => run('cancel')} data-testid="approval-cancel">
                    Cancel my request
                  </button>
                </div>
              )}
              {pending && !canDecide && !isMine && (
                <p className="team__note" data-testid="approval-no-decide">
                  Your role does not decide requests. The Owner or a Manager of the shop does.
                </p>
              )}
              {act.isError && <Refusal error={act.error} lead="Nothing was changed." />}
            </>
          )}
        </div>
      )}
    </section>
  );
};

export default ApprovalsPanel;
