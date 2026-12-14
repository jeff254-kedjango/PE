/* ==========================================================================
   MOBILE ADVERT STACK — the home page's featured listings on a phone.
   PropertyGallery renders this INSTEAD of its hero + strip below 768px; the
   tablet / desktop gallery is untouched.

   One full-width, image-led card at a time with the next card layered behind it.
   - Auto-advances to the left every AUTOPLAY_MS — only while the stack is on
     screen, the tab is visible, nobody is touching it, the details panel is
     closed, the user has not paused it, and the OS does not ask for reduced
     motion. Otherwise NO timer exists (one setTimeout at most, never an rAF loop).
   - Swipe left = next listing. Swipe right = open this listing's details.
     Tap / "More info" = open details. Closing details comes back to the same
     card: the position lives here, and this component stays mounted under the
     details panel.
   - Media is the listing's own (TrustedImage, same policy as everywhere); a
     listing whose image is refused or missing shows the honest unavailable state.
   ========================================================================== */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { Property } from '../../types/propertyApi';
import { formatPrice } from '../../utils/format';
import { trustedMediaUrl } from '../../utils/media';
import Icon from '../ui/Icon';
import TrustedImage, { type TrustedImageCandidate } from '../ui/TrustedImage';
import MediaUnavailable from '../ui/MediaUnavailable';
import { useMediaQuery } from '../../hooks/useMediaQuery';
import { AUTOPLAY_MS, SWIPE_PX } from './mobileAdvert';
import './MobileAdvertStack.css';

/** Leave animation length — must match .mad__card transition in the CSS. */
const LEAVE_MS = 320;

interface MobileAdvertStackProps {
  items: Property[];
  onOpen: (property: Property) => void;
  /** The details panel is open (autoplay holds while it is). */
  detailsOpen: boolean;
  eyebrow: string;
}

function cardImage(property: Property): { src: string; srcSet?: TrustedImageCandidate[] } | null {
  const img = property.main_image ?? property.images?.[0];
  if (!img) return null;
  const full = trustedMediaUrl(img.url);
  const thumb = trustedMediaUrl(img.thumbnail_url);
  if (full && thumb && full !== thumb) {
    return { src: full, srcSet: [{ src: thumb, descriptor: '200w' }, { src: full, descriptor: '600w' }] };
  }
  const src = full || thumb;
  return src ? { src } : null;
}

function locationOf(property: Property): string {
  const parts = [property.address?.location_name ?? property.location_name, property.address?.city]
    .filter((part): part is string => !!part);
  return Array.from(new Set(parts)).join(', ');
}

/** True while the element is at least partly on screen. Without IntersectionObserver, assume it is. */
function useOnScreen(ref: React.RefObject<HTMLElement>): boolean {
  const [onScreen, setOnScreen] = useState(true);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof IntersectionObserver === 'undefined') return;
    const io = new IntersectionObserver(([entry]) => setOnScreen(entry.isIntersecting), { threshold: 0.2 });
    io.observe(el);
    return () => io.disconnect();
  }, [ref]);
  return onScreen;
}

function usePageVisible(): boolean {
  const [visible, setVisible] = useState(() => typeof document === 'undefined' || !document.hidden);
  useEffect(() => {
    const onChange = () => setVisible(!document.hidden);
    document.addEventListener('visibilitychange', onChange);
    return () => document.removeEventListener('visibilitychange', onChange);
  }, []);
  return visible;
}

const PauseGlyph = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
    <rect x="6" y="5" width="4" height="14" rx="1" fill="currentColor" />
    <rect x="14" y="5" width="4" height="14" rx="1" fill="currentColor" />
  </svg>
);

const PlayGlyph = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
    <path d="M8 5.5v13a1 1 0 0 0 1.52.85l10.4-6.5a1 1 0 0 0 0-1.7L9.52 4.65A1 1 0 0 0 8 5.5Z" fill="currentColor" />
  </svg>
);

interface CardProps {
  property: Property;
  role: 'current' | 'next' | 'leaving';
  onOpen?: () => void;
  position?: string;
  style?: React.CSSProperties;
}

const AdvertCard = React.forwardRef<HTMLElement, CardProps>(function AdvertCard({ property, role, onOpen, position, style }, ref) {
  const image = cardImage(property);
  const location = locationOf(property);
  const interactive = role === 'current';
  const unavailable = <MediaUnavailable kind="image" label={property.title} className="mad__unavailable" />;
  const body = (
    <>
      <span className="mad__media-box">
        {image ? (
          <TrustedImage
            className="mad__media"
            src={image.src}
            srcSet={image.srcSet}
            sizes="100vw"
            alt={property.main_image?.alt_text ?? property.title}
            loading="eager"
            decoding="async"
            fallback={unavailable}
          />
        ) : unavailable}
        {property.listing_type && (
          <span className={`mad__type mad__type--${property.listing_type}`}>For {property.listing_type}</span>
        )}
      </span>
      <span className="mad__info">
        <span className="mad__meta">
          {property.category && <span className="mad__category">{property.category}</span>}
          {position && <span className="mad__position">{position}</span>}
        </span>
        <span className="mad__title">{property.title}</span>
        {location && (
          <span className="mad__location">
            <Icon name="mapPin" size={14} />
            <span>{location}</span>
          </span>
        )}
        <span className="mad__foot">
          {property.price ? (
            <span className="mad__price">{formatPrice(property.price, property.currency, property.listing_type)}</span>
          ) : <span />}
          <span className="mad__more" aria-hidden="true">
            More info
            <Icon name="chevronRight" size={14} />
          </span>
        </span>
      </span>
    </>
  );
  return (
    <article
      ref={ref}
      className={`mad__card mad__card--${role}`}
      style={style}
      aria-hidden={interactive ? undefined : true}
      data-property-id={property.id}
      {...(interactive ? {} : { inert: '' as unknown as boolean })}
    >
      {interactive ? (
        <button type="button" className="mad__open" onClick={onOpen} aria-describedby="mad-hint">
          <span className="mad__sr">Open details: </span>
          {body}
        </button>
      ) : (
        <div className="mad__open">{body}</div>
      )}
    </article>
  );
});

const MobileAdvertStack: React.FC<MobileAdvertStackProps> = ({ items, onOpen, detailsOpen, eyebrow }) => {
  const count = items.length;
  const [index, setIndex] = useState(0);
  // The card animating out to the left, and where it starts from (the drag offset of a swipe).
  const [leaving, setLeaving] = useState<{ id: string; from: number } | null>(null);
  const reducedMotion = useMediaQuery('(prefers-reduced-motion: reduce)');
  // The user's own choice. Starts "playing" unless the OS asks for reduced motion.
  const [playing, setPlaying] = useState(() => !reducedMotion);
  const [touching, setTouching] = useState(false);
  const rootRef = useRef<HTMLElement>(null);
  const cardRef = useRef<HTMLElement>(null);
  const onScreen = useOnScreen(rootRef);
  const pageVisible = usePageVisible();

  // Keep the position valid if the list changes (a refetch for a new location).
  useEffect(() => {
    if (count > 0 && index >= count) setIndex(index % count);
  }, [count, index]);

  // If the OS switches to reduced motion while playing, stop.
  useEffect(() => {
    if (reducedMotion) setPlaying(false);
  }, [reducedMotion]);

  const current = count > 0 ? items[index % count] : undefined;
  const next = count > 1 ? items[(index + 1) % count] : undefined;

  // Advance one card to the left. The current card leaves (CSS transition), the card behind
  // comes forward; with reduced motion it is an instant swap.
  const advance = useCallback((from = 0) => {
    if (count < 2) return;
    setIndex((i) => {
      if (!reducedMotion) setLeaving({ id: items[i % count].id, from });
      return (i + 1) % count;
    });
  }, [count, items, reducedMotion]);

  // Clear the leaving card once its transition is over (one short timeout, not a loop).
  useEffect(() => {
    if (!leaving) return;
    const t = window.setTimeout(() => setLeaving(null), LEAVE_MS + 40);
    return () => window.clearTimeout(t);
  }, [leaving]);

  // Autoplay: ONE pending timeout, only while every condition holds; re-armed after each move.
  const autoplay = playing && !reducedMotion && !touching && !detailsOpen && onScreen && pageVisible && count > 1;
  useEffect(() => {
    if (!autoplay) return;
    const t = window.setTimeout(() => advance(), AUTOPLAY_MS);
    return () => window.clearTimeout(t);
  }, [autoplay, index, advance]);

  const open = useCallback(() => {
    if (current) onOpen(current);
  }, [current, onOpen]);

  // ── Touch: horizontal drags are ours (touch-action: pan-y keeps vertical scroll native). ──
  const start = useRef<{ x: number; y: number } | null>(null);
  const dx = useRef(0);
  const axis = useRef<'x' | 'y' | null>(null);
  const suppressClick = useRef(false);

  const setDrag = (px: number | null) => {
    const el = cardRef.current;
    if (!el) return;
    if (px === null) {
      el.classList.remove('mad__card--dragging');
      el.style.removeProperty('--mad-drag');
      el.style.removeProperty('--mad-tilt');
    } else {
      el.classList.add('mad__card--dragging');
      el.style.setProperty('--mad-drag', `${px}px`);
      el.style.setProperty('--mad-tilt', `${(px / 40).toFixed(2)}deg`);
    }
  };

  const onTouchStart = (e: React.TouchEvent) => {
    const t = e.touches[0];
    start.current = { x: t.clientX, y: t.clientY };
    dx.current = 0;
    axis.current = null;
    setTouching(true);
  };

  const onTouchMove = (e: React.TouchEvent) => {
    if (!start.current) return;
    const t = e.touches[0];
    const mx = t.clientX - start.current.x;
    const my = t.clientY - start.current.y;
    if (!axis.current && (Math.abs(mx) > 8 || Math.abs(my) > 8)) axis.current = Math.abs(mx) > Math.abs(my) ? 'x' : 'y';
    if (axis.current !== 'x') return;
    dx.current = mx;
    if (!reducedMotion) setDrag(mx);
  };

  const endTouch = () => {
    const moved = dx.current;
    const horizontal = axis.current === 'x';
    start.current = null;
    axis.current = null;
    dx.current = 0;
    setDrag(null);
    setTouching(false);
    if (!horizontal) return;
    // A drag is never also a tap.
    suppressClick.current = true;
    window.setTimeout(() => { suppressClick.current = false; }, 0);
    if (moved <= -SWIPE_PX) advance(reducedMotion ? 0 : moved);
    else if (moved >= SWIPE_PX) open();
  };

  const onCardClick = () => {
    if (suppressClick.current) return;
    open();
  };

  if (!current) return null;

  const position = `${(index % count) + 1} of ${count}`;
  const leavingCard = leaving ? items.find((p) => p.id === leaving.id) : undefined;
  // With two listings the card behind IS the one leaving: show it behind once it has left.
  const showNext = next && next.id !== current.id && next.id !== leaving?.id;

  return (
    <section
      ref={rootRef}
      className="mad"
      aria-roledescription="carousel"
      aria-label={eyebrow}
      data-autoplay={autoplay ? 'on' : 'off'}
    >
      <div className="mad__head">
        <span className="mad__eyebrow">{eyebrow}</span>
        {count > 1 && (
          <div className="mad__controls">
            <button
              type="button"
              className="mad__ctl"
              onClick={() => setPlaying((p) => !p)}
              aria-pressed={!playing}
              aria-label={playing ? 'Pause featured listings' : 'Play featured listings'}
              data-testid="mad-toggle"
            >
              {playing ? <PauseGlyph /> : <PlayGlyph />}
            </button>
            <button
              type="button"
              className="mad__ctl"
              onClick={() => advance()}
              aria-label="Next featured listing"
              data-testid="mad-next"
            >
              <Icon name="chevronRight" size={16} />
            </button>
          </div>
        )}
      </div>

      <div
        className="mad__stage"
        aria-live={autoplay ? 'off' : 'polite'}
        onTouchStart={onTouchStart}
        onTouchMove={onTouchMove}
        onTouchEnd={endTouch}
        onTouchCancel={endTouch}
      >
        {/* DOM order is stable (leaving, current, next) so the card behind keeps its node when it
            comes forward and its transform transitions; stacking is set by z-index in the CSS. */}
        {leavingCard && leaving && (
          <AdvertCard
            key={`${leavingCard.id}-leaving`}
            property={leavingCard}
            role="leaving"
            style={{ ['--mad-from' as string]: `${leaving.from}px` }}
          />
        )}
        <AdvertCard
          key={current.id}
          ref={cardRef}
          property={current}
          role="current"
          onOpen={onCardClick}
          position={count > 1 ? position : undefined}
        />
        {showNext && <AdvertCard key={next.id} property={next} role="next" />}
      </div>

      <p className="mad__hint" id="mad-hint">
        {count > 1 ? (
          <>
            <span className="mad__hint-item"><Icon name="chevronLeft" size={14} />Swipe left for the next listing</span>
            <span className="mad__hint-item">Swipe right for details<Icon name="chevronRight" size={14} /></span>
          </>
        ) : (
          <span className="mad__hint-item">Tap or swipe right for details<Icon name="chevronRight" size={14} /></span>
        )}
      </p>
    </section>
  );
};

export default MobileAdvertStack;
