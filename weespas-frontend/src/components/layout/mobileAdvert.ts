// Shared constants of the phone-only featured carousel (MobileAdvertStack), kept out of the
// component file so React Fast Refresh keeps working on it.

/** The project's phone breakpoint (PropertyDetails, MobileBottomNav): below it the featured listings
 *  are the stacked-card carousel; at 768px and up the gallery is unchanged. */
export const MOBILE_ADVERT_QUERY = '(max-width: 767px)';
/** Auto-advance interval of the stacked carousel. */
export const AUTOPLAY_MS = 6000;
/** Horizontal travel (px) that turns a drag into a swipe. */
export const SWIPE_PX = 56;
