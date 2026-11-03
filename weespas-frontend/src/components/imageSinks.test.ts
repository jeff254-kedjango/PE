// A tripwire for image loading, in the spirit of components/map/htmlSinks.test.ts.
//
// An image is requested the moment it is rendered, so whoever chooses its URL chooses which
// server learns the viewer's IP address. Every image URL this application shows comes from
// API data, so the rule is structural rather than per-call-site:
//
//   * the only <img> in application source is the one inside components/ui/TrustedImage.tsx,
//     which runs its `src` (and each srcSet candidate) through utils/media.ts `trustedMediaUrl`;
//   * map popups build their one image in components/map/popupContent.ts (DOM, same check);
//   * a <video poster> takes its value straight from `trustedMediaUrl(...)`;
//   * nothing sets an image through CSS or creates one imperatively;
//   * `resolveMediaUrl` — which passes ANY absolute http(s) URL through — is imported only by
//     the files that use it for VIDEO sources (video loading is deliberately unchanged).
//
// A new image path that skips the check fails here. If one of these constructs is genuinely
// needed, add the file to REVIEWED with the reason — after checking where its URL comes from.
import { describe, it, expect } from 'vitest';

const sources = import.meta.glob('/src/**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true }) as Record<
  string,
  string
>;

/** Drop comments so prose about these constructs does not trip the rules. */
function stripComments(code: string): string {
  return code
    .replace(/\{\/\*[\s\S]*?\*\/\}/g, '')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:'"`\\])\/\/[^\n]*/g, '$1');
}

const appFiles = Object.entries(sources)
  .filter(([path]) => !/\.test\.tsx?$/.test(path) && !path.startsWith('/src/test-utils/') && path !== '/src/setupTests.ts')
  .map(([path, code]) => [path, stripComments(code)] as const);

const TRUSTED_IMAGE = '/src/components/ui/TrustedImage.tsx';
const POPUP_CONTENT = '/src/components/map/popupContent.ts';

/** path → reason. Each entry was reviewed; keep the list short. */
const REVIEWED: Record<string, Record<string, string>> = {
  'an <img> (or other image-loading) element': {
    [TRUSTED_IMAGE]: 'the one <img>; its src is the result of trustedMediaUrl / localPreviewUrl',
  },
  'an image element created imperatively': {
    [POPUP_CONTENT]: 'the map popup image; src comes from popupImageUrl → trustedMediaUrl (see htmlSinks.test.ts)',
  },
  'a src / srcset assignment': {
    [POPUP_CONTENT]: 'same single assignment as above',
  },
};

const RULES: ReadonlyArray<readonly [name: string, pattern: RegExp, instead: string]> = [
  [
    'an <img> (or other image-loading) element',
    /<(img|picture|source|image|object|embed|iframe)\b/,
    'render <TrustedImage src={…} /> (components/ui/TrustedImage.tsx)',
  ],
  [
    'an image element created imperatively',
    /createElement\(\s*['"`](img|picture|source|image|object|embed|iframe)['"`]|new\s+Image\s*\(/,
    'render <TrustedImage /> or, for Leaflet content, use popupContent.ts',
  ],
  ['a src / srcset assignment', /\.(src|srcset)\s*=[^=]|setAttribute\(\s*['"`](src|srcset|poster)['"`]/, 'use <TrustedImage />'],
  ['a raw srcSet attribute', /\bsrcSet=\{?\s*[`'"]/, 'pass TrustedImage a list of { src, descriptor } candidates'],
  [
    'a <video poster> that is not checked',
    /\bposter=(?!\{trustedMediaUrl\()/,
    'write poster={trustedMediaUrl(rawUrl)}',
  ],
  [
    'an image set through CSS',
    /backgroundImage|background\s*:\s*[^,}]*url\(|listStyleImage|borderImage|maskImage|\bcontent\s*:\s*[`'"]?url\(|cssText/,
    'render <TrustedImage /> instead of a CSS image',
  ],
  ['an image preloaded or prefetched by hand', /rel=['"`]?(preload|prefetch)|as=['"`]image/, 'let <TrustedImage /> load it'],
];

// `resolveMediaUrl` has no origin check. These files use it for <video src> only.
const VIDEO_ONLY_RESOLVER_USERS = [
  '/src/components/property/PropertyDetails.tsx', // video-tour player
  '/src/components/shorts/ShortCard.tsx', // first-frame <video> still
  '/src/components/shorts/ShortItem.tsx', // the short's <video>
  '/src/components/trade/MediaCarousel.tsx', // a trade listing's video slide
  '/src/pages/AgentProfilePage.tsx', // agent short-video player
  '/src/utils/media.ts', // its definition
];

describe('application source loads images only through the trusted-origin check', () => {
  it('scans the whole application', () => {
    expect(appFiles.length).toBeGreaterThan(200);
    expect(appFiles.map(([path]) => path)).toEqual(
      expect.arrayContaining([TRUSTED_IMAGE, POPUP_CONTENT, '/src/components/listings/PropertyCard.tsx', '/src/App.tsx']),
    );
  });

  it.each(RULES)('%s', (name, pattern, instead) => {
    const reviewed = REVIEWED[name] ?? {};
    const offenders = appFiles.filter(([path, code]) => !(path in reviewed) && pattern.test(code)).map(([path]) => path);
    expect(offenders, `${name} — ${instead}`).toEqual([]);
    // A reviewed exception must still be real: a stale entry would hide a future offender.
    for (const path of Object.keys(reviewed)) {
      const code = appFiles.find(([p]) => p === path)?.[1];
      expect(code !== undefined && pattern.test(code), `${path} is listed as reviewed for "${name}" but no longer needs it`).toBe(true);
    }
  });

  it('TrustedImage renders exactly one <img>, and only with a checked URL', () => {
    const code = appFiles.find(([path]) => path === TRUSTED_IMAGE)![1];
    expect(code.match(/<img\b/g)).toHaveLength(1);
    // The URL is the policy's answer, and "no answer" returns before the <img> is reached.
    expect(code).toMatch(/const url = \(localPreview \? localPreviewUrl\(src\) : undefined\) \?\? trustedMediaUrl\(src\);\s*if \(!url\) return <>\{fallback\}<\/>;/);
    expect(code).toMatch(/src=\{url\}/);
    // src and srcSet come after the spread, so no prop can override them.
    expect(code).toMatch(/\{\.\.\.imgProps\}[\s\S]*src=\{url\}[\s\S]*srcSet=\{candidates/);
    expect(code).toMatch(/const candidateUrl = trustedMediaUrl\(candidate\);/);
    expect(code).not.toMatch(/resolveMediaUrl/);
  });

  it('resolveMediaUrl (no origin check) is imported only by the files that load VIDEO with it', () => {
    const users = appFiles.filter(([, code]) => /\bresolveMediaUrl\b/.test(code)).map(([path]) => path).sort();
    expect(users).toEqual([...VIDEO_ONLY_RESOLVER_USERS].sort());
  });

  it('in those files, resolveMediaUrl feeds a video source and nothing else', () => {
    for (const path of VIDEO_ONLY_RESOLVER_USERS.filter((p) => p !== '/src/utils/media.ts')) {
      const code = appFiles.find(([p]) => p === path)![1];
      const calls = [...code.matchAll(/resolveMediaUrl\(([^)]*)\)/g)].map((m) => m[1].trim());
      expect(calls.length, path).toBeGreaterThan(0);
      for (const arg of calls) {
        // Every argument is a video's URL (or the already-selected video URL / slide).
        expect(arg, `${path}: resolveMediaUrl(${arg})`).toMatch(
          /^(short\.video\.streaming_url \|\| short\.video\.url|video\.streaming_url \|\| video\.url|videoPlayerOpen|current)$/,
        );
      }
      expect(code, path).toMatch(/<video\b/);
    }
  });

  it('the rules themselves catch a direct image load, and leave the safe forms alone', () => {
    const bypasses = [
      '<img src={resolveMediaUrl(property.main_image?.thumbnail_url)} alt="" />',
      '<img src={user.avatar} />',
      '<picture><source srcSet={url} /></picture>',
      "const img = document.createElement('img');",
      'new Image().src = url;',
      'el.src = listing.media_urls[0];',
      "el.setAttribute('src', url);",
      '<TrustedImage src={a} srcSet={`${thumb} 200w, ${full} 600w`} />',
      '<video src={v} poster={poster} />',
      '<video src={v} poster={resolveMediaUrl(short.video.thumbnail_url)} />',
      '<div style={{ backgroundImage: `url(${banner})` }} />',
      "<div style={{ background: `url(${banner}) center` }} />",
      '<link rel="preload" as="image" href={hero} />',
      '<svg><image href={url} /></svg>',
    ];
    for (const line of bypasses) {
      expect(RULES.some(([, pattern]) => pattern.test(stripComments(line))), line).toBe(true);
    }
    const fine = [
      '<TrustedImage src={item.thumbnail_url} alt={item.title} loading="lazy" fallback={<span>?</span>} />',
      "<TrustedImage src={full} srcSet={[{ src: thumb, descriptor: '200w' }]} />",
      '<video src={videoSrc} poster={trustedMediaUrl(rawPoster)} preload={preload} muted />',
      '<span className="bcm__swatch" style={{ background: colorFor(c.danger_level) }} />',
      '{area && <polygon points={area} fill={`url(#spark-fill-${uid})`} />}',
      'const poster = trustedMediaUrl(short.video.thumbnail_url);',
      'if (img.src === other) return;',
      '<Icon name="image" size={20} />',
      "import markerIcon from 'leaflet/dist/images/marker-icon.png';",
      'posterFromVideo = false,',
    ];
    for (const line of fine) {
      expect(RULES.some(([, pattern]) => pattern.test(stripComments(line))), line).toBe(false);
    }
  });
});
