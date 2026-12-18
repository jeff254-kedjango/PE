// ShopMoneyPanel — the "Money" tab of one branch (Commerce M10 / WP-C10): who may do what with money here, the
// shop's financial records and receipts (the Owner's read-only view), and delegations.
//
// EVERYTHING IS DRAWN FROM THE SERVICE'S ANSWERS:
//   * `GET /shops/{id}/financial-authority` — the policy in force and, per financial permission, the outcome for
//     the caller with the reason of each denial. With no Owner-approved financial authority the tab says, first
//     and plainly, that recording payments is disabled — it does not hide the sections, it explains them;
//   * `…/permissions/mine` — whether the caller may read the financial records (`records.statement.read`) and the
//     receipts (`records.receipt.read`). Where it may not, the section says so and requests nothing.
//
// Read-only: no route updates or deletes a financial record, a receipt or a delegation, and no control here
// pretends to. Recording a payment happens on the order (Orders tab → open the order → Money).
//
// DEVELOPMENT DATA: the financial routes carry no synthetic-data marker of their own, and simulated development
// sales (`dev_simulated_sales`) are not payments and are not returned by any route this screen reads — so none
// is shown here, as a payment or otherwise.
import React, { useState } from 'react';
import { Link } from 'react-router';
import type { CommerceSession } from '../../../../api/commerce';
import type { PermissionsMineOut } from '../../../../api/governance';
import { FIN_PERMISSION, RECORD_TYPES, type FinancialAuthority } from '../../../../api/finance';
import { useFinancialAuthority, useFinancialRecords, useShopReceipts } from '../../../../hooks/useFinance';
import { formatWhen, roleLabel } from '../team/teamText';
import { LoadMore } from '../../ops/OpsRefusal';
import { shopOpsPath } from '../../ops/opsPaths';
import { formatMoney, permits } from '../../ops/opsText';
import RadarLoader from '../../../ui/RadarLoader';
import '../../receipts/receipt.css';
import { TAX_NOTICE } from '../../../../api/receipts';
import { denialReason, financialStateLabel, outcomeWord, payMethodLabel, permissionLabel, recordTypeLabel } from './financeText';
import { AuthorityPolicy, DeliveryState, FinanceRefusal, RecordsTable, ShopReceiptView } from './FinanceParts';
import DelegationsPanel from './DelegationsPanel';

interface ShopMoneyPanelProps {
  session: CommerceSession;
  shopId: string;
  mine: PermissionsMineOut;
  me: string | null;
}

/** What the caller may do with money in this shop right now — every financial permission, as answered. */
const AuthorityTable: React.FC<{ authority: FinancialAuthority }> = ({ authority }) => (
  <div className="team__table-wrap">
    <table className="team__table" data-testid="finance-authority-table">
      <caption className="team__sr">What the service allows you to do with money in this shop right now</caption>
      <thead><tr><th scope="col">Action</th><th scope="col">For you now</th><th scope="col">Why</th></tr></thead>
      <tbody>
        {Object.keys(authority.permissions).sort().map((k) => {
          const outcome = authority.permissions[k];
          return (
            <tr key={k} data-testid="finance-authority-row" data-permission={k} data-outcome={outcome}>
              <th scope="row">{permissionLabel(k)}<span className="team__sub"><code className="team__id">{k}</code></span></th>
              <td>{outcomeWord(outcome)}</td>
              <td>{outcome === 'denied' ? denialReason(authority, k) : outcome === 'approval_required' ? 'somebody else must approve each attempt' : '—'}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  </div>
);

const Records: React.FC<ShopMoneyPanelProps> = ({ session, shopId, mine, me }) => {
  const canRead = permits(mine, FIN_PERMISSION.statementRead);
  const [type, setType] = useState('');
  const records = useFinancialRecords(session, shopId, type || undefined, canRead);
  const rows = records.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section className="team__panel" aria-labelledby="finance-records-h" data-testid="finance-records-panel">
      <div className="team__panel-head">
        <h2 id="finance-records-h">Financial records</h2>
        {canRead && (
          <label className="team__filter">
            Kind
            <select value={type} onChange={(e) => setType(e.target.value)} data-testid="finance-records-type">
              <option value="">Any</option>
              {RECORD_TYPES.map((t) => <option key={t} value={t}>{recordTypeLabel(t)}</option>)}
            </select>
          </label>
        )}
      </div>
      {!canRead ? (
        <p className="team__refusal" role="alert" data-testid="finance-records-denied" data-permission={FIN_PERMISSION.statementRead}>
          The service reports that your role here ({roleLabel(mine.role)}) does not include reading the shop’s financial
          records — it gives them to the Owner, read-only. Nothing was requested.
        </p>
      ) : (
        <>
          <p className="team__note">
            Read-only. A financial record is never edited or deleted: a refund, a reversal or a correction is a new record
            linked to the one it refers to.
          </p>
          {records.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the financial records…</p>}
          {records.isError && <FinanceRefusal error={records.error} lead="Couldn’t load the financial records." />}
          {records.data && rows.length === 0 && (
            <p className="team__state" role="status" data-testid="finance-records-empty">
              {type ? `No “${recordTypeLabel(type)}” record exists for this shop.` : 'No financial record exists for this shop. No payment has been recorded.'}
            </p>
          )}
          {rows.length > 0 && <RecordsTable records={rows} me={me} showOrder caption="Financial records of this shop, newest first" />}
          <LoadMore query={records} what="records" />
        </>
      )}
    </section>
  );
};

const Receipts: React.FC<ShopMoneyPanelProps> = ({ session, shopId, mine, me }) => {
  const canRead = permits(mine, FIN_PERMISSION.receiptRead);
  const receipts = useShopReceipts(session, shopId, canRead);
  const [open, setOpen] = useState<string | null>(null);
  const rows = receipts.data?.pages.flatMap((p) => p.items) ?? [];
  const shown = rows.find((r) => r.id === open);
  return (
    <section className="team__panel" aria-labelledby="finance-receipts-h" data-testid="shop-receipts-panel">
      <div className="team__panel-head"><h2 id="finance-receipts-h">Receipts</h2></div>
      {!canRead ? (
        <p className="team__refusal" role="alert" data-testid="shop-receipts-denied" data-permission={FIN_PERMISSION.receiptRead}>
          The service reports that your role here ({roleLabel(mine.role)}) does not include reading the shop’s receipts — it
          gives them to the Owner. Nothing was requested.
        </p>
      ) : (
        <>
          <p className="team__note" data-testid="shop-receipts-tax-note">
            Every receipt is a customer receipt and states <strong>{TAX_NOTICE}</strong>. “Notice” is whether the customer was
            told about the receipt, per channel, as recorded.
          </p>
          {receipts.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the receipts…</p>}
          {receipts.isError && <FinanceRefusal error={receipts.error} lead="Couldn’t load the receipts." />}
          {receipts.data && rows.length === 0 && (
            <p className="team__state" role="status" data-testid="shop-receipts-empty">No receipt has been issued by this shop.</p>
          )}
          {rows.length > 0 && (
            <div className="team__table-wrap">
              <table className="team__table" data-testid="shop-receipts-table">
                <caption className="team__sr">Receipts issued by this shop, newest first</caption>
                <thead>
                  <tr>
                    <th scope="col">Issued</th><th scope="col">Total paid</th><th scope="col">How</th><th scope="col">Money state now</th>
                    <th scope="col">Notice to the customer</th><th scope="col"><span className="team__sr">Open</span></th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.id} data-testid="shop-receipt-row" data-receipt-id={r.id} aria-current={open === r.id ? 'true' : undefined}>
                      <td>{formatWhen(r.issued_at)}</td>
                      <td className="ops__num">{formatMoney(r.total_paid_cents, r.currency)}</td>
                      <td>{payMethodLabel(r.payment_method)}</td>
                      <td>{financialStateLabel(r.financial_state)}</td>
                      <td><DeliveryState receipt={r} /></td>
                      <td>
                        <button type="button" className="seller-btn seller-btn--ghost team__btn" onClick={() => setOpen(r.id)} data-testid="shop-receipt-open">
                          View<span className="team__sr"> the receipt issued {formatWhen(r.issued_at)}</span>
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <LoadMore query={receipts} what="receipts" />
          {shown && (
            <div className="team__detail" data-testid="shop-receipt-detail">
              <div className="team__panel-head">
                <h3>Receipt</h3>
                <button type="button" className="seller-btn seller-btn--tertiary team__btn" onClick={() => setOpen(null)}>Close</button>
              </div>
              <ShopReceiptView receipt={shown} me={me} />
            </div>
          )}
        </>
      )}
    </section>
  );
};

const ShopMoneyPanel: React.FC<ShopMoneyPanelProps> = (props) => {
  const { session, shopId } = props;
  const authority = useFinancialAuthority(session, shopId);

  return (
    <div data-testid="shop-money">
      <section className="team__panel" aria-labelledby="finance-authority-h" data-testid="finance-authority-panel">
        <div className="team__panel-head"><h2 id="finance-authority-h">Money in this shop</h2></div>
        {authority.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Asking the service what you may do with money here…</p>}
        {authority.isError && <FinanceRefusal error={authority.error} lead="The service did not say what you may do with money here." />}
        {authority.data && (
          <>
            <AuthorityPolicy authority={authority.data} />
            <AuthorityTable authority={authority.data} />
            <p className="team__note">
              A payment, a refund or a correction is recorded on the order itself:{' '}
              <Link to={shopOpsPath(shopId, 'orders')} data-testid="finance-to-orders">open the order on the Orders tab</Link>, then “Money”.
              No money moves through Weespas: cash is a record of what the shop received, and the payment rail is an inert stub.
            </p>
          </>
        )}
      </section>

      <Records {...props} />
      <Receipts {...props} />
      {authority.data && <DelegationsPanel {...props} authority={authority.data} />}
    </div>
  );
};

export default ShopMoneyPanel;
