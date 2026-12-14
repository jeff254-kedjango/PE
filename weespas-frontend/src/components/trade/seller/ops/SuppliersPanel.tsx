// SuppliersPanel — the suppliers of a BUSINESS and what each charges (shop-operations.md §7.6). Private,
// business-level records: the backend serves them only to the Owner and to members whose membership is
// business-wide, and they appear in no public or customer response. Shown only on this member screen.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import { useInventory, useSupplier, useSupplierChange, useSuppliers } from '../../../../hooks/useShopOperations';
import { useServerForm } from '../../../../hooks/useServerForm';
import { majorToCents, type CommerceSession } from '../../../../api/commerce';
import type { ShopRef } from '../../../../api/governance';
import type { SupplierCreate, SupplierOut } from '../../../../api/shopOperations';
import { formatWhen } from '../team/teamText';
import OpsField from '../../ops/OpsField';
import { OpsRefusal } from '../../ops/OpsRefusal';
import ConfirmAction from '../../ops/ConfirmAction';
import { formatMoney, unitKey, unitName } from '../../ops/opsText';
import RadarLoader from '../../../ui/RadarLoader';

interface SuppliersPanelProps {
  session: CommerceSession;
  businessId: string;
  /** The shops of the business the backend lists for the caller — where a priced item is picked from. */
  shops: ShopRef[];
}

const emptySupplier = { name: '', contact_name: '', phone: '', email: '', notes: '' };
const emptyPrice = { shop: '', unit: '', cost: '', note: '' };
const FIELDS: [keyof typeof emptySupplier, string, number][] = [
  ['name', 'Name', 160], ['contact_name', 'Contact person', 160], ['phone', 'Phone', 40], ['email', 'Email', 255],
];

const fieldsOf = (s: SupplierOut) => ({
  name: s.name, contact_name: s.contact_name ?? '', phone: s.phone ?? '', email: s.email ?? '', notes: s.notes ?? '',
});

const SupplierDetail: React.FC<SuppliersPanelProps & { supplierId: string; onClose: () => void }> = ({ session, businessId, shops, supplierId, onClose }) => {
  const { toast } = useToast();
  const query = useSupplier(session, businessId, supplierId);
  const change = useSupplierChange(session, businessId);
  const [price, setPrice] = useState(emptyPrice);
  const [localError, setLocalError] = useState<string | null>(null);
  const units = useInventory(session, price.shop || null, false);
  // The details form starts from what the server holds, follows it while untouched and is never wiped while
  // it is being edited (hooks/useServerForm.ts).
  const supplier = query.data;
  const [edit, setEdit, acceptEdit] = useServerForm(supplier ? fieldsOf(supplier) : undefined);

  // `edit` is filled one render after the answer arrives: until then this is still loading — a refusal is
  // shown only when the backend gave one.
  if (query.isLoading || (supplier && !edit)) return <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the supplier…</p>;
  if (query.isError || !supplier || !edit) return <OpsRefusal error={query.error} lead="Couldn’t load the supplier." />;

  const busy = change.isPending;
  const unitRows = units.data?.pages.flatMap((p) => p.items) ?? [];

  const submitEdit = (e: React.FormEvent) => {
    e.preventDefault();
    const before = fieldsOf(supplier);
    const body: Record<string, string | null> = {};
    for (const k of Object.keys(edit) as (keyof typeof edit)[]) {
      if (edit[k] !== before[k]) body[k] = k === 'name' ? edit[k] : edit[k].trim() || null;
    }
    if (Object.keys(body).length === 0) return;
    change.mutate({ kind: 'update', supplierId, body }, {
      onSuccess: (answer) => { toast.success('Supplier saved.'); if (answer) acceptEdit(fieldsOf(answer)); },
    });
  };
  const submitPrice = (e: React.FormEvent) => {
    e.preventDefault();
    const [listingId, variantId] = price.unit.split('|');
    const cents = majorToCents(price.cost);
    if (!listingId || cents === null) { setLocalError('Choose the item and enter the cost as a number.'); return; }
    setLocalError(null);
    change.mutate(
      { kind: 'price', supplierId, body: { listing_id: listingId, variant_id: variantId || null, cost_cents: cents, ...(price.note.trim() ? { note: price.note.trim() } : {}) } },
      { onSuccess: () => { toast.success('Supplier price saved.'); setPrice({ ...emptyPrice, shop: price.shop }); } },
    );
  };

  return (
    <div className="team__detail" data-testid="supplier-detail">
      <div className="team__panel-head">
        <h3>{supplier.name} {!supplier.is_active && <span className="ops__badge">Inactive</span>}</h3>
        <button type="button" className="seller-btn seller-btn--tertiary team__btn" onClick={onClose}>Close</button>
      </div>
      <form className="ops__form" onSubmit={submitEdit} aria-label="Supplier details" data-testid="supplier-edit-form">
        <div className="ops__row">
          {FIELDS.map(([k, label, max]) => (
            <OpsField key={k} id={`supplier-edit-${k}`} label={label} maxLength={max} required={k === 'name'} value={edit[k]} disabled={busy}
                      onChange={(v) => setEdit({ ...edit, [k]: v })} />
          ))}
        </div>
        <div className="seller-field">
          <label htmlFor="supplier-edit-notes">Notes</label>
          <textarea id="supplier-edit-notes" className="seller-field__textarea" maxLength={1000} value={edit.notes} disabled={busy}
                    onChange={(e) => setEdit({ ...edit, notes: e.target.value })} />
        </div>
        <div className="ops__actions">
          <button type="submit" className="seller-btn seller-btn--primary" disabled={busy} data-testid="supplier-save">Save</button>
          <button type="button" className="seller-btn seller-btn--ghost" disabled={busy} data-testid="supplier-toggle-active"
                  onClick={() => change.mutate({ kind: 'update', supplierId, body: { is_active: !supplier.is_active } },
                    { onSuccess: () => toast.success(supplier.is_active ? 'Supplier marked inactive.' : 'Supplier marked active.') })}>
            {supplier.is_active ? 'Mark inactive' : 'Mark active'}
          </button>
        </div>
      </form>

      <h4>Prices</h4>
      {(supplier.prices ?? []).length === 0 ? (
        <p className="team__state" role="status" data-testid="supplier-prices-empty">No price is recorded for this supplier.</p>
      ) : (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="supplier-prices">
            <caption className="team__sr">What this supplier charges, per item or variant</caption>
            <thead><tr><th scope="col">Item</th><th scope="col">Cost</th><th scope="col">Note</th><th scope="col">Updated</th><th scope="col"><span className="team__sr">Actions</span></th></tr></thead>
            <tbody>
              {(supplier.prices ?? []).map((p) => {
                const unit = unitRows.find((u) => unitKey(u) === unitKey(p));
                return (
                  <tr key={p.id} data-testid="supplier-price-row">
                    <th scope="row">{unit ? unitName(unit) : <code className="team__id">{p.variant_id ?? p.listing_id}</code>}</th>
                    <td className="ops__num">{formatMoney(p.cost_cents, p.currency)}</td>
                    <td>{p.note ?? '—'}</td>
                    <td>{formatWhen(p.updated_at)}</td>
                    <td>
                      <ConfirmAction compact disabled={busy} testId="supplier-price-remove" prompt="Remove this price?" confirmLabel="Remove"
                                     onConfirm={() => change.mutate({ kind: 'price-remove', supplierId, priceId: p.id }, { onSuccess: () => toast.success('Price removed.') })}>
                        Remove<span className="team__sr"> this price</span>
                      </ConfirmAction>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <form className="ops__form" onSubmit={submitPrice} aria-label="Set a supplier price" data-testid="supplier-price-form">
        <h4>Set the price of an item</h4>
        <div className="ops__row">
          <div className="seller-field">
            <label htmlFor="supplier-price-shop">Shop</label>
            <select id="supplier-price-shop" required value={price.shop} disabled={busy} onChange={(e) => setPrice({ ...price, shop: e.target.value, unit: '' })}>
              <option value="">Choose…</option>
              {shops.map((s) => <option key={s.shop_id} value={s.shop_id}>{s.name}</option>)}
            </select>
          </div>
          <div className="seller-field">
            <label htmlFor="supplier-price-unit">Item</label>
            <select id="supplier-price-unit" required value={price.unit} disabled={busy || !price.shop} onChange={(e) => setPrice({ ...price, unit: e.target.value })}>
              <option value="">{price.shop ? 'Choose…' : 'Choose the shop first'}</option>
              {unitRows.map((u) => <option key={unitKey(u)} value={unitKey(u)}>{unitName(u)}</option>)}
            </select>
          </div>
          <OpsField id="supplier-price-cost" label="Cost (KES)" type="number" min={0} step="0.01" required narrow value={price.cost} disabled={busy}
                    onChange={(v) => setPrice({ ...price, cost: v })} />
          <OpsField id="supplier-price-note" label="Note" hint="optional" maxLength={200} value={price.note} disabled={busy}
                    onChange={(v) => setPrice({ ...price, note: v })} />
        </div>
        {price.shop && units.isError && <OpsRefusal error={units.error} lead="Couldn’t load that shop’s items." />}
        <div className="ops__actions">
          <button type="submit" className="seller-btn seller-btn--primary" disabled={busy} data-testid="supplier-price-save">Save price</button>
        </div>
      </form>
      {change.isError && <OpsRefusal error={change.error} lead="Nothing was changed." />}
      {localError && <p className="team__refusal" role="alert">{localError}</p>}
    </div>
  );
};

const SuppliersPanel: React.FC<SuppliersPanelProps> = ({ session, businessId, shops }) => {
  const { toast } = useToast();
  const [includeInactive, setIncludeInactive] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [form, setForm] = useState(emptySupplier);
  const list = useSuppliers(session, businessId, includeInactive);
  const create = useSupplierChange(session, businessId);

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const body: SupplierCreate = { name: form.name };
    for (const k of ['contact_name', 'phone', 'email', 'notes'] as const) if (form[k].trim()) body[k] = form[k].trim();
    create.mutate({ kind: 'create', body }, { onSuccess: () => { toast.success('Supplier added.'); setForm(emptySupplier); } });
  };

  return (
    <section className="team__panel" aria-labelledby="ops-suppliers-h" data-testid="suppliers-panel">
      <div className="team__panel-head">
        <h2 id="ops-suppliers-h">Suppliers</h2>
        <label className="seller-toggle">
          <input type="checkbox" checked={includeInactive} onChange={(e) => setIncludeInactive(e.target.checked)} data-testid="suppliers-include-inactive" />
          Include inactive
        </label>
      </div>
      <p className="team__note">Private to this business: suppliers, their contacts and their prices are never shown to customers.</p>

      {list.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the suppliers…</p>}
      {list.isError && <OpsRefusal error={list.error} lead="Couldn’t load the suppliers." />}
      {list.data && list.data.suppliers.length === 0 && (
        <p className="team__state" role="status" data-testid="suppliers-empty">This business has no suppliers yet.</p>
      )}
      {list.data && list.data.suppliers.length > 0 && (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="suppliers-table">
            <caption className="team__sr">Suppliers of this business</caption>
            <thead><tr><th scope="col">Supplier</th><th scope="col">Contact</th><th scope="col">State</th><th scope="col"><span className="team__sr">Actions</span></th></tr></thead>
            <tbody>
              {list.data.suppliers.map((s) => (
                <tr key={s.id} data-testid="supplier-row" aria-current={open === s.id ? 'true' : undefined}>
                  <th scope="row">{s.name}<span className="team__sub">{s.notes ?? ''}</span></th>
                  <td>{[s.contact_name, s.phone, s.email].filter(Boolean).join(' · ') || '—'}</td>
                  <td>{s.is_active ? 'Active' : 'Inactive'}</td>
                  <td>
                    <button type="button" className="seller-btn seller-btn--ghost team__btn" onClick={() => setOpen(s.id)} data-testid="supplier-open">
                      Open<span className="team__sr"> {s.name}</span>
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {open && <SupplierDetail key={open} session={session} businessId={businessId} shops={shops} supplierId={open} onClose={() => setOpen(null)} />}

      {!list.isError && (
        <form className="ops__form" onSubmit={submit} aria-labelledby="ops-supplier-new-h" data-testid="supplier-form">
          <h3 id="ops-supplier-new-h">Add a supplier</h3>
          <div className="ops__row">
            {FIELDS.map(([k, label, max]) => (
              <OpsField key={k} id={`supplier-${k}`} label={label} hint={k === 'name' ? undefined : 'optional'} maxLength={max} required={k === 'name'}
                        value={form[k]} disabled={create.isPending} onChange={(v) => setForm({ ...form, [k]: v })} />
            ))}
          </div>
          <div className="seller-field">
            <label htmlFor="supplier-notes">Notes <span className="seller-field__hint">(optional)</span></label>
            <textarea id="supplier-notes" className="seller-field__textarea" maxLength={1000} value={form.notes} disabled={create.isPending}
                      onChange={(e) => setForm({ ...form, notes: e.target.value })} />
          </div>
          <div className="ops__actions">
            <button type="submit" className="seller-btn seller-btn--primary" disabled={create.isPending} data-testid="supplier-create">Add supplier</button>
          </div>
          {create.isError && <OpsRefusal error={create.error} lead="Not added." />}
        </form>
      )}
    </section>
  );
};

export default SuppliersPanel;
