// Content for Leaflet popups and tooltips, built as DOM nodes — never as HTML strings.
//
// Leaflet's bindPopup / bindTooltip / setContent accept a string OR an element. A string is
// parsed as HTML, so any listing field interpolated into one (a title, an address, a
// currency) is an injection point: a stored cross-site-scripting hole that runs for everyone
// who opens the map, in a page whose session token is readable by script. Passing an element
// whose text was set through `textContent` closes that completely — the browser never parses
// the value, so there is nothing to escape and nothing to get wrong.
//
// Rule for this directory: Leaflet content is ALWAYS an element from this module (or a
// function returning one). `htmlSinks.test.ts` enforces that every bindPopup / bindTooltip /
// setContent call in the application passes one of the builders below.
import type { Property } from '../../types/propertyApi';
import { formatPrice } from '../../utils/format';
import { trustedMediaUrl } from '../../utils/media';

/** An element whose only content is `text`, as text. `text` is never parsed as markup. */
export function textElement<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  text: unknown,
  className?: string,
): HTMLElementTagNameMap[K] {
  const el = document.createElement(tag);
  if (className) el.className = className;
  el.textContent = text == null ? '' : String(text);
  return el;
}

/**
 * The image to show in a popup: an absolute http(s) URL on an origin this application serves
 * media from, or `undefined` for "no image".
 *
 * A popup image is requested as soon as the pin is opened, so its URL decides which server
 * learns the viewer's IP address. Listing data must not get to choose that: only the page's
 * own origin, the backend (where `/uploads/...` lives) and origins named in VITE_MEDIA_ORIGINS
 * are loaded — see `trustedMediaUrl`. Anything else (another host, a lookalike host, embedded
 * credentials, `javascript:` / `data:` / any non-http scheme, an unparsable value) is "no image".
 */
export function popupImageUrl(raw: unknown): string | undefined {
  return trustedMediaUrl(raw);
}

/**
 * The popup's image slot: the listing photo, or the initial-letter placeholder when there is
 * no photo or its URL is refused.
 *
 * This is the ONLY place map content creates an <img> or assigns a `src`, and the URL it
 * assigns always comes from `popupImageUrl` (`htmlSinks.test.ts` holds both). The URL is set
 * as a DOM property, never written into markup.
 */
function popupImage(rawUrl: unknown, title: string | null): HTMLElement {
  const url = popupImageUrl(rawUrl);
  if (!url) {
    return textElement('div', title == null ? 'W' : title.slice(0, 1), 'map-popup__image map-popup__image--placeholder');
  }
  const img = document.createElement('img');
  img.className = 'map-popup__image';
  // Defence in depth only, and set before `src` so it governs the request: the image host is
  // not told which page (which listing search) the viewer was on. It does NOT hide the
  // viewer's IP address — the origin check above is what keeps untrusted hosts out.
  img.setAttribute('referrerpolicy', 'no-referrer');
  img.src = url;
  img.alt = title ?? '';
  return img;
}

export interface PropertyPopupActions {
  onSelect: (property: Property) => void;
  /** Omit to leave the "Get directions" button out. */
  onGetDirections?: (property: Property) => void;
}

function actionButton(className: string, label: string, onClick: () => void): HTMLButtonElement {
  const button = textElement('button', label, className);
  button.type = 'button';
  button.addEventListener('click', onClick);
  return button;
}

/**
 * The listing popup shown from a map pin:
 *
 *   div.map-popup[data-property-id]
 *     img.map-popup__image  |  div.map-popup__image.map-popup__image--placeholder
 *     div.map-popup__body
 *       h4.map-popup__title
 *       p.map-popup__price
 *       span.map-popup__distance          (only when a numeric distance is known)
 *       div.map-popup__actions
 *         button.map-popup__cta           "View Details"
 *         button.map-popup__directions    "Get directions"   (only with onGetDirections)
 *
 * Same structure and class names as the markup this replaced (PropertyMap.css is unchanged);
 * every listing value is inserted as text or as a DOM property.
 */
export function buildPropertyPopup(property: Property, actions: PropertyPopupActions): HTMLDivElement {
  const title = property.title == null ? null : String(property.title);

  const root = document.createElement('div');
  root.className = 'map-popup';
  root.dataset.propertyId = String(property.id);

  root.appendChild(popupImage(property.main_image?.thumbnail_url, title));

  const body = document.createElement('div');
  body.className = 'map-popup__body';
  body.appendChild(textElement('h4', title, 'map-popup__title'));

  const priceText = property.price
    ? formatPrice(property.price, property.currency, property.listing_type)
    : 'Price on request';
  body.appendChild(textElement('p', priceText, 'map-popup__price'));

  if (typeof property.distance === 'number' && Number.isFinite(property.distance)) {
    body.appendChild(textElement('span', `${property.distance.toFixed(1)} km away`, 'map-popup__distance'));
  }

  const buttons = document.createElement('div');
  buttons.className = 'map-popup__actions';
  buttons.appendChild(actionButton('map-popup__cta', 'View Details', () => actions.onSelect(property)));
  // The pin sits at the FUZZED coordinate from the list payload (~1km blur) —
  // exact location is sold via the reveal flow, never painted on the open map.
  const { onGetDirections } = actions;
  if (onGetDirections) {
    buttons.appendChild(actionButton('map-popup__directions', 'Get directions', () => onGetDirections(property)));
  }
  body.appendChild(buttons);

  root.appendChild(body);
  return root;
}
