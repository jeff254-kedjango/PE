// InviteForm — ONE Weespas person is invited: by the Owner as Manager, or as Staff with a duty profile, for
// the whole business or one of its shops; by a Manager (OD-30, decided 2026-12-08) as Staff with a duty
// profile, within the shop or business its Manager role covers. Nothing is granted until that person accepts
// (they find the invitation under "My roles" after signing in — there is no invitation link or token).
//
// What a Manager is OFFERED here follows the backend's introspection (`canAppointManager`: is
// `staff.manager.appoint` allowed; `wholeBusiness`: does the caller's authority cover the whole business).
// It is presentation only: the backend refuses a Manager invitation or a scope outside the Manager's own,
// whatever is sent.
//
// The checks here MIRROR the backend's so an obvious slip is caught before a round trip; they never replace
// it. Only what the request schema itself fixes is refused locally (a missing invitee, Staff without a duty
// profile, a lifetime that is not a whole number ≥ 1, an end date in the past). Everything else — the
// lifetime's upper bound, the end date against the invitation's expiry, an existing Manager, a pending
// invitation, the invitee's validity — is the backend's answer, shown in plain words.
//
// The duty profiles offered are the ones GET /permissions/catalogue returns; the shops are the ones
// GET /me/memberships lists for this business.
//
// How many Managers a scope may have and how a Manager is replaced are NOT decided (not addressed by OD-30). The
// form states no such rule as policy: it says what to do if the service answers that the scope already has a
// Manager, and — while the backend names the provisional policy (`provisional`) — that the rule is awaiting
// the Project Owner's decision.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import { useCreateInvitation } from '../../../../hooks/useGovernance';
import type { CommerceSession } from '../../../../api/commerce';
import {
  INVITEE_MAX_LEN,
  type DutyProfileOut,
  type InvitationCreate,
  type MemberRole,
  type ShopRef,
} from '../../../../api/governance';
import Refusal from './Refusal';

interface InviteFormProps {
  session: CommerceSession;
  businessId: string;
  shops: ShopRef[];
  /** undefined while the catalogue loads / if it could not be loaded. */
  profiles: DutyProfileOut[] | undefined;
  /** The backend's `policy` label names the provisional (safe-minimum) policy — teamText.isSafeMinimum. */
  provisional?: boolean;
  /** `staff.manager.appoint` === 'allowed' for the caller (the Owner). Default true: the Owner's form. */
  canAppointManager?: boolean;
  /** The caller's authority covers the whole business (the Owner; a business-wide Manager). Default true. */
  wholeBusiness?: boolean;
}

interface Errors {
  invitee?: string;
  profile?: string;
  hours?: string;
  ends?: string;
}

const InviteForm: React.FC<InviteFormProps> = ({
  session, businessId, shops, profiles, provisional = false, canAppointManager = true, wholeBusiness = true,
}) => {
  const { toast } = useToast();
  const create = useCreateInvitation(session, businessId);
  const [invitee, setInvitee] = useState('');
  const [role, setRole] = useState<MemberRole>('staff');
  const [profile, setProfile] = useState('');
  const [chosenShop, setShopId] = useState('');
  // A shop-scoped Manager has no "whole business" to offer: its own shop is the scope.
  const shopId = chosenShop || (wholeBusiness ? '' : shops[0]?.shop_id ?? '');
  const [hours, setHours] = useState('');
  const [endsAt, setEndsAt] = useState('');
  const [errors, setErrors] = useState<Errors>({});
  // The scope of the request that was SENT — words a refusal even if the field is changed afterwards.
  const [sentScope, setSentScope] = useState<'business' | 'shop'>('business');
  const busy = create.isPending;

  const validate = (): { body: InvitationCreate | null; errors: Errors } => {
    const found: Errors = {};
    const who = invitee.trim();
    if (!who) found.invitee = 'Enter the Weespas user ID of the person you are inviting.';
    if (role === 'staff' && !profile) found.profile = 'A Staff member needs a duty profile. Choose one.';
    let lifetime: number | undefined;
    if (hours.trim() !== '') {
      lifetime = Number(hours);
      if (!Number.isInteger(lifetime) || lifetime < 1) found.hours = 'Enter a whole number of hours, 1 or more.';
    }
    let ends: string | undefined;
    if (endsAt) {
      const date = new Date(endsAt);
      if (Number.isNaN(date.getTime()) || date.getTime() <= Date.now()) {
        found.ends = 'The end date must be in the future.';
      } else {
        ends = date.toISOString();
      }
    }
    if (Object.keys(found).length > 0) return { body: null, errors: found };
    const body: InvitationCreate = { invitee_user_uuid: who, role };
    if (role === 'staff') body.duty_profile = profile; // never sent for a Manager (the backend refuses it)
    if (shopId) body.shop_id = shopId;
    if (lifetime !== undefined) body.expires_in_hours = lifetime;
    if (ends) body.membership_ends_at = ends;
    return { body, errors: found };
  };

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (busy) return;
    const result = validate();
    setErrors(result.errors);
    if (!result.body) return;
    setSentScope(result.body.shop_id ? 'shop' : 'business');
    create.mutate(result.body, {
      onSuccess: () => {
        toast.success('Invitation sent. It appears under “My roles” for that person once they sign in.');
        setInvitee('');
        setProfile('');
        setHours('');
        setEndsAt('');
      },
    });
  };

  return (
    <form className="seller-form team__invite" onSubmit={submit} noValidate aria-labelledby="team-invite-h" data-testid="invite-form">
      <h3 id="team-invite-h">Invite a person</h3>

      <div className="seller-field">
        <label htmlFor="invite-user">Weespas user ID</label>
        <input
          id="invite-user"
          type="text"
          autoComplete="off"
          spellCheck={false}
          maxLength={INVITEE_MAX_LEN}
          value={invitee}
          disabled={busy}
          aria-invalid={errors.invitee ? 'true' : undefined}
          aria-describedby="invite-user-hint"
          onChange={(e) => setInvitee(e.target.value)}
        />
        <span id="invite-user-hint" className="seller-field__hint">
          Ask the person for their user ID — they see it on their own “My roles” page. Names and phone numbers
          are not held here.
        </span>
        {errors.invitee && <p className="seller-field__error" role="alert">{errors.invitee}</p>}
      </div>

      {canAppointManager ? (
        <fieldset className="team__fieldset">
          <legend>Role</legend>
          <label className="seller-toggle">
            <input type="radio" name="invite-role" value="staff" checked={role === 'staff'} disabled={busy}
                   onChange={() => setRole('staff')} />
            Staff — works to a duty profile
          </label>
          <label className="seller-toggle">
            <input type="radio" name="invite-role" value="manager" checked={role === 'manager'} disabled={busy}
                   onChange={() => setRole('manager')} />
            Manager
          </label>
        </fieldset>
      ) : (
        <p className="seller-field__hint" data-testid="invite-staff-only">
          You are inviting a Staff member. A Manager is appointed and removed by the business Owner only.
        </p>
      )}

      {role === 'staff' && (
        <div className="seller-field">
          <label htmlFor="invite-profile">Duty profile</label>
          <select
            id="invite-profile"
            value={profile}
            disabled={busy || !profiles}
            aria-invalid={errors.profile ? 'true' : undefined}
            onChange={(e) => setProfile(e.target.value)}
          >
            <option value="">{profiles ? 'Choose a duty profile…' : 'Loading duty profiles…'}</option>
            {(profiles ?? []).map((p) => (
              <option key={p.key} value={p.key}>{p.title}</option>
            ))}
          </select>
          {errors.profile && <p className="seller-field__error" role="alert">{errors.profile}</p>}
        </div>
      )}
      {role === 'manager' && (
        <p className="seller-field__hint" data-testid="invite-manager-note">
          A Manager has no duty profile. If the service answers that the scope you choose already has a
          Manager, remove that Manager first, then invite the new one.
          {provisional && (
            <span className="team__sub" data-testid="invite-manager-provisional">
              How many Managers a business may have, and how a Manager is replaced, have not been decided yet
              (awaiting the Project Owner’s decision). Until they are, the service applies its most restrictive
              rule.
            </span>
          )}
        </p>
      )}

      <div className="seller-field">
        <label htmlFor="invite-scope">Scope</label>
        <select id="invite-scope" value={shopId} disabled={busy} onChange={(e) => setShopId(e.target.value)}>
          {wholeBusiness && <option value="">Whole business</option>}
          {shops.map((s) => (
            <option key={s.shop_id} value={s.shop_id}>Shop: {s.name}</option>
          ))}
        </select>
      </div>

      <div className="seller-field--row">
        <div className="seller-field">
          <label htmlFor="invite-hours">
            Invitation valid for (hours) <span className="seller-field__hint">(optional)</span>
          </label>
          <input
            id="invite-hours"
            type="number"
            inputMode="numeric"
            min={1}
            step={1}
            value={hours}
            disabled={busy}
            aria-invalid={errors.hours ? 'true' : undefined}
            aria-describedby="invite-hours-hint"
            onChange={(e) => setHours(e.target.value)}
          />
          <span id="invite-hours-hint" className="seller-field__hint">Left empty: 72 hours. At most 720.</span>
          {errors.hours && <p className="seller-field__error" role="alert">{errors.hours}</p>}
        </div>
        <div className="seller-field">
          <label htmlFor="invite-ends">
            Role ends on <span className="seller-field__hint">(optional)</span>
          </label>
          <input
            id="invite-ends"
            type="datetime-local"
            value={endsAt}
            disabled={busy}
            aria-invalid={errors.ends ? 'true' : undefined}
            aria-describedby="invite-ends-hint"
            onChange={(e) => setEndsAt(e.target.value)}
          />
          <span id="invite-ends-hint" className="seller-field__hint">
            Left empty: no end date. Must be later than the invitation’s own expiry.
          </span>
          {errors.ends && <p className="seller-field__error" role="alert">{errors.ends}</p>}
        </div>
      </div>

      {create.isError && (
        <Refusal error={create.error} lead="Not invited." context={{ scope: sentScope }} />
      )}

      <div>
        <button type="submit" className="seller-btn seller-btn--primary" disabled={busy} data-testid="invite-submit">
          {busy ? 'Sending…' : 'Send invitation'}
        </button>
      </div>
    </form>
  );
};

export default InviteForm;
