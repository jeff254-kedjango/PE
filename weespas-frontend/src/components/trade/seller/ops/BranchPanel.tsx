// BranchPanel — one branch as its members see it (GET /shops/{id}/branch, shop-operations.md §4): whether
// it is open now (the SERVER's evaluation), its profile, where it is inside the building, and its settings.
//
// Each form is offered only where `…/permissions/mine` says the permission is allowed; the values are still
// shown to a member who may read but not change them. Every save sends ONLY the fields that were changed,
// to this shop's own routes — nothing here can reach another branch. The map point and the building are
// never sent: moving a shop stays the Owner's existing location route.
//
// The storefront hero slides (ShopHeroEditor) are part of the published profile: offered only where the profile may
// be changed, saved through the same profile route, the whole ordered list at once.
import React, { useState } from 'react';
import { useAuth } from '../../../../context/AuthContext';
import { useToast } from '../../../../context/ToastContext';
import { useBranch, useBranchChange } from '../../../../hooks/useShopOperations';
import { useServerForm } from '../../../../hooks/useServerForm';
import { heroMediaOf, type CommerceSession, type HeroMedia } from '../../../../api/commerce';
import type { PermissionsMineOut } from '../../../../api/governance';
import { OPS_PERMISSION, type BranchOut, type BranchSettingsPatch } from '../../../../api/shopOperations';
import { CATEGORY_SLUGS, categoryLabel } from '../../../../utils/categories';
import OpenStatus from '../../ops/OpenStatus';
import OpsField from '../../ops/OpsField';
import { NotAllowed, OpsRefusal } from '../../ops/OpsRefusal';
import { permits } from '../../ops/opsText';
import RadarLoader from '../../../ui/RadarLoader';
import ShopHeroEditor from './ShopHeroEditor';

interface BranchPanelProps {
  session: CommerceSession;
  shopId: string;
  mine: PermissionsMineOut;
}

type Texts = Record<string, string>;
const text = (v: string | null | undefined) => v ?? '';

/** The changed fields only; a cleared field is sent as null (the contract's "clears"). */
function changed(now: Texts, before: Texts): Record<string, string | null> {
  const out: Record<string, string | null> = {};
  for (const k of Object.keys(now)) if (now[k] !== before[k]) out[k] = now[k].trim() === '' ? null : now[k];
  return out;
}

const profileOf = (b: BranchOut): Texts => ({
  name: b.profile.name, description: text(b.profile.description), contact: text(b.profile.contact),
  category: text(b.profile.category),
});
const locationOf = (b: BranchOut): Texts => ({
  floor: text(b.location.floor), unit: text(b.location.unit), shop_number: text(b.location.shop_number),
  entrance: text(b.location.entrance), wayfinding: text(b.location.wayfinding),
});
const heroOf = (b: BranchOut): HeroMedia[] => heroMediaOf(b.profile.hero_media);
/** The slides as they are sent: alt trimmed, an empty one as null. */
const heroBody = (slides: HeroMedia[]): HeroMedia[] =>
  slides.map((s) => ({ kind: s.kind, url: s.url, alt: (s.alt ?? '').trim() === '' ? null : (s.alt ?? '').trim() }));
const settingsOf = (b: BranchOut) => ({
  timezone: b.settings.timezone, collection: b.settings.collection_offered, delivery: b.settings.delivery_offered,
  preparation: b.settings.preparation_minutes == null ? '' : String(b.settings.preparation_minutes),
});

const BranchPanel: React.FC<BranchPanelProps> = ({ session, shopId, mine }) => {
  const { toast } = useToast();
  const { token: weespasToken } = useAuth();
  const canRead = permits(mine, OPS_PERMISSION.storefrontRead);
  const branch = useBranch(session, shopId, canRead);
  const save = useBranchChange(session, shopId);
  const [saving, setSaving] = useState<'profile' | 'hero' | 'location' | 'settings' | null>(null);
  // The forms start from what the server holds, follow it while untouched, and are never wiped while a
  // person is editing (hooks/useServerForm.ts); after a save they become the server's answer.
  const data = branch.data;
  const [profile, setProfile, acceptProfile] = useServerForm(data ? profileOf(data) : undefined);
  const [location, setLocation, acceptLocation] = useServerForm(data ? locationOf(data) : undefined);
  const [settings, setSettings, acceptSettings] = useServerForm(data ? settingsOf(data) : undefined);
  const [hero, setHero, acceptHero] = useServerForm(data ? heroOf(data) : undefined);

  if (!canRead) return <NotAllowed mine={mine} what="seeing this branch’s profile and settings" permission={OPS_PERMISSION.storefrontRead} />;
  if (branch.isLoading) return <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the branch…</p>;
  if (branch.isError || !data) return <OpsRefusal error={branch.error} lead="Couldn’t load the branch." />;
  if (!profile || !location || !settings || !hero) return null;

  const canProfile = permits(mine, OPS_PERMISSION.profileUpdate);
  const canLocation = permits(mine, OPS_PERMISSION.locationUpdate);
  const canSettings = permits(mine, OPS_PERMISSION.settingsManage);
  const busy = save.isPending;
  const failed = (which: typeof saving) => (save.isError && saving === which ? <OpsRefusal error={save.error} lead="Not saved." /> : null);
  const done = (what: string) => ({
    onSuccess: (answer: BranchOut | void) => {
      toast.success(`${what} saved.`);
      if (!answer) return;
      if (what === 'Profile') acceptProfile(profileOf(answer));
      else if (what === 'Storefront hero') acceptHero(heroOf(answer));
      else if (what === 'Location details') acceptLocation(locationOf(answer));
      else acceptSettings(settingsOf(answer));
    },
  });

  const submitProfile = (e: React.FormEvent) => {
    e.preventDefault();
    const body = changed(profile, profileOf(data));
    if (Object.keys(body).length === 0) return;
    setSaving('profile');
    const { name, ...rest } = body;
    // An emptied name is sent as it is: the backend's validation answers, not this form.
    save.mutate({ kind: 'profile', body: { ...rest, ...(name !== undefined ? { name: name ?? '' } : {}) } }, done('Profile'));
  };
  const heroDirty = JSON.stringify(heroBody(hero)) !== JSON.stringify(heroBody(heroOf(data)));
  const submitHero = () => {
    if (!heroDirty) return;
    setSaving('hero');
    save.mutate({ kind: 'profile', body: { hero_media: heroBody(hero) } }, done('Storefront hero'));
  };
  const submitLocation = (e: React.FormEvent) => {
    e.preventDefault();
    const body = changed(location, locationOf(data));
    if (Object.keys(body).length === 0) return;
    setSaving('location');
    save.mutate({ kind: 'location', body }, done('Location details'));
  };
  const submitSettings = (e: React.FormEvent) => {
    e.preventDefault();
    const before = settingsOf(data);
    const body: BranchSettingsPatch = {};
    if (settings.timezone !== before.timezone) body.timezone = settings.timezone.trim();
    if (settings.collection !== before.collection) body.collection_offered = settings.collection;
    if (settings.delivery !== before.delivery) body.delivery_offered = settings.delivery;
    if (settings.preparation !== before.preparation) {
      body.preparation_minutes = settings.preparation.trim() === '' ? null : Number(settings.preparation);
    }
    if (Object.keys(body).length === 0) return;
    setSaving('settings');
    save.mutate({ kind: 'settings', body }, done('Settings'));
  };

  const P = (k: string) => ({ value: profile[k], onChange: (v: string) => setProfile({ ...profile, [k]: v }), disabled: !canProfile || busy });
  const L = (k: string) => ({ value: location[k], onChange: (v: string) => setLocation({ ...location, [k]: v }), disabled: !canLocation || busy });

  return (
    <section className="team__panel" aria-labelledby="ops-branch-h" data-testid="branch-panel">
      <div className="team__panel-head"><h2 id="ops-branch-h">Branch</h2></div>
      <OpenStatus status={data.status} />

      <form className="ops__form" onSubmit={submitProfile} aria-labelledby="ops-profile-h" data-testid="branch-profile-form">
        <h3 id="ops-profile-h">Profile</h3>
        <div className="ops__row">
          <OpsField id="branch-name" label="Shop name" maxLength={160} required {...P('name')} />
          <OpsField id="branch-contact" label="Public contact" hint="optional" maxLength={255} {...P('contact')} />
          <div className="seller-field">
            <label htmlFor="branch-category">Shop category</label>
            <select id="branch-category" value={profile.category} disabled={!canProfile || busy}
                    onChange={(e) => setProfile({ ...profile, category: e.target.value })}>
              <option value="">Not set</option>
              {CATEGORY_SLUGS.map((slug) => <option key={slug} value={slug}>{categoryLabel(slug)}</option>)}
              {profile.category && !CATEGORY_SLUGS.includes(profile.category) && <option value={profile.category}>{profile.category}</option>}
            </select>
          </div>
        </div>
        <div className="seller-field">
          <label htmlFor="branch-description">About <span className="seller-field__hint">(up to 200 words)</span></label>
          <textarea id="branch-description" className="seller-field__textarea" maxLength={4000} value={profile.description}
                    disabled={!canProfile || busy} onChange={(e) => setProfile({ ...profile, description: e.target.value })} />
        </div>
        <p className="team__note">
          Shareable address: {data.profile.handle ? <code className="team__id">/shop/@{data.profile.handle}</code> : 'not claimed'} — not changed here.
        </p>
        {canProfile
          ? <div className="ops__actions"><button type="submit" className="seller-btn seller-btn--primary" disabled={busy} data-testid="branch-profile-save">Save profile</button></div>
          : <p className="team__note" data-testid="branch-profile-readonly">Your role here does not include changing the profile.</p>}
        {failed('profile')}
      </form>

      {canProfile && (
        <ShopHeroEditor slides={hero} onChange={setHero} onSave={submitHero} dirty={heroDirty} busy={busy}
                        weespasToken={weespasToken} refusal={failed('hero')} />
      )}

      <form className="ops__form" onSubmit={submitLocation} aria-labelledby="ops-location-h" data-testid="branch-location-form">
        <h3 id="ops-location-h">Where to find the shop</h3>
        <div className="ops__row">
          <OpsField id="branch-floor" label="Floor" maxLength={40} {...L('floor')} />
          <OpsField id="branch-unit" label="Unit" maxLength={40} {...L('unit')} />
          <OpsField id="branch-shop-number" label="Shop number" maxLength={40} {...L('shop_number')} />
          <OpsField id="branch-entrance" label="Entrance" maxLength={120} {...L('entrance')} />
        </div>
        <div className="seller-field">
          <label htmlFor="branch-wayfinding">Directions inside the building</label>
          <textarea id="branch-wayfinding" className="seller-field__textarea" maxLength={500} value={location.wayfinding}
                    disabled={!canLocation || busy} onChange={(e) => setLocation({ ...location, wayfinding: e.target.value })} />
        </div>
        <p className="team__note" data-testid="branch-building">
          Map point: {data.location.location_status}. Building: {data.location.wsp_id
            ? <><code className="team__id">{data.location.wsp_id}</code> ({data.location.building_identity_status ?? 'status unknown'})</>
            : 'none linked'}. The point and the building are not changed here.
        </p>
        {canLocation
          ? <div className="ops__actions"><button type="submit" className="seller-btn seller-btn--primary" disabled={busy} data-testid="branch-location-save">Save location details</button></div>
          : <p className="team__note">Your role here does not include changing the location details.</p>}
        {failed('location')}
      </form>

      <form className="ops__form" onSubmit={submitSettings} aria-labelledby="ops-settings-h" data-testid="branch-settings-form">
        <h3 id="ops-settings-h">Settings</h3>
        <div className="ops__row">
          <OpsField id="branch-timezone" label="Timezone" hint="e.g. Africa/Nairobi" value={settings.timezone} required
                    disabled={!canSettings || busy} onChange={(v) => setSettings({ ...settings, timezone: v })} />
          <OpsField id="branch-preparation" label="Preparation time" hint="minutes; empty = not stated" type="number" min={0} max={10080}
                    value={settings.preparation} disabled={!canSettings || busy}
                    onChange={(v) => setSettings({ ...settings, preparation: v })} />
        </div>
        <div className="ops__actions">
          <label className="seller-toggle">
            <input type="checkbox" checked={settings.collection} disabled={!canSettings || busy} data-testid="branch-collection"
                   onChange={(e) => setSettings({ ...settings, collection: e.target.checked })} />
            Collection offered
          </label>
          <label className="seller-toggle">
            <input type="checkbox" checked={settings.delivery} disabled={!canSettings || busy} data-testid="branch-delivery"
                   onChange={(e) => setSettings({ ...settings, delivery: e.target.checked })} />
            Delivery offered
          </label>
        </div>
        <p className="team__note">No delivery charge exists, and no payment is taken through these settings.</p>
        {canSettings
          ? <div className="ops__actions"><button type="submit" className="seller-btn seller-btn--primary" disabled={busy} data-testid="branch-settings-save">Save settings</button></div>
          : <p className="team__note">Your role here does not include changing the settings.</p>}
        {failed('settings')}
      </form>
    </section>
  );
};

export default BranchPanel;
