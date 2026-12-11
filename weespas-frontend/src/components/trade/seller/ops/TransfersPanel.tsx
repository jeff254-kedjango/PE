// TransfersPanel — moving stock between branches of ONE business (shop-operations.md §7.5).
//
// The destination is chosen from the other shops of the SAME business that the backend lists for the
// caller (GET /me/memberships) — nothing else can be named here, and the backend refuses a destination in
// another business whatever a client sends. Each transfer is shown with the ledger rows the answer carries:
// `transfer_out` in the source and `transfer_in` in the destination, linked by the transfer's id (only the
// rows of shops the caller may read are returned). The request carries an Idempotency-Key.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import { useCreateTransfer, useIdempotencyKey, useInventory, useTransfers } from '../../../../hooks/useShopOperations';
import type { CommerceSession } from '../../../../api/commerce';
import type { PermissionsMineOut, ShopRef } from '../../../../api/governance';
import { OPS_PERMISSION, type TransferOut } from '../../../../api/shopOperations';
import PersonId from '../team/PersonId';
import { formatWhen } from '../team/teamText';
import OpsField from '../../ops/OpsField';
import { LoadMore, NotAllowed, OpsRefusal } from '../../ops/OpsRefusal';
import { actorLabel, ledgerReasonLabel, permits, unitKey, unitName } from '../../ops/opsText';
import RadarLoader from '../../../ui/RadarLoader';

interface TransfersPanelProps {
  session: CommerceSession;
  shopId: string;
  mine: PermissionsMineOut;
  me?: string | null;
  /** Every shop of this business the backend lists for the caller (this one included). */
  shops: ShopRef[];
}

const empty = { from: '', toShop: '', to: '', quantity: '', note: '' };

const TransfersPanel: React.FC<TransfersPanelProps> = ({ session, shopId, mine, me, shops }) => {
  const { toast } = useToast();
  const canRead = permits(mine, OPS_PERMISSION.stockRead);
  const canTransfer = permits(mine, OPS_PERMISSION.transferManage);
  const [form, setForm] = useState(empty);
  const transfers = useTransfers(session, shopId, canRead);
  const source = useInventory(session, shopId, false, canRead && canTransfer);
  const destination = useInventory(session, form.toShop || null, false, canTransfer);
  const create = useCreateTransfer(session, shopId);
  const idem = useIdempotencyKey();

  if (!canRead) return <NotAllowed mine={mine} what="seeing stock transfers" permission={OPS_PERMISSION.stockRead} />;

  const others = shops.filter((s) => s.shop_id !== shopId);
  const shopName = (id: string) => shops.find((s) => s.shop_id === id)?.name ?? `Shop ${id}`;
  const rows = transfers.data?.pages.flatMap((p) => p.transfers) ?? [];
  const sourceUnits = source.data?.pages.flatMap((p) => p.items) ?? [];
  const destinationUnits = destination.data?.pages.flatMap((p) => p.items) ?? [];
  const edit = (patch: Partial<typeof empty>) => { idem.settle(); create.reset(); setForm({ ...form, ...patch }); };

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const [fromListing, fromVariant] = form.from.split('|');
    const [toListing, toVariant] = form.to.split('|');
    if (!fromListing || !toListing || !form.toShop) return;
    create.mutate(
      {
        body: {
          from: { listing_id: fromListing, variant_id: fromVariant || null },
          to: { shop_id: form.toShop, listing_id: toListing, variant_id: toVariant || null },
          quantity: Number(form.quantity),
          ...(form.note.trim() ? { note: form.note.trim() } : {}),
        },
        idempotencyKey: idem.current(),
      },
      {
        onSuccess: (answer) => {
          idem.settle();
          toast.success(answer.replayed ? 'Already transferred — nothing was moved twice.' : 'Transferred.');
          setForm(empty);
        },
        onError: (error) => idem.settle(error),
      },
    );
  };

  const direction = (t: TransferOut) => (t.from_shop_id === shopId ? 'out' : 'in');

  return (
    <section className="team__panel" aria-labelledby="ops-transfers-h" data-testid="transfers-panel">
      <div className="team__panel-head"><h2 id="ops-transfers-h">Transfers between branches</h2></div>

      {canTransfer ? (
        others.length === 0 ? (
          <p className="team__state" role="status" data-testid="transfer-no-destination">
            The service lists no other shop of this business for you, so there is nowhere to transfer to.
          </p>
        ) : (
          <form className="ops__form" onSubmit={submit} aria-labelledby="ops-transfer-new-h" data-testid="transfer-form">
            <h3 id="ops-transfer-new-h">Transfer stock out of this branch</h3>
            <div className="ops__row">
              <div className="seller-field">
                <label htmlFor="transfer-from">Item here</label>
                <select id="transfer-from" required value={form.from} disabled={create.isPending} onChange={(e) => edit({ from: e.target.value })}>
                  <option value="">Choose…</option>
                  {sourceUnits.map((u) => <option key={unitKey(u)} value={unitKey(u)}>{unitName(u)} ({u.stock_qty} in stock)</option>)}
                </select>
              </div>
              <div className="seller-field">
                <label htmlFor="transfer-shop">To branch <span className="seller-field__hint">(same business)</span></label>
                <select id="transfer-shop" required value={form.toShop} disabled={create.isPending} onChange={(e) => edit({ toShop: e.target.value, to: '' })}>
                  <option value="">Choose…</option>
                  {others.map((s) => <option key={s.shop_id} value={s.shop_id}>{s.name}</option>)}
                </select>
              </div>
              <div className="seller-field">
                <label htmlFor="transfer-to">Item there</label>
                <select id="transfer-to" required value={form.to} disabled={create.isPending || !form.toShop || destination.isLoading}
                        onChange={(e) => edit({ to: e.target.value })}>
                  <option value="">{!form.toShop ? 'Choose the branch first' : destination.isLoading ? 'Loading…' : 'Choose…'}</option>
                  {destinationUnits.map((u) => <option key={unitKey(u)} value={unitKey(u)}>{unitName(u)}</option>)}
                </select>
              </div>
              <OpsField id="transfer-quantity" label="Quantity" type="number" min={1} step={1} required narrow value={form.quantity}
                        disabled={create.isPending} onChange={(v) => edit({ quantity: v })} />
              <OpsField id="transfer-note" label="Note" hint="optional" maxLength={300} value={form.note} disabled={create.isPending}
                        onChange={(v) => edit({ note: v })} />
            </div>
            {form.toShop && destination.isError && <OpsRefusal error={destination.error} lead="Couldn’t load the destination’s items." />}
            {form.toShop && destination.data && destinationUnits.length === 0 && (
              <p className="team__note" data-testid="transfer-destination-empty">
                That branch has no catalogue item to receive the stock. Create the item there first.
              </p>
            )}
            <div className="ops__actions">
              <button type="submit" className="seller-btn seller-btn--primary" disabled={create.isPending} data-testid="transfer-submit">
                {create.isPending ? 'Transferring…' : 'Transfer'}
              </button>
            </div>
            {create.isError && <OpsRefusal error={create.error} lead="Nothing was moved." />}
          </form>
        )
      ) : (
        <NotAllowed mine={mine} what="transferring stock" permission={OPS_PERMISSION.transferManage} />
      )}

      {transfers.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the transfers…</p>}
      {transfers.isError && <OpsRefusal error={transfers.error} lead="Couldn’t load the transfers." />}
      {transfers.data && rows.length === 0 && (
        <p className="team__state" role="status" data-testid="transfers-empty">No stock has been transferred into or out of this branch.</p>
      )}
      {rows.length > 0 && (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="transfers-table">
            <caption className="team__sr">Transfers into and out of this branch, newest first, with their ledger rows</caption>
            <thead>
              <tr>
                <th scope="col">When</th><th scope="col">From → to</th><th scope="col">Quantity</th><th scope="col">By</th>
                <th scope="col">Ledger rows</th><th scope="col">Note</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((t) => (
                <tr key={t.id} data-testid="transfer-row" data-transfer-id={t.id} data-direction={direction(t)}>
                  <td>{formatWhen(t.created_at)}</td>
                  <td>{shopName(t.from_shop_id)} → {shopName(t.to_shop_id)}</td>
                  <td className="ops__num">{t.quantity}</td>
                  <td>{actorLabel(t.actor_kind)}<span className="team__sub"><PersonId uuid={t.actor_user_uuid} me={me} /></span></td>
                  <td>
                    <ul className="ops__entries">
                      {t.entries.map((entry) => (
                        <li key={entry.id} data-testid="transfer-entry" data-reason={entry.reason} data-shop={entry.shop_id}
                            data-reference={entry.reference_id ?? ''}>
                          {ledgerReasonLabel(entry.reason)} · {shopName(entry.shop_id)} · {entry.delta > 0 ? `+${entry.delta}` : entry.delta}
                          {' '}→ balance {entry.balance_after}
                        </li>
                      ))}
                    </ul>
                  </td>
                  <td>{t.note ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <LoadMore query={transfers} what="transfers" />
    </section>
  );
};

export default TransfersPanel;
