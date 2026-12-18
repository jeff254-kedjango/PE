// OrderMoneyPanel — the money of ONE shop order, on the seller's order view (Commerce M10 / WP-C10).
//
// WHAT IS SHOWN, AND FROM WHICH ANSWER:
//   * the policy in force and what the caller may do — `GET /shops/{id}/financial-authority`. With no
//     Owner-approved financial authority (the production default) the panel says so and offers nothing;
//   * the order's financial state, reconciliation totals, the chain-verified flag and its linked records —
//     `GET …/shop-orders/{id}/financial`, asked ONLY when `…/permissions/mine` allows `records.statement.read`
//     (the Owner: read-only). Anybody else sees the state word the order itself carries, and the full answer of
//     an action they just recorded;
//   * the actions the authority marks `allowed` or `approval_required` for the caller — and, said plainly with
//     the service's reason, the ones it denies. Which of the allowed actions fit the order (a payment for an
//     unpaid order, a correction for a paid one) follows the order's state word as the service reports it.
//
// Nothing here is a payment until the service answers that it recorded one; nothing is derived or assumed.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import type { CommerceSession } from '../../../../api/commerce';
import type { PermissionsMineOut } from '../../../../api/governance';
import type { ShopOrder } from '../../../../api/shopOperations';
import { FIN_PERMISSION, MONEY_ACTIONS, type FinancialWrite, type MoneyAction } from '../../../../api/finance';
import { useFinancialAuthority, useOrderFinancial } from '../../../../hooks/useFinance';
import { permits } from '../../ops/opsText';
import RadarLoader from '../../../ui/RadarLoader';
import '../../receipts/receipt.css';
import { ACTION_LABEL, ACTION_PERMISSION, denialReason, financialStateLabel, outcomeWord, recordTypeLabel } from './financeText';
import { AuthorityPolicy, FinanceRefusal, FinancialSummary, RecordsTable, ShopReceiptView } from './FinanceParts';
import MoneyActionForm from './MoneyActionForm';

interface OrderMoneyPanelProps {
  session: CommerceSession;
  shopId: string;
  order: ShopOrder;
  mine: PermissionsMineOut;
  me?: string | null;
}

const PAYMENTS: readonly MoneyAction[] = ['cash', 'rail'];

const OrderMoneyPanel: React.FC<OrderMoneyPanelProps> = ({ session, shopId, order, mine, me }) => {
  const { toast } = useToast();
  const authority = useFinancialAuthority(session, shopId);
  const canRead = permits(mine, FIN_PERMISSION.statementRead);
  const read = useOrderFinancial(session, shopId, order.id, canRead);
  const [open, setOpen] = useState<MoneyAction | null>(null);
  /** The service's answer to the action this person just recorded here. */
  const [last, setLast] = useState<FinancialWrite | null>(null);

  const financial = (canRead ? read.data : undefined) ?? last?.financial ?? null;
  const stateWord = financial?.financial_state ?? order.financial_state;
  const fits = (a: MoneyAction) => (stateWord === 'none' ? PAYMENTS.includes(a) : !PAYMENTS.includes(a));
  const a = authority.data;
  const outcomeOf = (action: MoneyAction) => a?.permissions[ACTION_PERMISSION[action]] ?? 'denied';
  const offered = a ? MONEY_ACTIONS.filter((x) => outcomeOf(x) !== 'denied' && fits(x)) : [];
  const denied = a ? MONEY_ACTIONS.filter((x) => outcomeOf(x) === 'denied') : [];

  const done = (write: FinancialWrite) => {
    setLast(write);
    setOpen(null);
    toast.success(write.replayed
      ? 'The service had already recorded this request — nothing was written twice.'
      : `${recordTypeLabel(write.record.record_type)} recorded.`);
  };

  return (
    <section className="team__panel" aria-labelledby="order-money-h" data-testid="order-money" data-order-id={order.id}>
      <div className="team__panel-head"><h3 id="order-money-h">Money</h3></div>

      {authority.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Asking the service what you may do with money here…</p>}
      {authority.isError && <FinanceRefusal error={authority.error} lead="The service did not say what you may do with money here, so nothing is offered." />}
      {a && <AuthorityPolicy authority={a} />}

      {canRead && read.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the order’s financial records…</p>}
      {canRead && read.isError && <FinanceRefusal error={read.error} lead="Couldn’t load the order’s financial records." />}
      {financial ? (
        <>
          <FinancialSummary financial={financial} />
          {financial.records && financial.records.length > 0 && (
            <RecordsTable records={financial.records} me={me} caption="The financial records of this order, in the order they were written" />
          )}
          {financial.records && financial.records.length === 0 && (
            <p className="team__state" role="status" data-testid="finance-no-records">No financial record exists for this order.</p>
          )}
        </>
      ) : (!canRead || read.isError) && (
        <p className="team__note" data-testid="finance-state-word" data-financial-state={stateWord}>
          Money state reported on the order: <strong>{financialStateLabel(stateWord)}</strong> (“{stateWord}”).
          {!canRead && ' The service gives the shop’s financial records — amounts, reconciliation and the record chain — to the Owner only; your role here does not include reading them.'}
        </p>
      )}
      {!canRead && last && (
        <>
          <p className="team__sub" data-testid="finance-from-write">Shown from the service’s answer to what you just recorded.</p>
          {/* The write's answer carries the record(s) it wrote, not the whole chain (that is the Owner's read). */}
          <RecordsTable records={last.settlement ? [last.record, last.settlement] : [last.record]} me={me}
                        caption="The financial record the service wrote for what you just recorded" />
        </>
      )}

      {last?.receipt && <ShopReceiptView receipt={last.receipt} me={me} />}

      {a && (
        <div className="ops__stack" data-testid="money-actions">
          {offered.length > 0 && !open && (
            <div className="ops__actions">
              {offered.map((x) => (
                <button key={x} type="button" className="seller-btn seller-btn--ghost" data-testid="money-open" data-action={x}
                        data-outcome={outcomeOf(x)} onClick={() => setOpen(x)}>
                  {ACTION_LABEL[x]}{outcomeOf(x) === 'approval_required' ? ' (needs approval)' : ''}…
                </button>
              ))}
            </div>
          )}
          {open && (
            <MoneyActionForm key={open} session={session} shopId={shopId} order={order} action={open} outcome={outcomeOf(open)}
                             records={financial?.records ?? null} onDone={done} onClose={() => setOpen(null)} />
          )}
          {offered.length === 0 && (
            <p className="team__note" data-testid="money-none-offered">
              {denied.length === MONEY_ACTIONS.length
                ? 'The service allows you no financial action on this order.'
                : 'None of the financial actions the service allows you applies to this order in its present money state.'}
            </p>
          )}
          {denied.length > 0 && (
            <details data-testid="money-denied">
              <summary>What the service does not allow you here ({denied.length})</summary>
              <ul>
                {denied.map((x) => (
                  <li key={x} data-testid="money-denied-row" data-action={x} data-reason={a.reasons[ACTION_PERMISSION[x]] ?? ''}>
                    {ACTION_LABEL[x]} — {outcomeWord(outcomeOf(x))}: {denialReason(a, ACTION_PERMISSION[x])}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}
    </section>
  );
};

export default OrderMoneyPanel;
