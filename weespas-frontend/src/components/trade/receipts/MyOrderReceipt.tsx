// The receipt section of the customer's order page (/trade/orders/:orderId — where the in-app receipt notice
// links). Asked only once the order reports a money state (`financial_state` other than "none": an M9 order has no
// payment and therefore no receipt). A 404 is "no receipt", never an error: the backend does not say whether an
// order exists for somebody else.
import React from 'react';
import type { CommerceSession } from '../../../api/commerce';
import { useMyOrderReceipt } from '../../../hooks/useMyReceipts';
import { OpsRefusal } from '../ops/OpsRefusal';
import RadarLoader from '../../ui/RadarLoader';
import CustomerReceiptView from './CustomerReceiptView';
import './receipt.css';

export const MyOrderReceipt: React.FC<{ session: CommerceSession; orderId: string; financialState: string }> = ({ session, orderId, financialState }) => {
  const paidState = financialState !== 'none';
  const query = useMyOrderReceipt(session, orderId, paidState);
  if (!paidState) return null;
  return (
    <section className="team__panel" aria-labelledby="my-order-receipt-h" data-testid="my-order-receipt">
      <div className="team__panel-head"><h2 id="my-order-receipt-h">Receipt</h2></div>
      {query.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the receipt…</p>}
      {query.isError && <OpsRefusal error={query.error} lead="The receipt cannot be shown." />}
      {query.data === null && (
        <p className="team__state" role="status" data-testid="my-order-receipt-none">No receipt has been issued for this order.</p>
      )}
      {query.data && <CustomerReceiptView receipt={query.data} />}
    </section>
  );
};

export default MyOrderReceipt;
