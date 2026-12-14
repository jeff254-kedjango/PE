// OffersPanel — the general price reductions of one branch (shop-operations.md §6): the list with the
// state the SERVER gives each offer (scheduled / active / expired / ended), a form that creates one, and
// ending or re-timing an existing one. The value and scope of an offer cannot be edited (end it and create
// another). Which offer applies to a line, and the resulting price, are computed by the server only — this
// screen never shows a price it worked out itself.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import { useCatalogue, useOfferChange, useOffers } from '../../../../hooks/useShopOperations';
import { majorToCents, type CommerceSession } from '../../../../api/commerce';
import type { PermissionsMineOut } from '../../../../api/governance';
import { OFFER_STATES, OPS_PERMISSION, type OfferCreate, type OfferKind, type OfferOut, type OfferState } from '../../../../api/shopOperations';
import PersonId from '../team/PersonId';
import { formatWhen } from '../team/teamText';
import OpsField from '../../ops/OpsField';
import { NotAllowed, OpsRefusal } from '../../ops/OpsRefusal';
import ConfirmAction from '../../ops/ConfirmAction';
import { formatMoney, offerStateLabel, permits } from '../../ops/opsText';
import RadarLoader from '../../../ui/RadarLoader';

interface OffersPanelProps {
  session: CommerceSession;
  shopId: string;
  mine: PermissionsMineOut;
  me?: string | null;
}

const empty = { name: '', kind: 'percent' as OfferKind, value: '', scope: '', starts: '', ends: '' };

/** A `datetime-local` value (this device's clock) as an ISO-8601 instant; null when it is not a date. */
function toInstant(local: string): string | null {
  const date = new Date(local);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

const OffersPanel: React.FC<OffersPanelProps> = ({ session, shopId, mine, me }) => {
  const { toast } = useToast();
  const canRead = permits(mine, OPS_PERMISSION.storefrontRead);
  const canManage = permits(mine, OPS_PERMISSION.discountManage);
  const [state, setState] = useState<OfferState | ''>('');
  const [form, setForm] = useState(empty);
  const [retime, setRetime] = useState<{ id: string; name: string; ends: string } | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);
  const [acting, setActing] = useState<'create' | 'row' | null>(null);
  const offers = useOffers(session, shopId, state || undefined, canRead);
  const catalogue = useCatalogue(session, shopId, undefined, canRead && canManage);
  const change = useOfferChange(session, shopId);

  if (!canRead) return <NotAllowed mine={mine} what="seeing this branch’s offers" permission={OPS_PERMISSION.storefrontRead} />;

  const items = catalogue.data?.pages.flatMap((p) => p.items) ?? [];
  const titleOf = (o: OfferOut) => {
    if (!o.listing_id) return 'Whole shop';
    const item = items.find((i) => i.id === o.listing_id);
    const variant = item?.variants.find((v) => v.id === o.variant_id);
    return `${item?.title ?? `Item ${o.listing_id}`}${o.variant_id ? ` — ${variant?.name ?? `variant ${o.variant_id}`}` : ''}`;
  };
  const busy = change.isPending;

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const ends = toInstant(form.ends);
    const starts = form.starts ? toInstant(form.starts) : undefined;
    if (!ends || starts === null) { setLocalError('Give the end (and the start, if any) as a date and time.'); return; }
    const [listingId, variantId] = form.scope.split('|');
    const body: OfferCreate = {
      name: form.name, kind: form.kind, ends_at: ends,
      ...(starts ? { starts_at: starts } : {}),
      ...(listingId ? { listing_id: listingId } : {}),
      ...(variantId ? { variant_id: variantId } : {}),
    };
    if (form.kind === 'percent') body.percent_off = Number(form.value);
    else {
      const cents = majorToCents(form.value);
      if (cents === null) { setLocalError('Enter the amount as a number.'); return; }
      body.amount_off_cents = cents;
    }
    setLocalError(null);
    setActing('create');
    change.mutate({ kind: 'create', body }, { onSuccess: () => { toast.success('Offer created.'); setForm(empty); } });
  };

  const submitRetime = (e: React.FormEvent) => {
    e.preventDefault();
    if (!retime) return;
    const ends = retime.ends ? toInstant(retime.ends) : undefined;
    if (ends === null) { setLocalError('Give the new end as a date and time.'); return; }
    setLocalError(null);
    setActing('row');
    change.mutate(
      { kind: 'update', offerId: retime.id, body: { name: retime.name, ...(ends ? { ends_at: ends } : {}) } },
      { onSuccess: () => { toast.success('Offer saved.'); setRetime(null); } },
    );
  };

  return (
    <section className="team__panel" aria-labelledby="ops-offers-h" data-testid="offers-panel">
      <div className="team__panel-head">
        <h2 id="ops-offers-h">Offers</h2>
        <label className="team__filter">
          State
          <select value={state} onChange={(e) => setState(e.target.value as OfferState | '')} data-testid="offers-state">
            <option value="">Any</option>
            {OFFER_STATES.map((s) => <option key={s} value={s}>{offerStateLabel(s)}</option>)}
          </select>
        </label>
      </div>
      <p className="team__note">
        At most one reduction applies to a line and the service picks it (the lowest price wins); offers never
        stack. Prices shown to customers and on orders are the service’s.
      </p>

      {offers.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the offers…</p>}
      {offers.isError && <OpsRefusal error={offers.error} lead="Couldn’t load the offers." />}
      {offers.data && offers.data.offers.length === 0 && (
        <p className="team__state" role="status" data-testid="offers-empty">No offers{state ? ` in state “${offerStateLabel(state)}”` : ''}.</p>
      )}
      {offers.data && offers.data.offers.length > 0 && (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="offers-table">
            <caption className="team__sr">Offers of this branch</caption>
            <thead>
              <tr>
                <th scope="col">Offer</th><th scope="col">Applies to</th><th scope="col">Window</th><th scope="col">State</th>
                <th scope="col">Created by</th>{canManage && <th scope="col"><span className="team__sr">Actions</span></th>}
              </tr>
            </thead>
            <tbody>
              {offers.data.offers.map((o) => (
                <tr key={o.id} data-testid="offer-row" data-state={o.state}>
                  <th scope="row">
                    {o.name}
                    <span className="team__sub">
                      {o.kind === 'percent' ? `${o.percent_off}% off` : `${formatMoney(o.amount_off_cents ?? 0, 'KES')} off`}
                    </span>
                  </th>
                  <td>{titleOf(o)}</td>
                  <td>{formatWhen(o.starts_at)} → {formatWhen(o.ends_at)}</td>
                  <td>
                    {offerStateLabel(o.state)}
                    {o.ended_at && <span className="team__sub">ended {formatWhen(o.ended_at)}</span>}
                  </td>
                  <td><PersonId uuid={o.created_by} me={me} /></td>
                  {canManage && (
                    <td>
                      {(o.state === 'active' || o.state === 'scheduled') && (
                        <span className="ops__actions">
                          <button type="button" className="seller-btn seller-btn--ghost team__btn" disabled={busy} data-testid="offer-retime"
                                  onClick={() => setRetime({ id: o.id, name: o.name, ends: '' })}>
                            Rename / re-time<span className="team__sr"> {o.name}</span>
                          </button>
                          <ConfirmAction compact disabled={busy} testId="offer-end" prompt="End this offer now?" confirmLabel="End now"
                                         onConfirm={() => { setActing('row'); change.mutate({ kind: 'end', offerId: o.id }, { onSuccess: () => toast.success('Offer ended.') }); }}>
                            End now<span className="team__sr"> {o.name}</span>
                          </ConfirmAction>
                        </span>
                      )}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {change.isError && acting === 'row' && <OpsRefusal error={change.error} lead="Nothing was changed." />}

      {retime && (
        <form className="ops__form" onSubmit={submitRetime} aria-label="Rename or re-time the offer" data-testid="offer-retime-form">
          <h3>Rename or re-time</h3>
          <div className="ops__row">
            <OpsField id="offer-retime-name" label="Name" required maxLength={80} value={retime.name} disabled={busy}
                      onChange={(v) => setRetime({ ...retime, name: v })} />
            <OpsField id="offer-retime-ends" label="New end" hint="leave empty to keep" type="datetime-local" value={retime.ends} disabled={busy}
                      onChange={(v) => setRetime({ ...retime, ends: v })} />
          </div>
          <div className="ops__actions">
            <button type="submit" className="seller-btn seller-btn--primary" disabled={busy}>Save</button>
            <button type="button" className="seller-btn seller-btn--ghost" disabled={busy} onClick={() => setRetime(null)}>Cancel</button>
          </div>
        </form>
      )}

      {canManage ? (
        <form className="ops__form" onSubmit={submit} aria-labelledby="ops-offer-new-h" data-testid="offer-form">
          <h3 id="ops-offer-new-h">New offer</h3>
          <div className="ops__row">
            <OpsField id="offer-name" label="Name" required maxLength={80} value={form.name} disabled={busy}
                      onChange={(v) => setForm({ ...form, name: v })} />
            <div className="seller-field seller-field--narrow">
              <label htmlFor="offer-kind">Kind</label>
              <select id="offer-kind" value={form.kind} disabled={busy} onChange={(e) => setForm({ ...form, kind: e.target.value as OfferKind, value: '' })}>
                <option value="percent">Percent off</option><option value="amount">Amount off</option>
              </select>
            </div>
            <OpsField id="offer-value" label={form.kind === 'percent' ? 'Percent (1–95)' : 'Amount off (KES)'} type="number" required narrow
                      min={form.kind === 'percent' ? 1 : 0} max={form.kind === 'percent' ? 95 : undefined} step={form.kind === 'percent' ? 1 : '0.01'}
                      value={form.value} disabled={busy} onChange={(v) => setForm({ ...form, value: v })} />
            <div className="seller-field">
              <label htmlFor="offer-scope">Applies to</label>
              <select id="offer-scope" value={form.scope} disabled={busy} onChange={(e) => setForm({ ...form, scope: e.target.value })}>
                <option value="">The whole shop</option>
                {items.flatMap((i) => [
                  <option key={i.id} value={i.id}>{i.title}</option>,
                  ...i.variants.filter((v) => v.is_active).map((v) => (
                    <option key={v.id} value={`${i.id}|${v.id}`}>{i.title} — {v.name}</option>
                  )),
                ])}
              </select>
            </div>
            <OpsField id="offer-starts" label="Starts" hint="empty = now" type="datetime-local" value={form.starts} disabled={busy}
                      onChange={(v) => setForm({ ...form, starts: v })} />
            <OpsField id="offer-ends" label="Ends" type="datetime-local" required value={form.ends} disabled={busy}
                      onChange={(v) => setForm({ ...form, ends: v })} />
          </div>
          <div className="ops__actions">
            <button type="submit" className="seller-btn seller-btn--primary" disabled={busy} data-testid="offer-create">Create offer</button>
          </div>
          {change.isError && acting === 'create' && <OpsRefusal error={change.error} lead="Not created." />}
        </form>
      ) : (
        <NotAllowed mine={mine} what="creating or ending offers" permission={OPS_PERMISSION.discountManage} />
      )}
      {localError && <p className="team__refusal" role="alert">{localError}</p>}
    </section>
  );
};

export default OffersPanel;
