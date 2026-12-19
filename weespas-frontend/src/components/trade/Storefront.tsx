// Storefront — THE shop page (§8): the one place a customer visits a shop, sees its whole catalogue, fills a
// basket and places the order. Mounted by ShopPage under /shop/:key (canonical /shop/@<handle>, or a bare
// sellerId); the former separate basket page (/trade/shops/:shopId) now redirects here.
//
//   1. Hero — the Owner's advert space (images and / or videos, cross-faded; StorefrontHero) with the shop's
//      identity laid over it: logo, name, category, rating, followers, open-now, Follow and Chat.
//   2. Branches — a business with several shops shows one chip per shop; the basket is per shop.
//   3. Shop — the published items of the chosen shop with search, category chips, inline add / steppers, and
//      the "Your order" panel holding the whole checkout (ShopOrdering). Reviews sit in the second tab.
//
// §8.4 still holds: the storefront is a catalogue — no likes, comments or shares on this surface.
//
// Entry: exactly ONE of `sellerId` or `handle`. Both resolve to the SAME PublicStorefront DTO via distinct
// hooks; the other hook is disabled. The shop profile (banner, hero media, category, followers) is read once
// the storefront has named its shops.
import React, { useState } from 'react';
import { useShopProfile, useToggleShopFollow } from '../../hooks/useShopProfile';
import useSuccessFeedback from '../../hooks/useSuccessFeedback';
import { useStorefront, useStorefrontByHandle } from '../../hooks/useStorefront';
import { useSellerReviews } from '../../hooks/useSellerReviews';
import { useShopHeartbeat } from '../../hooks/useShopHeartbeat';
import { useShopFloorPresence } from '../../hooks/useShopFloorPresence';
import { usePublicHours } from '../../hooks/useShopOperations';
import ShopFloorLauncher from '../shopfloor/ShopFloorLauncher';
import { CATEGORY_META, CATEGORY_NEUTRAL_VAR } from '../../utils/categories';
import ShopAvatar from './ShopAvatar';
import StorefrontHero, { heroSlidesOf } from './storefront/StorefrontHero';
import ShopOrdering, { ShopFacts } from './storefront/ShopOrdering';
import { OpsRefusal } from './ops/OpsRefusal';
import type { CommerceSession, PublicStorefront, ReviewOut, ShopProfile } from '../../api/commerce';
import type { OpeningStatus } from '../../api/shopOperations';
import RadarLoader from '../ui/RadarLoader';
import './Storefront.css';
import './storefront/storefront.css';

type Tab = 'shop' | 'reviews';

// Discriminated input — TypeScript refuses a call that passes both or neither.
type StorefrontKey =
  | { sellerId: string; handle?: never }
  | { sellerId?: never; handle: string };

export interface StorefrontProps {
  session: CommerceSession | null;
  /** Which URL family the caller has — sellerId (legacy /shop/<sellerId>) or handle (canonical /shop/@<handle>). */
  entry: StorefrontKey;
  /** The shop (branch) to show, from the URL (`?branch=`); unknown or absent → the first shop. */
  branchId?: string | null;
  /** Asked when the customer picks another branch (the page keeps it in the URL). */
  onBranchChange?: (shopId: string) => void;
  /** Forwarded into the shop heartbeat so the seller's Viewing Card can say what is being looked at. */
  viewingListingId?: string | null;
}

const OpenPill: React.FC<{ status: OpeningStatus | undefined }> = ({ status }) => {
  if (!status) return null;
  const label = status.state === 'open' ? 'Open now' : status.state === 'closed' ? 'Closed now' : 'Hours not set';
  return <span className={`st-pill st-pill--${status.state}`} data-testid="storefront-open">{label}</span>;
};

// ─────────── identity (laid over the hero) ───────────
const Identity: React.FC<{
  storefront: PublicStorefront;
  shopName: string;
  profile: ShopProfile | undefined;
  status: OpeningStatus | undefined;
  canFollow: boolean;
  onToggleFollow: () => void;
  followPending: boolean;
  followConfirmed: boolean;
  chat: React.ReactNode;
}> = ({ storefront, shopName, profile, status, canFollow, onToggleFollow, followPending, followConfirmed, chat }) => {
  const meta = profile?.category ? CATEGORY_META[profile.category] : undefined;
  const followerCount = profile?.follower_count ?? 0;
  const following = profile?.following === true;
  const ratingLabel = storefront.rating != null
    ? `${storefront.rating.toFixed(1)} · ${storefront.review_count} review${storefront.review_count === 1 ? '' : 's'}`
    : 'No ratings yet';
  return (
    <header className="st-identity" data-testid="storefront-header">
      <ShopAvatar url={profile?.avatar_url ?? null} name={shopName} className="st-identity__avatar" />
      <div className="st-identity__text">
        <div className="st-identity__tags">
          {meta && (
            <span className="st-pill st-pill--category" style={{ ['--st-cat' as string]: `var(${meta.colorVar})` }} data-testid="storefront-category">
              {meta.label}
            </span>
          )}
          <OpenPill status={status} />
        </div>
        <h1 className="st-identity__name" data-testid="storefront-name">{shopName}</h1>
        <p className="st-identity__meta">
          <span data-testid="storefront-rating"><span aria-hidden="true">★ </span>{ratingLabel}</span>
          <span aria-hidden="true"> · </span>
          <span data-testid="storefront-followers">{followerCount} follower{followerCount === 1 ? '' : 's'}</span>
        </p>
      </div>
      <div className="st-identity__actions">
        {/* Follow only with a profile and a session: an anonymous viewer gets no dead button. */}
        {canFollow && profile ? (
          <button
            type="button"
            className={`st-follow${following ? ' st-follow--on' : ''}`}
            onClick={onToggleFollow}
            disabled={followPending}
            aria-pressed={following}
            aria-busy={followPending || undefined}
            data-feedback={followConfirmed ? 'success' : undefined}
            data-testid="storefront-follow"
          >
            {following ? 'Following' : 'Follow'}
          </button>
        ) : null}
        {chat}
      </div>
    </header>
  );
};

// ─────────── reviews ───────────
const ReviewsTab: React.FC<{ session: CommerceSession | null; sellerId: string }> = ({ session, sellerId }) => {
  const q = useSellerReviews(session, sellerId);
  if (q.isLoading) {
    return <div className="st-state" data-testid="storefront-reviews-loading"><RadarLoader size="sm" decorative inline />Loading reviews…</div>;
  }
  if (q.isError) return <div className="st-state" data-testid="storefront-reviews-error"><p>Couldn't load reviews.</p></div>;
  if (q.items.length === 0) return <div className="st-state" data-testid="storefront-reviews-empty"><p>No reviews yet.</p></div>;
  return (
    <div className="st-reviews" data-testid="storefront-reviews">
      <ul className="st-reviews__list">{q.items.map((r) => <ReviewRow key={r.id} review={r} />)}</ul>
      {q.hasNextPage ? (
        <button type="button" className="st-btn st-btn--ghost" disabled={q.isFetchingNextPage} onClick={() => q.fetchNextPage()} data-testid="storefront-reviews-more">
          {q.isFetchingNextPage ? 'Loading…' : 'Load more'}
        </button>
      ) : null}
    </div>
  );
};

const ReviewRow: React.FC<{ review: ReviewOut }> = ({ review }) => {
  const stars = '★★★★★'.slice(0, review.rating) + '☆☆☆☆☆'.slice(0, 5 - review.rating);
  return (
    <li className="st-review" data-testid="storefront-review">
      <div className="st-review__head">
        <span className="st-review__stars" aria-label={`${review.rating} out of 5`}>{stars}</span>
        <span className="st-review__date">{new Date(review.created_at).toLocaleDateString()}</span>
      </div>
      {review.body ? <p className="st-review__body">{review.body}</p> : null}
    </li>
  );
};

const Storefront: React.FC<StorefrontProps> = ({ session, entry, branchId = null, onBranchChange, viewingListingId = null }) => {
  const bySellerId = useStorefront(session, entry.sellerId ?? null);
  const byHandle = useStorefrontByHandle(session, entry.handle ?? null);
  const query = entry.sellerId != null ? bySellerId : byHandle;
  const shops = query.data?.shops ?? [];
  // The storefront answer lists only shops that have something on sale; a shop named in the URL (the old basket
  // address, a notification, a branch chip) is still THE shop of this page while its catalogue is empty — its
  // hours, ordering and shop floor are its own. The profile read below confirms it exists.
  // It is accepted only once its own profile says it belongs to THIS seller — a crafted `?branch=` can never put
  // another seller's shop under this storefront's name and rating.
  const listed = shops.find((s) => s.shop.id === branchId);
  const unlisted = !!query.data && !!branchId && !listed;
  const branchProfile = useShopProfile(session, unlisted ? branchId! : '', unlisted);
  const ownBranch = unlisted && branchProfile.data?.seller_id === query.data?.seller_id;
  const current = listed ?? (unlisted && (ownBranch || branchProfile.isLoading) ? undefined : shops[0]);
  const shopId = current?.shop.id ?? (ownBranch ? branchId : null);

  const profile = useShopProfile(session, shopId ?? '', !!shopId);
  const hours = usePublicHours(session, shopId ?? '', !!shopId);
  const toggleFollow = useToggleShopFollow(session, shopId ?? '');
  const canFollow = !!session && !!shopId;
  const followFeedback = useSuccessFeedback();
  const onToggleFollow = () => {
    if (!canFollow || toggleFollow.isPending) return;
    toggleFollow.mutate(undefined, { onSuccess: followFeedback.confirm });
  };

  // The seller's Viewing Card sees a live visitor while this page is open; a signed-in customer is on the
  // shop's digital floor (WP-C12) for as long as it stays open.
  useShopHeartbeat({ session, shopId, commerceUrl: session?.commerce_url ?? null, viewingListingId });
  useShopFloorPresence(session ? shopId : null);

  const [tab, setTab] = useState<Tab>('shop');

  if (query.isLoading) {
    return (
      <section className="storefront" aria-busy="true" data-testid="storefront-loading">
        <div className="st-skeleton st-skeleton--hero" />
        <div className="st-skeleton-row">
          {[0, 1, 2, 3].map((i) => <div key={i} className="st-skeleton st-skeleton--card" />)}
        </div>
      </section>
    );
  }

  if (query.isError || !query.data) {
    return (
      <section className="storefront" data-testid="storefront-error">
        <div className="st-state st-state--boxed"><p>We couldn't load this shop.</p></div>
      </section>
    );
  }

  const storefront = query.data;
  const shopName = current?.shop.name ?? profile.data?.name ?? storefront.display_name;
  const meta = profile.data?.category ? CATEGORY_META[profile.data.category] : undefined;
  const slides = heroSlidesOf(profile.data, profile.data?.banner_url);

  return (
    <section className="storefront" data-testid="storefront">
      <StorefrontHero slides={slides} tint={`var(${meta?.colorVar ?? CATEGORY_NEUTRAL_VAR})`}>
        <Identity
          storefront={storefront}
          shopName={shopName}
          profile={profile.data}
          status={hours.data?.status}
          canFollow={canFollow}
          onToggleFollow={onToggleFollow}
          followPending={toggleFollow.isPending}
          followConfirmed={followFeedback.active}
          chat={session ? <ShopFloorLauncher shopId={shopId} className="st-identity__chat" /> : null}
        />
      </StorefrontHero>

      {(profile.data?.description || hours.data) && (
        <div className="st-about">
          {profile.data?.description && <p className="st-about__text" data-testid="storefront-description">{profile.data.description}</p>}
          {hours.data && <ShopFacts hours={hours.data} />}
        </div>
      )}

      <div className="st-bar">
        <div className="st-tabs" role="tablist" aria-label="Storefront sections">
          <button type="button" role="tab" id="storefront-tab-shop" aria-selected={tab === 'shop'} aria-controls="storefront-panel-shop"
                  className="st-tab" onClick={() => setTab('shop')} data-testid="storefront-tab-shop">
            Shop
          </button>
          <button type="button" role="tab" id="storefront-tab-reviews" aria-selected={tab === 'reviews'} aria-controls="storefront-panel-reviews"
                  className="st-tab" onClick={() => setTab('reviews')} data-testid="storefront-tab-reviews">
            Reviews{storefront.review_count ? <span className="st-tab__count">{storefront.review_count}</span> : null}
          </button>
        </div>
        {shops.length > 1 && (
          <div className="st-branches" role="group" aria-label="Branches" data-testid="storefront-branches">
            {shops.map(({ shop }) => (
              <button key={shop.id} type="button" className="st-chip" aria-pressed={shop.id === shopId}
                      onClick={() => onBranchChange?.(shop.id)} data-testid="storefront-branch">
                {shop.name}
              </button>
            ))}
          </div>
        )}
      </div>

      {tab === 'shop' ? (
        <div role="tabpanel" id="storefront-panel-shop" aria-labelledby="storefront-tab-shop">
          {!session && <div className="st-state st-state--boxed" data-testid="storefront-signin">Sign in to see this shop’s items and order from it.</div>}
          {session && shopId && hours.isLoading && <p className="st-state" role="status"><RadarLoader size="sm" decorative inline />Loading the shop…</p>}
          {session && shopId && hours.isError && <OpsRefusal error={hours.error} lead="This shop’s items cannot be shown." />}
          {session && shopId && hours.data && <ShopOrdering key={shopId} session={session} shopId={shopId} hours={hours.data} />}
          {session && !shopId && <div className="st-state st-state--boxed" data-testid="storefront-catalogue-empty">This business has no shop open to customers.</div>}
        </div>
      ) : (
        <div role="tabpanel" id="storefront-panel-reviews" aria-labelledby="storefront-tab-reviews">
          <ReviewsTab session={session} sellerId={storefront.seller_id} />
        </div>
      )}
    </section>
  );
};

export default Storefront;
