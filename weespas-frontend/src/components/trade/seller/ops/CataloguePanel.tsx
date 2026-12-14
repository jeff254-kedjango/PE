// CataloguePanel — one branch's catalogue (shop-operations.md §5): its items in every status, a form that
// creates a DRAFT, and — for one opened item — its details, variants (each with its own price and stock),
// publishing and history.
//
// The state machine is the server's: this screen names an ACTION (publish / withdraw) and shows the status
// the answer carries. A draft or withdrawn item is in no public response — "Visible to customers" is the
// service's `is_public`, not a guess. Stock is never edited here (the Stock tab writes ledger entries).
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import {
  useCatalogue, useCatalogueCategories, useCatalogueChange, useCatalogueItem,
} from '../../../../hooks/useShopOperations';
import { useServerForm } from '../../../../hooks/useServerForm';
import { centsToMajor, majorToCents, type CommerceSession } from '../../../../api/commerce';
import type { PermissionsMineOut } from '../../../../api/governance';
import {
  CATALOGUE_STATUSES, OPS_PERMISSION,
  type CatalogueItem, type CatalogueItemPatch, type CatalogueStatus, type ItemKind, type ProductCategory, type VariantOut,
} from '../../../../api/shopOperations';
import PersonId from '../team/PersonId';
import { formatWhen, roleLabel } from '../team/teamText';
import OpsField from '../../ops/OpsField';
import { LoadMore, NotAllowed, OpsRefusal } from '../../ops/OpsRefusal';
import ConfirmAction from '../../ops/ConfirmAction';
import {
  catalogueStatusLabel, formatAttributes, formatMoney, historyEventLabel, parseAttributes, permits,
} from '../../ops/opsText';
import RadarLoader from '../../../ui/RadarLoader';

interface PanelProps {
  session: CommerceSession;
  shopId: string;
  mine: PermissionsMineOut;
  me?: string | null;
}

const emptyItem = {
  title: '', description: '', kind: 'product' as ItemKind, category: '', price: '', mode: 'fixed' as 'fixed' | 'bargain',
  stock: '0', threshold: '0',
};
const detailsOf = (item: CatalogueItem): typeof emptyItem => ({
  ...emptyItem, title: item.title, description: item.description ?? '', kind: item.item_kind,
  category: item.product_category ?? '', price: centsToMajor(item.price_cents), mode: item.pricing_mode,
  threshold: String(item.low_stock_threshold),
});
const variantCount = (n: number) => `${n} variant${n === 1 ? '' : 's'}`;
const emptyVariant = { name: '', attributes: '', sku: '', price: '', stock: '0' };

const CategorySelect: React.FC<{
  id: string; value: string; onChange: (v: string) => void; categories: ProductCategory[]; disabled?: boolean;
}> = ({ id, value, onChange, categories, disabled }) => (
  <div className="seller-field">
    <label htmlFor={id}>Category</label>
    <select id={id} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)}>
      <option value="">Not set</option>
      {categories.map((c) => <option key={c.slug} value={c.slug}>{c.name}</option>)}
      {value && !categories.some((c) => c.slug === value) && <option value={value}>{value}</option>}
    </select>
  </div>
);

const StatusBadge: React.FC<{ item: Pick<CatalogueItem, 'status'> }> = ({ item }) => (
  <span className="ops__badge" data-tone={item.status === 'published' ? 'good' : item.status === 'draft' ? 'warn' : undefined}
        data-testid="item-status" data-status={item.status}>
    {catalogueStatusLabel(item.status)}
  </span>
);

// ----------------------------- one item -----------------------------

const ItemDetail: React.FC<PanelProps & { listingId: string; categories: ProductCategory[]; onClose: () => void }> = ({
  session, shopId, mine, me, listingId, categories, onClose,
}) => {
  const { toast } = useToast();
  const query = useCatalogueItem(session, shopId, listingId);
  const change = useCatalogueChange(session, shopId);
  const [acting, setActing] = useState<'publish' | 'edit' | 'variant' | null>(null);
  const [reason, setReason] = useState('');
  const [variant, setVariant] = useState(emptyVariant);
  const [editing, setEditing] = useState<{ id: string; name: string; price: string; sku: string } | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);

  // The details form starts from what the server holds, follows it while untouched and is never wiped while
  // it is being edited (hooks/useServerForm.ts).
  const item = query.data;
  const [edit, setEdit, acceptEdit] = useServerForm(item ? detailsOf(item) : undefined);

  if (query.isLoading) return <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the item…</p>;
  if (query.isError || !item) return <OpsRefusal error={query.error} lead="Couldn’t load the item." />;
  // The read succeeded; the form is filled from it by the effect above, one render later. Not a refusal.
  if (!edit) return null;

  const canUpdate = permits(mine, OPS_PERMISSION.listingUpdate) && item.status !== 'removed';
  const canPublish = permits(mine, OPS_PERMISSION.publish);
  const canVariants = permits(mine, OPS_PERMISSION.variantManage) && item.status !== 'removed';
  const busy = change.isPending;
  const failed = (which: typeof acting, lead: string) =>
    (change.isError && acting === which ? <OpsRefusal error={change.error} lead={lead} /> : null);
  const run = (which: typeof acting, c: Parameters<typeof change.mutate>[0], ok: string, after?: () => void) => {
    setActing(which);
    setLocalError(null);
    change.mutate(c, { onSuccess: () => { toast.success(ok); after?.(); } });
  };

  const submitEdit = (e: React.FormEvent) => {
    e.preventDefault();
    const body: CatalogueItemPatch = {};
    if (edit.title !== item.title) body.title = edit.title;
    if (edit.description !== (item.description ?? '')) body.description = edit.description.trim() === '' ? null : edit.description;
    if (edit.kind !== item.item_kind) body.item_kind = edit.kind;
    if (edit.category !== (item.product_category ?? '')) body.product_category = edit.category || null;
    if (edit.mode !== item.pricing_mode) body.pricing_mode = edit.mode;
    if (edit.threshold !== String(item.low_stock_threshold)) body.low_stock_threshold = Number(edit.threshold);
    if (edit.price !== centsToMajor(item.price_cents)) {
      const cents = majorToCents(edit.price);
      if (cents === null) { setLocalError('Enter the price as a number.'); return; }
      body.price_cents = cents;
    }
    if (Object.keys(body).length === 0) return;
    setActing('edit');
    setLocalError(null);
    change.mutate({ kind: 'update', listingId, body }, { onSuccess: (answer) => { toast.success('Item saved.'); acceptEdit(detailsOf(answer)); } });
  };

  const submitVariant = (e: React.FormEvent) => {
    e.preventDefault();
    const cents = majorToCents(variant.price);
    const attributes = parseAttributes(variant.attributes);
    if (cents === null) { setLocalError('Enter the variant’s price as a number.'); return; }
    if (attributes === null) { setLocalError('Write attributes as “name: value”, separated by commas.'); return; }
    run('variant', {
      kind: 'variant-add', listingId,
      body: {
        name: variant.name, price_cents: cents, stock_qty: Number(variant.stock || '0'),
        ...(Object.keys(attributes).length ? { attributes } : {}), ...(variant.sku.trim() ? { sku: variant.sku.trim() } : {}),
      },
    }, 'Variant added.', () => setVariant(emptyVariant));
  };

  const submitVariantEdit = (e: React.FormEvent, v: VariantOut) => {
    e.preventDefault();
    if (!editing) return;
    const cents = majorToCents(editing.price);
    if (cents === null) { setLocalError('Enter the variant’s price as a number.'); return; }
    const body = {
      ...(editing.name !== v.name ? { name: editing.name } : {}),
      ...(cents !== v.price_cents ? { price_cents: cents } : {}),
      ...(editing.sku !== (v.sku ?? '') ? { sku: editing.sku.trim() || null } : {}),
    };
    if (Object.keys(body).length === 0) { setEditing(null); return; }
    run('variant', { kind: 'variant-update', listingId, variantId: v.id, body }, 'Variant saved.', () => setEditing(null));
  };

  return (
    <div className="team__detail" data-testid="item-detail" data-item-id={item.id}>
      <div className="team__panel-head">
        <h3>{item.title} <StatusBadge item={item} /></h3>
        <button type="button" className="seller-btn seller-btn--tertiary team__btn" onClick={onClose}>Close</button>
      </div>
      <p className="team__note" data-testid="item-visibility" data-public={String(item.is_public)}>
        Visible to customers: <strong>{item.is_public ? 'yes' : 'no'}</strong> (as the service reports).
        {item.status === 'draft' && ' A draft is seen only by this shop’s members.'}
        {' '}Stock in this item: {item.stock_qty}{item.has_variants ? ' (the sum of its active variants)' : ''}.
      </p>

      {canPublish ? (
        <div className="ops__actions" data-testid="item-publishing">
          {(item.status === 'draft' || item.status === 'withdrawn') && (
            <button type="button" className="seller-btn seller-btn--primary" disabled={busy} data-testid="item-publish"
                    onClick={() => run('publish', { kind: 'publish', listingId }, 'Published.')}>
              Publish
            </button>
          )}
          {item.status === 'published' && (
            <>
              <span className="ops__inline">
                <label htmlFor="item-withdraw-reason">Reason <span className="seller-field__hint">(optional)</span></label>
                <input id="item-withdraw-reason" maxLength={200} value={reason} disabled={busy} onChange={(e) => setReason(e.target.value)} />
              </span>
              <ConfirmAction disabled={busy} testId="item-withdraw" prompt="Withdraw this item from customers?" confirmLabel="Withdraw"
                             onConfirm={() => run('publish', { kind: 'withdraw', listingId, reason: reason.trim() || undefined }, 'Withdrawn.', () => setReason(''))}>
                Withdraw
              </ConfirmAction>
            </>
          )}
          {item.status === 'removed' && <span className="team__muted">A removed item cannot be published again.</span>}
        </div>
      ) : (
        <p className="team__note">Your role here does not include publishing or withdrawing items.</p>
      )}
      {failed('publish', 'Nothing was changed.')}

      <form className="ops__form" onSubmit={submitEdit} aria-label="Item details" data-testid="item-edit-form">
        <h4>Details</h4>
        <div className="ops__row">
          <OpsField id="item-title" label="Title" required maxLength={200} value={edit.title} disabled={!canUpdate || busy}
                    onChange={(v) => setEdit({ ...edit, title: v })} />
          <OpsField id="item-price" label={`Price (${item.currency})`} type="number" min={0} step="0.01" required narrow
                    value={edit.price} disabled={!canUpdate || busy} onChange={(v) => setEdit({ ...edit, price: v })} />
          <div className="seller-field seller-field--narrow">
            <label htmlFor="item-kind">Kind</label>
            <select id="item-kind" value={edit.kind} disabled={!canUpdate || busy} onChange={(e) => setEdit({ ...edit, kind: e.target.value as ItemKind })}>
              <option value="product">Product</option><option value="service">Service</option>
            </select>
          </div>
          <CategorySelect id="item-category" value={edit.category} categories={categories} disabled={!canUpdate || busy}
                          onChange={(v) => setEdit({ ...edit, category: v })} />
          <div className="seller-field seller-field--narrow">
            <label htmlFor="item-mode">Pricing</label>
            <select id="item-mode" value={edit.mode} disabled={!canUpdate || busy} onChange={(e) => setEdit({ ...edit, mode: e.target.value as 'fixed' | 'bargain' })}>
              <option value="fixed">Fixed</option><option value="bargain">Bargain</option>
            </select>
          </div>
          <OpsField id="item-threshold" label="Low-stock threshold" type="number" min={0} narrow value={edit.threshold}
                    disabled={!canUpdate || busy} onChange={(v) => setEdit({ ...edit, threshold: v })} />
        </div>
        <div className="seller-field">
          <label htmlFor="item-description">Description</label>
          <textarea id="item-description" className="seller-field__textarea" maxLength={2000} value={edit.description}
                    disabled={!canUpdate || busy} onChange={(e) => setEdit({ ...edit, description: e.target.value })} />
        </div>
        {canUpdate
          ? <div className="ops__actions"><button type="submit" className="seller-btn seller-btn--primary" disabled={busy} data-testid="item-save">Save details</button></div>
          : <p className="team__note">{item.status === 'removed' ? 'A removed item is not edited.' : 'Your role here does not include changing items.'}</p>}
        {failed('edit', 'Not saved.')}
      </form>

      <h4>Variants</h4>
      {item.variants.length === 0 ? (
        <p className="team__state" role="status" data-testid="variants-empty">
          This item has no variants: it has one price and one stock figure.
        </p>
      ) : (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="variants-table">
            <caption className="team__sr">Variants of this item, each with its own price and stock</caption>
            <thead>
              <tr>
                <th scope="col">Variant</th><th scope="col">SKU</th><th scope="col">Price</th><th scope="col">In stock</th>
                <th scope="col">State</th>{canVariants && <th scope="col"><span className="team__sr">Actions</span></th>}
              </tr>
            </thead>
            <tbody>
              {item.variants.map((v) => (
                <tr key={v.id} data-testid="variant-row" data-variant-id={v.id} data-active={String(v.is_active)}>
                  <th scope="row">{v.name}<span className="team__sub">{formatAttributes(v.attributes)}</span></th>
                  <td>{v.sku ?? '—'}</td>
                  <td className="ops__num" data-testid="variant-price">{formatMoney(v.price_cents, item.currency)}</td>
                  <td className="ops__num" data-testid="variant-stock">{v.stock_qty}</td>
                  <td>{v.is_active ? 'Active' : 'Archived'}</td>
                  {canVariants && (
                    <td>
                      {v.is_active && editing?.id !== v.id && (
                        <span className="ops__actions">
                          <button type="button" className="seller-btn seller-btn--ghost team__btn" disabled={busy} data-testid="variant-edit"
                                  onClick={() => setEditing({ id: v.id, name: v.name, price: centsToMajor(v.price_cents), sku: v.sku ?? '' })}>
                            Edit<span className="team__sr"> variant {v.name}</span>
                          </button>
                          <ConfirmAction compact disabled={busy} testId="variant-archive" prompt={`Archive variant ${v.name}?`} confirmLabel="Archive"
                                         onConfirm={() => run('variant', { kind: 'variant-archive', listingId, variantId: v.id }, 'Variant archived.')}>
                            Archive<span className="team__sr"> variant {v.name}</span>
                          </ConfirmAction>
                        </span>
                      )}
                      {editing?.id === v.id && (
                        <form className="ops__inline" onSubmit={(e) => submitVariantEdit(e, v)} aria-label={`Edit variant ${v.name}`}>
                          <label className="team__sr" htmlFor="variant-edit-name">Name</label>
                          <input id="variant-edit-name" required maxLength={80} value={editing.name} disabled={busy}
                                 onChange={(e) => setEditing({ ...editing, name: e.target.value })} />
                          <label className="team__sr" htmlFor="variant-edit-price">Price ({item.currency})</label>
                          <input id="variant-edit-price" type="number" min={0} step="0.01" required value={editing.price} disabled={busy}
                                 onChange={(e) => setEditing({ ...editing, price: e.target.value })} />
                          <label className="team__sr" htmlFor="variant-edit-sku">SKU</label>
                          <input id="variant-edit-sku" maxLength={64} placeholder="SKU" value={editing.sku} disabled={busy}
                                 onChange={(e) => setEditing({ ...editing, sku: e.target.value })} />
                          <button type="submit" className="seller-btn seller-btn--primary team__btn" disabled={busy} data-testid="variant-edit-save">Save</button>
                          <button type="button" className="seller-btn seller-btn--ghost team__btn" disabled={busy} onClick={() => setEditing(null)}>Cancel</button>
                        </form>
                      )}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {canVariants ? (
        <form className="ops__form" onSubmit={submitVariant} aria-label="Add a variant" data-testid="variant-form">
          <h4>Add a variant</h4>
          {!item.has_variants && item.stock_qty > 0 && (
            <p className="team__notice" role="note">
              This item holds stock of its own. The service moves stock to variants when the first one is added:
              the item’s own stock is written off in the ledger, and each variant starts from the opening stock you give it.
            </p>
          )}
          <div className="ops__row">
            <OpsField id="variant-name" label="Name" hint="e.g. M / Blue" required maxLength={80} value={variant.name} disabled={busy}
                      onChange={(v) => setVariant({ ...variant, name: v })} />
            <OpsField id="variant-price" label={`Price (${item.currency})`} type="number" min={0} step="0.01" required narrow
                      value={variant.price} disabled={busy} onChange={(v) => setVariant({ ...variant, price: v })} />
            <OpsField id="variant-stock" label="Opening stock" type="number" min={0} narrow value={variant.stock} disabled={busy}
                      onChange={(v) => setVariant({ ...variant, stock: v })} />
            <OpsField id="variant-sku" label="SKU" hint="optional" maxLength={64} value={variant.sku} disabled={busy}
                      onChange={(v) => setVariant({ ...variant, sku: v })} />
            <OpsField id="variant-attributes" label="Attributes" hint="optional — size: M, colour: Blue" value={variant.attributes}
                      disabled={busy} onChange={(v) => setVariant({ ...variant, attributes: v })} />
          </div>
          <div className="ops__actions">
            <button type="submit" className="seller-btn seller-btn--primary" disabled={busy} data-testid="variant-add">Add variant</button>
          </div>
        </form>
      ) : (
        <p className="team__note">{item.status === 'removed' ? '' : 'Your role here does not include managing variants.'}</p>
      )}
      {failed('variant', 'Nothing was changed.')}
      {localError && <p className="team__refusal" role="alert" data-testid="item-input-error">{localError}</p>}

      <h4>History</h4>
      <div className="team__table-wrap">
        <table className="team__table" data-testid="item-history">
          <caption className="team__sr">Who created, published and withdrew this item</caption>
          <thead><tr><th scope="col">When</th><th scope="col">What</th><th scope="col">By</th><th scope="col">Note</th></tr></thead>
          <tbody>
            {(item.history ?? []).map((h, i) => (
              <tr key={`${h.at}-${i}`} data-testid="item-event" data-event={h.event}>
                <td>{formatWhen(h.at)}</td>
                <td>
                  {historyEventLabel(h.event)}
                  {h.to_status && <span className="team__sub">{h.from_status ? `${catalogueStatusLabel(h.from_status)} → ` : ''}{catalogueStatusLabel(h.to_status)}</span>}
                </td>
                <td>{h.actor_role ? roleLabel(h.actor_role) : '—'}<span className="team__sub"><PersonId uuid={h.actor_user_uuid} me={me} /></span></td>
                <td>{h.note ?? '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};

// ----------------------------- the list + the draft form -----------------------------

const CataloguePanel: React.FC<PanelProps> = ({ session, shopId, mine, me }) => {
  const { toast } = useToast();
  const canRead = permits(mine, OPS_PERMISSION.storefrontRead);
  const canCreate = permits(mine, OPS_PERMISSION.listingCreate);
  const [status, setStatus] = useState<CatalogueStatus | ''>('');
  const [open, setOpen] = useState<string | null>(null);
  const [form, setForm] = useState(emptyItem);
  const [localError, setLocalError] = useState<string | null>(null);
  const list = useCatalogue(session, shopId, status || undefined, canRead);
  const categories = useCatalogueCategories(session, canRead);
  const create = useCatalogueChange(session, shopId);

  if (!canRead) return <NotAllowed mine={mine} what="seeing this branch’s catalogue" permission={OPS_PERMISSION.storefrontRead} />;

  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const cats = categories.data?.categories ?? [];

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const cents = majorToCents(form.price);
    if (cents === null) { setLocalError('Enter the price as a number.'); return; }
    setLocalError(null);
    create.mutate(
      {
        kind: 'create',
        body: {
          title: form.title, price_cents: cents, item_kind: form.kind, pricing_mode: form.mode,
          stock_qty: Number(form.stock || '0'), low_stock_threshold: Number(form.threshold || '0'),
          ...(form.description.trim() ? { description: form.description } : {}),
          ...(form.category ? { product_category: form.category } : {}),
        },
      },
      { onSuccess: (item) => { toast.success('Draft created. It is not visible to customers until you publish it.'); setForm(emptyItem); setOpen(item.id); } },
    );
  };

  return (
    <section className="team__panel" aria-labelledby="ops-catalogue-h" data-testid="catalogue-panel">
      <div className="team__panel-head">
        <h2 id="ops-catalogue-h">Catalogue</h2>
        <label className="team__filter">
          Status
          <select value={status} onChange={(e) => setStatus(e.target.value as CatalogueStatus | '')} data-testid="catalogue-status">
            <option value="">All but removed</option>
            {CATALOGUE_STATUSES.map((s) => <option key={s} value={s}>{catalogueStatusLabel(s)}</option>)}
          </select>
        </label>
      </div>

      {list.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the catalogue…</p>}
      {list.isError && <OpsRefusal error={list.error} lead="Couldn’t load the catalogue." />}
      {list.data && items.length === 0 && (
        <p className="team__state" role="status" data-testid="catalogue-empty">
          {status ? `No ${catalogueStatusLabel(status).toLowerCase()} items.` : 'This branch has no catalogue items yet.'}
        </p>
      )}
      {items.length > 0 && (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="catalogue-table">
            <caption className="team__sr">Catalogue items of this branch</caption>
            <thead>
              <tr>
                <th scope="col">Item</th><th scope="col">Status</th><th scope="col">Price</th><th scope="col">In stock</th>
                <th scope="col"><span className="team__sr">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.id} data-testid="catalogue-row" data-item-id={item.id} aria-current={open === item.id ? 'true' : undefined}>
                  <th scope="row">
                    {item.title}
                    <span className="team__sub">
                      {item.item_kind === 'service' ? 'Service' : 'Product'}
                      {item.has_variants ? ` · ${variantCount(item.variants.filter((v) => v.is_active).length)}` : ''}
                    </span>
                  </th>
                  <td><StatusBadge item={item} /></td>
                  <td className="ops__num">{formatMoney(item.price_cents, item.currency)}</td>
                  <td className="ops__num">{item.stock_qty}</td>
                  <td>
                    <button type="button" className="seller-btn seller-btn--ghost team__btn" onClick={() => setOpen(item.id)} data-testid="catalogue-open">
                      Open<span className="team__sr"> {item.title}</span>
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <LoadMore query={list} what="items" />

      {open && (
        <ItemDetail key={open} session={session} shopId={shopId} mine={mine} me={me} listingId={open} categories={cats}
                    onClose={() => setOpen(null)} />
      )}

      {canCreate ? (
        <form className="ops__form" onSubmit={submit} aria-labelledby="ops-draft-h" data-testid="catalogue-create-form">
          <h3 id="ops-draft-h">New item (created as a draft)</h3>
          <div className="ops__row">
            <OpsField id="new-item-title" label="Title" required maxLength={200} value={form.title} disabled={create.isPending}
                      onChange={(v) => setForm({ ...form, title: v })} />
            <OpsField id="new-item-price" label="Price (KES)" type="number" min={0} step="0.01" required narrow value={form.price}
                      disabled={create.isPending} onChange={(v) => setForm({ ...form, price: v })} />
            <div className="seller-field seller-field--narrow">
              <label htmlFor="new-item-kind">Kind</label>
              <select id="new-item-kind" value={form.kind} disabled={create.isPending} onChange={(e) => setForm({ ...form, kind: e.target.value as ItemKind })}>
                <option value="product">Product</option><option value="service">Service</option>
              </select>
            </div>
            <CategorySelect id="new-item-category" value={form.category} categories={cats} disabled={create.isPending}
                            onChange={(v) => setForm({ ...form, category: v })} />
            <div className="seller-field seller-field--narrow">
              <label htmlFor="new-item-mode">Pricing</label>
              <select id="new-item-mode" value={form.mode} disabled={create.isPending} onChange={(e) => setForm({ ...form, mode: e.target.value as 'fixed' | 'bargain' })}>
                <option value="fixed">Fixed</option><option value="bargain">Bargain</option>
              </select>
            </div>
            <OpsField id="new-item-stock" label="Opening stock" type="number" min={0} narrow value={form.stock} disabled={create.isPending}
                      onChange={(v) => setForm({ ...form, stock: v })} />
            <OpsField id="new-item-threshold" label="Low-stock threshold" type="number" min={0} narrow value={form.threshold}
                      disabled={create.isPending} onChange={(v) => setForm({ ...form, threshold: v })} />
          </div>
          <div className="seller-field">
            <label htmlFor="new-item-description">Description <span className="seller-field__hint">(optional)</span></label>
            <textarea id="new-item-description" className="seller-field__textarea" maxLength={2000} value={form.description}
                      disabled={create.isPending} onChange={(e) => setForm({ ...form, description: e.target.value })} />
          </div>
          <div className="ops__actions">
            <button type="submit" className="seller-btn seller-btn--primary" disabled={create.isPending} data-testid="catalogue-create">
              {create.isPending ? 'Creating…' : 'Create draft'}
            </button>
          </div>
          {create.isError && <OpsRefusal error={create.error} lead="Not created." />}
          {localError && <p className="team__refusal" role="alert">{localError}</p>}
        </form>
      ) : (
        <NotAllowed mine={mine} what="creating catalogue items" permission={OPS_PERMISSION.listingCreate} />
      )}
    </section>
  );
};

export default CataloguePanel;
