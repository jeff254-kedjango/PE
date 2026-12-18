// MoneyActionForm — ONE financial write on a shop order (Commerce M10 / WP-C10): a cash payment, a rail payment
// (the inert stub), a refund, a reversal, a correction, an adjustment or a chargeback.
//
// THE INTENT. Pressing the button makes an INTENT: the exact body and one Idempotency-Key, made once. While the
// outcome of that intent is not known (no answer, a server fault) or it waits for an approval, the fields are
// locked and "Send again" repeats the SAME body with the SAME key — the server then either performs it once or
// returns the first result (`replayed`). A new key is made only for a new intent: after an answer (performed or
// refused), or when the person discards the pending one.
//
// APPROVAL. An action the authority marks `approval_required` is answered 403 `approval-required` with the request
// it filed. The request is shown with its state as the service reports it; once it is approved — by somebody else,
// on the shop's approvals screen — "Send again with the approval" repeats the same intent with X-PE-Approval-Id.
//
// The server decides everything: the amount of a payment must be the order's total, and every refusal is shown.
import React, { useState } from 'react';
import { Link } from 'react-router';
import type { CommerceSession } from '../../../../api/commerce';
import { majorToCents } from '../../../../api/commerce';
import { approvalRequestedBy } from '../../../../api/governance';
import { newIdempotencyKey, type ShopOrder } from '../../../../api/shopOperations';
import {
  REASON_MAX, REASON_MIN, type FinancialRecord, type FinancialWrite, type MoneyAction, type MoneyBody, type MoneyIntent,
} from '../../../../api/finance';
import { useApproval } from '../../../../hooks/useGovernance';
import { useMoneyWrite } from '../../../../hooks/useFinance';
import { outcomeUnknown } from '../../../../hooks/useShopOperations';
import { shopTeamPath } from '../team/teamPaths';
import { formatWhen, stateLabel } from '../team/teamText';
import { formatMoney } from '../../ops/opsText';
import { ACTION_HELP, ACTION_LABEL, recordTypeLabel } from './financeText';
import { FinanceRefusal } from './FinanceParts';

interface MoneyActionFormProps {
  session: CommerceSession;
  shopId: string;
  order: ShopOrder;
  action: MoneyAction;
  /** The authority's outcome for this action: `allowed` or `approval_required` (a denied action has no form). */
  outcome: string;
  /** The order's records when the caller has them (to name the record a correction refers to). */
  records?: FinancialRecord[] | null;
  onDone: (write: FinancialWrite) => void;
  onClose: () => void;
}

const NEEDS_AMOUNT: readonly MoneyAction[] = ['refund', 'correction', 'adjustment', 'chargeback'];
const NEEDS_REASON: readonly MoneyAction[] = ['refund', 'reversal', 'correction', 'adjustment', 'chargeback'];
const NEEDS_DIRECTION: readonly MoneyAction[] = ['correction', 'adjustment'];

const MoneyActionForm: React.FC<MoneyActionFormProps> = ({ session, shopId, order, action, outcome, records, onDone, onClose }) => {
  const write = useMoneyWrite(session, shopId, order.id);
  const [amount, setAmount] = useState('');
  const [reason, setReason] = useState('');
  const [direction, setDirection] = useState<'increase' | 'decrease'>('decrease');
  const [original, setOriginal] = useState('');
  /** The intent whose outcome is still open (unknown, or waiting for an approval). */
  const [intent, setIntent] = useState<MoneyIntent | null>(null);
  const [approvalId, setApprovalId] = useState<string | null>(null);
  const approval = useApproval(session, shopId, approvalId);

  const isPayment = action === 'cash' || action === 'rail';
  const cents = NEEDS_AMOUNT.includes(action) ? majorToCents(amount) : null;
  const trimmed = reason.trim();
  const minAmount = action === 'correction' ? 0 : 1;
  const valid = (!NEEDS_AMOUNT.includes(action) || (amount.trim() !== '' && cents !== null && cents >= minAmount))
    && (!NEEDS_REASON.includes(action) || (trimmed.length >= REASON_MIN && trimmed.length <= REASON_MAX))
    && (action !== 'correction' || original.trim() !== '');

  const body = (): MoneyBody => {
    switch (action) {
      case 'cash':
      case 'rail':
        return { amount_cents: order.total_cents, currency: order.currency };
      case 'reversal':
        return { reason: trimmed };
      case 'refund':
      case 'chargeback':
        return { amount_cents: cents ?? 0, reason: trimmed };
      case 'correction':
        return { original_record_id: original.trim(), amount_cents: cents ?? 0, direction, reason: trimmed };
      default:
        return { amount_cents: cents ?? 0, direction, reason: trimmed, ...(original.trim() ? { original_record_id: original.trim() } : {}) };
    }
  };

  const send = (next: MoneyIntent) => {
    setIntent(next);
    write.mutate(next, {
      onSuccess: (answer) => { setIntent(null); setApprovalId(null); onDone(answer); },
      onError: (error) => {
        const filed = approvalRequestedBy(error);
        if (filed) { setApprovalId(filed); return; }            // the intent waits for a decision
        if (outcomeUnknown(error)) return;                        // the intent stays: the same request may be repeated
        setIntent(null);                                          // an answer: this intent is over
        setApprovalId(null);
      },
    });
  };

  const start = (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || write.isPending || intent) return;
    send({ action, body: body(), idempotencyKey: newIdempotencyKey() });
  };
  const discard = () => { write.reset(); setIntent(null); setApprovalId(null); };

  const busy = write.isPending;
  const locked = busy || intent !== null;
  const waiting = intent !== null && approvalId !== null;
  const unknown = intent !== null && approvalId === null && !busy && write.isError;
  const state = approval.data?.state;
  const id = (field: string) => `money-${action}-${field}`;

  return (
    <form className="ops__form" aria-label={ACTION_LABEL[action]} data-testid="money-form" data-action={action}
          data-outcome={outcome} onSubmit={start}>
      <h4>{ACTION_LABEL[action]}</h4>
      <p className={action === 'rail' ? 'team__notice' : 'team__note'} role={action === 'rail' ? 'note' : undefined} data-testid="money-help">
        {ACTION_HELP[action]}
      </p>
      {outcome === 'approval_required' && (
        <p className="team__notice" role="note" data-testid="money-needs-approval">
          The service requires an approval for this action: the first attempt files a request, and nothing is recorded
          until somebody else — the Owner or another Manager of the shop — approves it.
        </p>
      )}

      {isPayment && (
        <p className="team__note" data-testid="money-amount-fixed">
          Amount: <strong>{formatMoney(order.total_cents, order.currency)}</strong> — the order’s total. The service accepts no other amount.
        </p>
      )}
      {NEEDS_AMOUNT.includes(action) && (
        <div className="seller-field seller-field--narrow">
          <label htmlFor={id('amount')}>Amount ({order.currency}){action === 'correction' && <span className="seller-field__hint"> (0 corrects a fact without moving the net)</span>}</label>
          <input id={id('amount')} type="number" inputMode="decimal" min={minAmount === 0 ? 0 : 0.01} step="0.01" required value={amount}
                 disabled={locked} onChange={(e) => setAmount(e.target.value)} data-testid="money-amount" />
        </div>
      )}
      {NEEDS_DIRECTION.includes(action) && (
        <div className="seller-field seller-field--narrow">
          <label htmlFor={id('direction')}>Direction</label>
          <select id={id('direction')} value={direction} disabled={locked} data-testid="money-direction"
                  onChange={(e) => setDirection(e.target.value === 'increase' ? 'increase' : 'decrease')}>
            <option value="decrease">Decrease what is held for the order</option>
            <option value="increase">Increase what is held for the order</option>
          </select>
        </div>
      )}
      {NEEDS_DIRECTION.includes(action) && (
        <div className="seller-field">
          <label htmlFor={id('original')}>
            Record it refers to{action === 'adjustment' && <span className="seller-field__hint"> (optional)</span>}
          </label>
          {records && records.length > 0 ? (
            <select id={id('original')} value={original} disabled={locked} required={action === 'correction'} data-testid="money-original"
                    onChange={(e) => setOriginal(e.target.value)}>
              <option value="">{action === 'correction' ? 'Choose a record…' : 'None'}</option>
              {records.map((r) => (
                <option key={r.id} value={r.id}>#{r.seq} {recordTypeLabel(r.record_type)} {formatMoney(r.amount_cents, r.currency)} · {formatWhen(r.created_at)}</option>
              ))}
            </select>
          ) : (
            <input id={id('original')} type="text" maxLength={64} value={original} disabled={locked} required={action === 'correction'}
                   placeholder="the record’s id, as shown on the record" onChange={(e) => setOriginal(e.target.value)} data-testid="money-original" />
          )}
        </div>
      )}
      {NEEDS_REASON.includes(action) && (
        <div className="seller-field">
          <label htmlFor={id('reason')}>Reason <span className="seller-field__hint">(required, {REASON_MIN}–{REASON_MAX} characters — kept on the record)</span></label>
          <textarea id={id('reason')} className="seller-field__textarea" required minLength={REASON_MIN} maxLength={REASON_MAX} value={reason}
                    disabled={locked} onChange={(e) => setReason(e.target.value)} data-testid="money-reason" />
        </div>
      )}

      {!intent && (
        <div className="ops__actions">
          <button type="submit" className="seller-btn seller-btn--primary" disabled={!valid || busy} data-testid="money-submit">
            {ACTION_LABEL[action]}
          </button>
          <button type="button" className="seller-btn seller-btn--ghost" onClick={onClose}>Close</button>
        </div>
      )}
      {busy && <p className="team__state" role="status" data-testid="money-sending">Sending to the service…</p>}

      {waiting && intent && (
        <div className="team__detail" role="region" aria-label="Approval request" data-testid="money-approval" data-approval-id={approvalId ?? ''}
             data-state={state ?? ''}>
          <p className="team__notice" role="status">
            Nothing was recorded. This needs approval: request <code className="team__id">{approvalId}</code> was filed for the Owner
            or another Manager of the shop to decide on the{' '}
            <Link to={shopTeamPath(shopId)} data-testid="money-approval-link">shop’s approval requests</Link> screen.
          </p>
          {approval.isError && <FinanceRefusal error={approval.error} lead="The request’s state could not be read." />}
          {approval.data && (
            <p className="team__note" data-testid="money-approval-state">
              State reported by the service: <strong>{stateLabel(approval.data.state)}</strong>
              <span className="team__sub">Can be decided until {formatWhen(approval.data.expires_at)}</span>
            </p>
          )}
          <div className="ops__actions">
            <button type="button" className="seller-btn seller-btn--primary" disabled={busy || state !== 'approved'} data-testid="money-approval-retry"
                    onClick={() => send({ ...intent, approvalId: approvalId ?? undefined })}>
              Send again with the approval
            </button>
            <button type="button" className="seller-btn seller-btn--ghost" disabled={approval.isFetching} data-testid="money-approval-check"
                    onClick={() => { void approval.refetch(); }}>
              {approval.isFetching ? 'Checking…' : 'Check the request again'}
            </button>
            <button type="button" className="seller-btn seller-btn--ghost" disabled={busy} onClick={discard} data-testid="money-discard">
              Give up this attempt
            </button>
          </div>
          {state && state !== 'approved' && state !== 'pending' && (
            <p className="team__refusal" role="alert" data-testid="money-approval-closed">
              The request is {stateLabel(state).toLowerCase()}: it can no longer be used. Give up this attempt and start again if it is still needed.
            </p>
          )}
        </div>
      )}

      {unknown && intent && (
        <div className="team__detail" role="region" aria-label="Outcome unknown" data-testid="money-unknown">
          <p className="team__refusal" role="alert">
            The service did not answer, so it is not known whether this was recorded. “Send again” repeats exactly the same
            request with the same repeat-protection key: it is recorded once at most.
          </p>
          <div className="ops__actions">
            <button type="button" className="seller-btn seller-btn--primary" data-testid="money-retry" onClick={() => send(intent)}>
              Send again (same request)
            </button>
            <button type="button" className="seller-btn seller-btn--ghost" data-testid="money-discard" onClick={discard}>
              Give up this attempt
            </button>
          </div>
          <p className="team__sub">If you give up, check the order’s money state before recording anything again.</p>
        </div>
      )}

      {write.isError && !waiting && <FinanceRefusal error={write.error} lead={unknown ? undefined : 'Nothing was changed.'} currency={order.currency} />}
    </form>
  );
};

export default MoneyActionForm;
