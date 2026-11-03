// Which image Content-Security-Policy a given Vite run ships — and whether it may be built at all.
//
// Build-time only: vite.config.ts calls this (it is never imported by application code). The
// policy text itself comes from mediaPolicy.ts (`contentSecurityPolicy`); this module decides
// which CONFIGURATION that function is given, so there is still exactly one place that knows
// what the allow-list is.
//
// The rule it adds: a development default is for development.
//
//   * `vite` (the dev server) and the unit tests fall back to DEFAULT_API_BASE_URL — the local
//     backend on 127.0.0.1:8000 — exactly as before.
//   * `vite build` has NO default. A build is something that gets deployed, and an artifact
//     that quietly points at the developer's own machine (API calls and the image policy alike)
//     is broken in a way nobody sees until it is live. So a build must be told where the API
//     is — VITE_API_BASE_URL, from `.env.production` or the environment — and fails otherwise.
//     It also fails if that value, or an entry of VITE_MEDIA_ORIGINS, names a loopback host or
//     is not usable, instead of silently dropping it from the policy.
//   * A build that is MEANT to point at this machine (the browser tests build one) says so:
//     WEESPAS_ALLOW_LOOPBACK_BUILD=1. `scripts/image-csp.mjs verify` still refuses to pass such
//     an artifact for deployment.
//
// Nothing here guesses a production host: every origin in a built policy was written down by
// whoever configured the build.
import { safeHttpUrl } from './safeUrl';
import { DEFAULT_API_BASE_URL, configuredMediaOrigins, contentSecurityPolicy } from './mediaPolicy';

/** The environment variable that permits a build whose configuration names a loopback host. */
export const ALLOW_LOOPBACK_BUILD_ENV = 'WEESPAS_ALLOW_LOOPBACK_BUILD';

/** A build was asked for with a configuration that must not be turned into an artifact. */
export class ImagePolicyConfigError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'ImagePolicyConfigError';
  }
}

export interface ImagePolicyBuildInput {
  /** Vite's command: 'build' for `vite build`, 'serve' for the dev server and `vite preview`. */
  command: 'build' | 'serve';
  /** VITE_API_BASE_URL as Vite resolved it (.env files, then the process environment). */
  apiBaseUrl: string | undefined;
  /** VITE_MEDIA_ORIGINS, likewise. */
  mediaOrigins: string | undefined;
  /** WEESPAS_ALLOW_LOOPBACK_BUILD is set to "1". */
  allowLoopback?: boolean;
}

export interface ResolvedImagePolicy {
  /** The Content-Security-Policy to ship. */
  policy: string;
  /** The API base the policy was computed for. */
  apiBaseUrl: string;
  /** True when no VITE_API_BASE_URL was given and the development default was used. */
  usedDevelopmentDefault: boolean;
}

/**
 * Whether `hostname` (as the URL parser reports it) is this machine: `localhost` and
 * `*.localhost`, 127.0.0.0/8, `::1`, the IPv4-mapped forms of 127/8, and the unspecified
 * addresses `0.0.0.0` / `::`. The URL parser has already normalised numeric spellings
 * ("0x7f.1", "2130706433") to dotted form before this sees them.
 */
export function isLoopbackHostname(hostname: string): boolean {
  const host = hostname.toLowerCase().replace(/\.$/, '');
  if (host === 'localhost' || host.endsWith('.localhost')) return true;
  if (/^127(\.\d{1,3}){3}$/.test(host) || host === '0.0.0.0') return true;
  if (host.startsWith('[') && host.endsWith(']')) {
    const v6 = host.slice(1, -1);
    if (v6 === '::1' || v6 === '::') return true;
    // IPv4-mapped 127.0.0.0/8, which the parser prints in hex: "::ffff:7f00:1".
    if (/^::ffff:7f[0-9a-f]{0,2}:[0-9a-f]{1,4}$/.test(v6)) return true;
  }
  return false;
}

/** Whether an absolute http(s) origin ("https://host:port") is on this machine. */
export function isLoopbackOrigin(origin: string): boolean {
  try {
    return isLoopbackHostname(new URL(origin).hostname);
  } catch {
    return false;
  }
}

const HOW_TO_SET = [
  'Set it for the build in weespas-frontend/.env.production (template:',
  'deploy/weespas-frontend.env.prod.example) or in the environment:',
  '    VITE_API_BASE_URL=https://<your API host>/api/v1      API on its own origin',
  '    VITE_API_BASE_URL=/api/v1                             API behind the frontend\'s own origin',
  `A build that is meant for this machine only (e.g. the browser tests) may set ${ALLOW_LOOPBACK_BUILD_ENV}=1.`,
].join('\n');

/** The entries of a VITE_MEDIA_ORIGINS value that are not bare origins (and so would be ignored). */
function unusableMediaEntries(mediaOrigins: string | undefined): string[] {
  return (mediaOrigins ?? '')
    .split(',')
    .map((entry) => entry.trim())
    .filter((entry) => entry !== '' && configuredMediaOrigins(entry).length === 0);
}

/**
 * The policy for this Vite run, or an `ImagePolicyConfigError` explaining why a build with
 * this configuration is refused. The dev server never throws.
 */
export function resolveImagePolicy(input: ImagePolicyBuildInput): ResolvedImagePolicy {
  const configured = (input.apiBaseUrl ?? '').trim();

  if (input.command !== 'build') {
    const apiBaseUrl = configured || DEFAULT_API_BASE_URL;
    return {
      policy: contentSecurityPolicy({ apiBaseUrl, mediaOrigins: input.mediaOrigins }),
      apiBaseUrl,
      usedDevelopmentDefault: configured === '',
    };
  }

  if (configured === '') {
    throw new ImagePolicyConfigError(
      [
        'VITE_API_BASE_URL is not set, and a build has no default for it.',
        `(The development default, ${DEFAULT_API_BASE_URL}, is only used by \`vite\` and the unit tests:`,
        'built into an artifact it would point every visitor\'s API calls and the image policy at',
        'their own machine.)',
        HOW_TO_SET,
      ].join('\n'),
    );
  }

  // An API on the frontend's own origin: a root-relative path. 'self' covers it in the policy.
  const sameOrigin = /^\/(?![/\\])/.test(configured) && !configured.includes('\\');
  const apiHref = sameOrigin ? undefined : safeHttpUrl(configured);
  if (!sameOrigin && apiHref === undefined) {
    throw new ImagePolicyConfigError(
      [
        `VITE_API_BASE_URL=${JSON.stringify(configured)} is neither an absolute http(s) URL nor a path`,
        'starting with a single "/". It would be left out of the image policy, and every uploaded',
        'image would be blocked.',
        HOW_TO_SET,
      ].join('\n'),
    );
  }

  const unusable = unusableMediaEntries(input.mediaOrigins);
  if (unusable.length > 0) {
    throw new ImagePolicyConfigError(
      [
        `VITE_MEDIA_ORIGINS contains ${unusable.length === 1 ? 'an entry that is' : 'entries that are'} not a bare origin: ${unusable.map((e) => JSON.stringify(e)).join(', ')}.`,
        'Each entry must be scheme://host[:port] — no path, wildcard or credentials. Such an entry',
        'would be ignored, so the images it was meant to allow would be blocked.',
      ].join('\n'),
    );
  }

  const loopback = [
    ...(apiHref !== undefined && isLoopbackOrigin(new URL(apiHref).origin) ? [`VITE_API_BASE_URL=${configured}`] : []),
    ...configuredMediaOrigins(input.mediaOrigins).filter(isLoopbackOrigin).map((origin) => `VITE_MEDIA_ORIGINS entry ${origin}`),
  ];
  if (loopback.length > 0 && !input.allowLoopback) {
    throw new ImagePolicyConfigError(
      [
        `This build is configured with a loopback origin: ${loopback.join('; ')}.`,
        'An artifact built like this only works on the machine it was built on.',
        HOW_TO_SET,
      ].join('\n'),
    );
  }

  return {
    policy: contentSecurityPolicy({ apiBaseUrl: configured, mediaOrigins: input.mediaOrigins }),
    apiBaseUrl: configured,
    usedDevelopmentDefault: false,
  };
}
