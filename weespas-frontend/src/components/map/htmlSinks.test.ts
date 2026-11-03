// A tripwire, not a proof: fails if application source (re)introduces a way to turn a string
// into markup. The repo has no ESLint config to carry a rule like this, so it lives here as a
// test. Every listed construct has a safe alternative that is already in use:
//
//   * React text / attributes ({value})                    instead of dangerouslySetInnerHTML
//   * components/map/popupContent.ts (DOM nodes, textContent) for Leaflet popups and tooltips
//   * utils/safeUrl.ts                                       before opening an API-supplied URL
//
// If one of these is genuinely needed, add the file to REVIEWED with the reason — after a
// security review of where its input comes from.
import { describe, it, expect } from 'vitest';

const sources = import.meta.glob('/src/**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true }) as Record<
  string,
  string
>;

/** path → reason. Empty on purpose. */
const REVIEWED: Record<string, string> = {};

const RULES: ReadonlyArray<readonly [name: string, pattern: RegExp, instead: string]> = [
  ['dangerouslySetInnerHTML', /dangerouslySetInnerHTML/, 'render the value as React text'],
  ['innerHTML / outerHTML assignment', /\.(innerHTML|outerHTML)\s*\+?=/, 'use textContent or build DOM nodes'],
  ['insertAdjacentHTML', /insertAdjacentHTML\s*\(/, 'use insertAdjacentText or build DOM nodes'],
  ['document.write', /document\.write(ln)?\s*\(/, 'build DOM nodes'],
  ['createContextualFragment', /createContextualFragment\s*\(/, 'build DOM nodes'],
  ['DOMParser', /new\s+DOMParser\s*\(/, 'build DOM nodes'],
  ['iframe srcdoc', /srcdoc\s*=|srcDoc\s*=/, 'do not render API data into srcdoc'],
  ['eval / new Function', /\beval\s*\(|new\s+Function\s*\(/, 'no dynamic code'],
  [
    'Leaflet content given as a string',
    // bindPopup(`…`) / bindTooltip('…') / setContent("…") — a string or template literal as the
    // first argument is parsed as HTML by Leaflet.
    /\.(bindPopup|bindTooltip|setContent|setPopupContent|setTooltipContent)\(\s*[`'"]/,
    'pass an element from components/map/popupContent.ts',
  ],
  [
    'Leaflet divIcon with html',
    /divIcon\s*\(\s*\{[^}]*\bhtml\s*:/s,
    'pass an HTMLElement as html, or use className-only icons',
  ],
  [
    'window.open with an API-supplied URL',
    /window\.open\(\s*[a-zA-Z_$][\w$]*\.[\w$.]*(url|href|link)\b/i,
    'use openDirections / safeHttpUrl from utils/safeUrl.ts',
  ],
];

/** Drop comments so prose ABOUT these constructs (like this file's) does not trip the rules. */
function stripComments(code: string): string {
  return code
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:'"`\\])\/\/[^\n]*/g, '$1');
}

const appFiles = Object.entries(sources).filter(
  ([path]) => !/\.test\.tsx?$/.test(path) && !path.startsWith('/src/test-utils/') && path !== '/src/setupTests.ts',
);

describe('application source has no string-to-markup sinks', () => {
  it('scans the whole application', () => {
    expect(appFiles.length).toBeGreaterThan(200);
    expect(appFiles.map(([path]) => path)).toEqual(
      expect.arrayContaining([
        '/src/components/map/PropertyMap.tsx',
        '/src/components/map/PropertyLocationMap.tsx',
        '/src/components/map/BuildingConfirmMap.tsx',
        '/src/App.tsx',
      ]),
    );
  });

  it.each(RULES)('%s', (name, pattern, instead) => {
    const offenders = appFiles
      .filter(([path, code]) => !(path in REVIEWED) && pattern.test(stripComments(code)))
      .map(([path]) => path);
    expect(offenders, `${name} — ${instead}`).toEqual([]);
  });

  it('the rules themselves catch the code this replaced', () => {
    const before = [
      'L.marker(p).bindPopup(`<strong>${address}</strong>`, { maxWidth: 220 })',
      "group.bindTooltip(`${tierTxt} · ${describe(c)}`, { direction: 'top' })",
      "if (coords) window.open(coords.directions_url, '_blank', 'noopener,noreferrer');",
      '<div dangerouslySetInnerHTML={{ __html: property.description }} />',
      'el.innerHTML = property.title;',
      "L.divIcon({ className: 'pin', html: `<b>${property.title}</b>` })",
    ];
    for (const line of before) {
      expect(RULES.some(([, pattern]) => pattern.test(stripComments(line))), line).toBe(true);
    }
    // …and do not fire on the safe forms now in use.
    const after = [
      "L.marker(p).bindPopup(textElement('strong', address), { maxWidth: 220 })",
      '.bindPopup(() => buildPropertyPopup(property, { onSelect, onGetDirections }), {',
      'if (coords) openDirections(coords);',
      "window.open(`${API_BASE}/auth/google`, '_self');",
      "window.open(url, '_blank', 'noopener,noreferrer');",
    ];
    for (const line of after) {
      expect(RULES.some(([, pattern]) => pattern.test(stripComments(line))), line).toBe(false);
    }
  });
});

// Same idea, for images. A popup image is requested the moment the pin is opened, so whoever
// chooses its URL chooses which server learns the viewer's IP address. Map content may load an
// image in exactly one place — `popupImage` in popupContent.ts — and only with a URL that came
// back from `popupImageUrl` (trusted origins only; see utils/media.ts `trustedMediaUrl`).
const IMAGE_SINKS: ReadonlyArray<readonly [name: string, pattern: RegExp]> = [
  ['an <img> element', /createElement\(\s*['"`](img|picture|source|video|audio|iframe|object|embed)['"`]|new\s+Image\s*\(|<(img|picture|source|video|audio|iframe|object|embed)\b/],
  ['a src / srcset assignment', /\.(src|srcset|poster)\s*=[^=]|setAttribute\(\s*['"`](src|srcset|poster|style)['"`]/],
  ['a CSS image', /backgroundImage|\.background\s*=[^=]|cssText|url\(/],
];

describe('map content loads images only through the trusted-origin check', () => {
  const mapFiles = appFiles.filter(([path]) => path.startsWith('/src/components/map/'));
  const popupContent = stripComments(sources['/src/components/map/popupContent.ts']);

  it.each(IMAGE_SINKS)('%s appears nowhere in components/map except popupContent.ts', (_name, pattern) => {
    expect(mapFiles.length).toBeGreaterThanOrEqual(4);
    const offenders = mapFiles
      .filter(([path, code]) => path !== '/src/components/map/popupContent.ts' && pattern.test(stripComments(code)))
      .map(([path]) => path);
    expect(offenders, 'build the image with buildPropertyPopup / popupImage in popupContent.ts').toEqual([]);
  });

  it('popupContent.ts creates one <img>, and its src is the checked URL', () => {
    expect(popupContent.match(/createElement\(\s*['"`]img['"`]\s*\)/g)).toHaveLength(1);
    expect(popupContent.match(/\.(src|srcset|poster)\s*=[^=]/g)).toHaveLength(1);
    expect(IMAGE_SINKS[2][1].test(popupContent)).toBe(false);
    // The one assignment, and where its value comes from.
    expect(popupContent).toMatch(/const url = popupImageUrl\(rawUrl\);/);
    expect(popupContent).toMatch(/img\.src = url;/);
    expect(popupContent).toMatch(/export function popupImageUrl\(raw: unknown\): string \| undefined \{\s*return trustedMediaUrl\(raw\);\s*\}/);
    // The resolver that lets any http(s) host through is not used for map content.
    expect(popupContent).not.toMatch(/resolveMediaUrl/);
  });

  it('marker icons are bundled assets, not URLs from listing data', () => {
    for (const [path, code] of mapFiles) {
      for (const [, value] of stripComments(code).matchAll(/\b(?:iconUrl|iconRetinaUrl|shadowUrl)\s*:\s*([^,}\n]+)/g)) {
        expect(value.trim(), path).toMatch(/^marker(Icon|Icon2x|Shadow)$/);
      }
    }
  });

  it('the rules themselves catch a direct image load', () => {
    const bypasses = [
      "const img = document.createElement('img');",
      'img.src = property.main_image.thumbnail_url;',
      "img.setAttribute('src', resolveMediaUrl(url));",
      'new Image().src = url;',
      'el.style.backgroundImage = `url(${url})`;',
      '<img src={resolveMediaUrl(property.main_image?.thumbnail_url)} />',
    ];
    for (const line of bypasses) {
      expect(IMAGE_SINKS.some(([, pattern]) => pattern.test(stripComments(line))), line).toBe(true);
    }
    const fine = [
      "group.bindTooltip(textElement('span', label), { direction: 'top', sticky: true });",
      'if (img.src === other) return;',
      "import markerIcon from 'leaflet/dist/images/marker-icon.png';",
    ];
    for (const line of fine) {
      expect(IMAGE_SINKS.some(([, pattern]) => pattern.test(stripComments(line))), line).toBe(false);
    }
  });
});
