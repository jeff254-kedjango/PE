// InventoryPanel — one branch's stock and its ledger (shop-operations.md §7.2–7.4). MEMBER DATA ONLY: the
// quantities, thresholds, SKUs and ledger rows on this screen come from the member routes
// (/shops/{id}/inventory…) and are shown nowhere else.
//
// Every change of stock is a ledger entry written by the server: this screen sends an adjustment (a change
// by N, or a counted figure for a stock take / correction) with a reason, and shows the entry and the
// balance the answer carries. The ledger is append-only — a mistake is corrected by another entry.
// An adjustment carries an Idempotency-Key: a retry after a lost answer cannot write twice.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import { useAdjustInventory, useIdempotencyKey, useInventory, useLedger } from '../../../../hooks/useShopOperations';
import type { CommerceSession } from '../../../../api/commerce';
import type { PermissionsMineOut } from '../../../../api/governance';
import {
  ADJUSTMENT_REASONS, OPS_PERMISSION, type AdjustmentIn, type AdjustmentReason, type InventoryRow, type LedgerEntry, type SupplierOut,
} from '../../../../api/shopOperations';
import PersonId from '../team/PersonId';
import { formatWhen } from '../team/teamText';
import OpsField from '../../ops/OpsField';
import { LoadMore, NotAllowed, OpsRefusal } from '../../ops/OpsRefusal';
import { actorLabel, catalogueStatusLabel, ledgerReasonLabel, permits, unitKey, unitName } from '../../ops/opsText';
import RadarLoader from '../../../ui/RadarLoader';

interface InventoryPanelProps {
  session: CommerceSession;
  shopId: string;
  mine: PermissionsMineOut;
  me?: string | null;
  /** The business's suppliers, when the caller was allowed to list them — an optional field of "Received" /
   *  "Returned to supplier". */
  suppliers?: SupplierOut[];
}

const LEDGER_REASONS = [
  'opening_balance', 'received', 'returned_to_supplier', 'damaged', 'lost', 'found', 'correction', 'stock_take',
  'manual_adjustment', 'bulk_update', 'variant_conversion', 'transfer_out', 'transfer_in', 'sale', 'sale_reversal', 'order_cancelled',
];
const empty = { unit: '', mode: 'delta' as 'delta' | 'set', amount: '', reason: 'received' as AdjustmentReason, note: '', supplier: '' };

export const LedgerTable: React.FC<{ entries: LedgerEntry[]; units: InventoryRow[]; me?: string | null }> = ({ entries, units, me }) => (
  <div className="team__table-wrap">
    <table className="team__table" data-testid="ledger-table">
      <caption className="team__sr">Stock ledger, newest first: every change with its reason, the person and the time</caption>
      <thead>
        <tr>
          <th scope="col">When</th><th scope="col">Item</th><th scope="col">Change</th><th scope="col">Balance after</th>
          <th scope="col">Reason</th><th scope="col">By</th><th scope="col">Reference</th><th scope="col">Note</th>
        </tr>
      </thead>
      <tbody>
        {entries.map((entry) => {
          const unit = units.find((u) => unitKey(u) === unitKey(entry));
          return (
            <tr key={entry.id} data-testid="ledger-row" data-reason={entry.reason} data-entry-id={entry.id}>
              <td>{formatWhen(entry.created_at)}</td>
              <td>{unit ? unitName(unit) : <code className="team__id">{entry.variant_id ?? entry.listing_id}</code>}</td>
              <td className="ops__num ops__delta" data-sign={entry.delta < 0 ? '-' : '+'} data-testid="ledger-delta">
                {entry.delta > 0 ? `+${entry.delta}` : entry.delta}
              </td>
              <td className="ops__num" data-testid="ledger-balance">{entry.balance_after}</td>
              <td>{ledgerReasonLabel(entry.reason)}</td>
              <td data-testid="ledger-actor">
                {actorLabel(entry.actor_kind)}
                <span className="team__sub"><PersonId uuid={entry.actor_user_uuid} me={me} /></span>
              </td>
              <td>{entry.reference_type ? <>{entry.reference_type} <code className="team__id">{entry.reference_id}</code></> : '—'}</td>
              <td>{entry.note ?? '—'}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  </div>
);

const InventoryPanel: React.FC<InventoryPanelProps> = ({ session, shopId, mine, me, suppliers }) => {
  const { toast } = useToast();
  const canRead = permits(mine, OPS_PERMISSION.stockRead);
  const canAdjust = permits(mine, OPS_PERMISSION.stockAdjust);
  const [low, setLow] = useState(false);
  const [reason, setReason] = useState('');
  const [onlyUnit, setOnlyUnit] = useState('');
  const [form, setForm] = useState(empty);
  const stock = useInventory(session, shopId, low, canRead);
  const all = useInventory(session, shopId, false, canRead);     // names for the ledger and the form
  const [listingId, variantId] = onlyUnit.split('|');
  const ledger = useLedger(session, shopId, { listing_id: listingId || undefined, variant_id: variantId || undefined, reason: reason || undefined }, canRead);
  const adjust = useAdjustInventory(session, shopId);
  const idem = useIdempotencyKey();

  if (!canRead) return <NotAllowed mine={mine} what="seeing stock levels or the stock ledger" permission={OPS_PERMISSION.stockRead} />;

  const rows = stock.data?.pages.flatMap((p) => p.items) ?? [];
  const units = all.data?.pages.flatMap((p) => p.items) ?? [];
  const entries = ledger.data?.pages.flatMap((p) => p.entries) ?? [];
  const withSupplier = form.reason === 'received' || form.reason === 'returned_to_supplier';
  const setTo = form.mode === 'set';
  const reasons = setTo ? ADJUSTMENT_REASONS.filter((r) => r === 'stock_take' || r === 'correction') : ADJUSTMENT_REASONS;

  // A change of what is being asked is a new action: it gets a new key. A retry of the same form does not.
  const edit = (patch: Partial<typeof empty>) => { idem.settle(); adjust.reset(); setForm({ ...form, ...patch }); };

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const [lid, vid] = form.unit.split('|');
    if (!lid || form.amount.trim() === '') return;
    const body: AdjustmentIn = {
      listing_id: lid, variant_id: vid || null, reason: form.reason,
      ...(setTo ? { set_to: Number(form.amount) } : { delta: Number(form.amount) }),
      ...(form.note.trim() ? { note: form.note.trim() } : {}),
      ...(withSupplier && form.supplier ? { supplier_id: form.supplier } : {}),
    };
    adjust.mutate({ body, idempotencyKey: idem.current() }, {
      onSuccess: (answer) => {
        idem.settle();
        toast.success(answer.replayed
          ? `Already recorded — nothing was written twice. Stock: ${answer.result.stock_qty}.`
          : `Recorded. Stock is now ${answer.result.stock_qty}.`);
        setForm({ ...empty, unit: form.unit });
      },
      onError: (error) => idem.settle(error),
    });
  };

  return (
    <section className="team__panel" aria-labelledby="ops-stock-h" data-testid="inventory-panel">
      <div className="team__panel-head">
        <h2 id="ops-stock-h">Stock</h2>
        <label className="seller-toggle">
          <input type="checkbox" checked={low} onChange={(e) => setLow(e.target.checked)} data-testid="inventory-low" />
          Only low or out of stock
        </label>
      </div>

      {stock.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the stock…</p>}
      {stock.isError && <OpsRefusal error={stock.error} lead="Couldn’t load the stock." />}
      {stock.data && rows.length === 0 && (
        <p className="team__state" role="status" data-testid="inventory-empty">
          {low ? 'Nothing is low or out of stock.' : 'This branch holds no stock yet: it has no items.'}
        </p>
      )}
      {rows.length > 0 && (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="inventory-table">
            <caption className="team__sr">Stock of this branch, one row per item or variant</caption>
            <thead>
              <tr><th scope="col">Item</th><th scope="col">SKU</th><th scope="col">Catalogue</th><th scope="col">In stock</th><th scope="col">Level</th></tr>
            </thead>
            <tbody>
              {rows.map((u) => (
                <tr key={unitKey(u)} data-testid="inventory-row" data-unit={unitKey(u)}>
                  <th scope="row">{unitName(u)}</th>
                  <td>{u.sku ?? '—'}</td>
                  <td>{catalogueStatusLabel(u.status)}</td>
                  <td className="ops__num" data-testid="inventory-qty">{u.stock_qty}</td>
                  <td>
                    {u.is_out_of_stock ? <span className="ops__badge" data-tone="warn">Out of stock</span>
                      : u.is_low_stock ? <span className="ops__badge" data-tone="warn">Low (threshold {u.low_stock_threshold})</span>
                        : <span className="ops__badge" data-tone="good">OK</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <LoadMore query={stock} what="rows" />

      {canAdjust ? (
        <form className="ops__form" onSubmit={submit} aria-labelledby="ops-adjust-h" data-testid="adjust-form">
          <h3 id="ops-adjust-h">Record a stock change</h3>
          <div className="ops__row">
            <div className="seller-field">
              <label htmlFor="adjust-unit">Item</label>
              <select id="adjust-unit" required value={form.unit} disabled={adjust.isPending} onChange={(e) => edit({ unit: e.target.value })}>
                <option value="">Choose…</option>
                {units.map((u) => <option key={unitKey(u)} value={unitKey(u)}>{unitName(u)}</option>)}
              </select>
            </div>
            <div className="seller-field">
              <label htmlFor="adjust-reason">Reason</label>
              <select id="adjust-reason" value={form.reason} disabled={adjust.isPending} onChange={(e) => edit({ reason: e.target.value as AdjustmentReason })}>
                {reasons.map((r) => <option key={r} value={r}>{ledgerReasonLabel(r)}</option>)}
              </select>
            </div>
            <div className="seller-field seller-field--narrow">
              <label htmlFor="adjust-mode">Record as</label>
              <select id="adjust-mode" value={form.mode} disabled={adjust.isPending} onChange={(e) => {
                        const mode = e.target.value as 'delta' | 'set';
                        // A counted figure is a stock take or a correction (the backend accepts no other reason for it).
                        const keep = mode === 'delta' || form.reason === 'stock_take' || form.reason === 'correction';
                        edit({ mode, ...(keep ? {} : { reason: 'stock_take' as AdjustmentReason }) });
                      }}>
                <option value="delta">A change (+ / −)</option><option value="set">A counted figure</option>
              </select>
            </div>
            <OpsField id="adjust-amount" label={setTo ? 'Counted in stock' : 'Change by'} hint={setTo ? 'stock take / correction' : 'negative takes stock out'}
                      type="number" step={1} min={setTo ? 0 : undefined} required narrow value={form.amount} disabled={adjust.isPending}
                      onChange={(v) => edit({ amount: v })} />
            {withSupplier && suppliers && suppliers.length > 0 && (
              <div className="seller-field">
                <label htmlFor="adjust-supplier">Supplier <span className="seller-field__hint">(optional)</span></label>
                <select id="adjust-supplier" value={form.supplier} disabled={adjust.isPending} onChange={(e) => edit({ supplier: e.target.value })}>
                  <option value="">Not stated</option>
                  {suppliers.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
                </select>
              </div>
            )}
            <OpsField id="adjust-note" label="Note" hint="optional" maxLength={300} value={form.note} disabled={adjust.isPending}
                      onChange={(v) => edit({ note: v })} />
          </div>
          <div className="ops__actions">
            <button type="submit" className="seller-btn seller-btn--primary" disabled={adjust.isPending} data-testid="adjust-submit">
              {adjust.isPending ? 'Recording…' : 'Record'}
            </button>
          </div>
          {adjust.isError && <OpsRefusal error={adjust.error} lead="Not recorded." />}
        </form>
      ) : (
        <NotAllowed mine={mine} what="adjusting stock" permission={OPS_PERMISSION.stockAdjust} />
      )}

      <div className="team__panel-head">
        <h3 id="ops-ledger-h">Ledger</h3>
        <div className="team__filters">
          <label className="team__filter">
            Item
            <select value={onlyUnit} onChange={(e) => setOnlyUnit(e.target.value)} data-testid="ledger-unit">
              <option value="">All</option>
              {units.map((u) => <option key={unitKey(u)} value={unitKey(u)}>{unitName(u)}</option>)}
            </select>
          </label>
          <label className="team__filter">
            Reason
            <select value={reason} onChange={(e) => setReason(e.target.value)} data-testid="ledger-reason">
              <option value="">Any</option>
              {LEDGER_REASONS.map((r) => <option key={r} value={r}>{ledgerReasonLabel(r)}</option>)}
            </select>
          </label>
        </div>
      </div>
      {ledger.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the ledger…</p>}
      {ledger.isError && <OpsRefusal error={ledger.error} lead="Couldn’t load the ledger." />}
      {ledger.data && entries.length === 0 && <p className="team__state" role="status" data-testid="ledger-empty">No ledger entries match.</p>}
      {entries.length > 0 && <LedgerTable entries={entries} units={units} me={me} />}
      <LoadMore query={ledger} what="entries" />
    </section>
  );
};

export default InventoryPanel;
