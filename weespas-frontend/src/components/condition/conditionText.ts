// Words and formats shared by the building-condition screens. Nothing here decides anything: labels for
// evidence state, source category and confidence come from the server and are shown as given.
import type { Assertion, AttributeView, Basis, ConditionValue } from '../../api/propertyCondition';

/** Shown until (and whenever) the server's own disclaimer is not on screen — the page is never without one. */
export const FALLBACK_DISCLAIMER =
  'An assertion recorded here is a statement by its source. It is not a professional certification, not a '
  + 'regulatory determination and not a safety guarantee. Absence of a record is not evidence of good condition.';

export const NOT_RECORDED = 'Not recorded — this is not evidence of good condition';
export const PROVENANCE_MISSING = 'PROVENANCE MISSING';

export const BASIS_LABELS: Record<Basis, string> = {
  owner_knowledge: 'My own knowledge of the building (no file)',
  document: 'A document',
  photograph: 'A photograph',
  professional_report_unverified: 'A professional report (not verified by Weespas)',
};

export const basisLabel = (basis: string): string => BASIS_LABELS[basis as Basis] ?? humanise(basis);

export const EVIDENCE_ACCEPT = 'application/pdf,image/png,image/jpeg,image/webp';
export const EVIDENCE_TYPES = EVIDENCE_ACCEPT.split(',');
export const MAX_EVIDENCE_FILES = 5;
export const MAX_STATEMENT = 500;

const MEDIA: Record<string, string> = {
  'application/pdf': 'PDF',
  'image/png': 'PNG',
  'image/jpeg': 'JPEG',
  'image/webp': 'WebP',
  'application/x-step': 'IFC',
};
export const mediaLabel = (mediaType: string | null | undefined): string =>
  (mediaType && MEDIA[mediaType]) || mediaType || 'unknown type';

/** 'reinforced_concrete' → 'reinforced concrete' (vocabulary keys are shown readably, never translated). */
export const humanise = (key: string): string => key.replace(/_/g, ' ');

/** The vocabulary's unit '1' means "no unit" and 'date' repeats the value's kind: neither is printed. */
export const displayUnit = (unit: string | null | undefined): string =>
  !unit || unit === '1' || unit === 'date' ? '' : unit;

export function formatValue(value: ConditionValue | undefined, unit: string | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—';
  const text = typeof value === 'string' ? humanise(value) : String(value);
  const u = displayUnit(unit);
  return u && u !== 'year' ? `${text} ${u}` : text;
}

/** An ISO instant as 'YYYY-MM-DD HH:MM UTC' (a bare date stays a date); anything else is shown as given. */
export function formatWhen(iso: string | null | undefined): string {
  if (!iso) return 'date not recorded';
  const m = /^(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}))?/.exec(iso);
  if (!m) return iso;
  if (!m[2]) return m[1];
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return `${m[1]} ${m[2]}`;
  const utc = d.toISOString();
  return `${utc.slice(0, 10)} ${utc.slice(11, 16)} UTC`;
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return 'size unknown';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export const shortSha = (sha: string | null | undefined): string => (sha ? `${sha.slice(0, 12)}…` : 'no checksum');

/** Confidence exactly as the server labelled it; a missing number is "unknown" — never 1, never 100%. */
export function confidenceText(a: Pick<Assertion, 'confidence' | 'confidence_label'>): string {
  if (a.confidence === null || a.confidence === undefined) return 'unknown';
  return a.confidence_label || String(a.confidence);
}

export const submittedBy = (a: Assertion): string =>
  a.submission ? (a.submission.submitted_by_caller ? 'You' : 'Another authorised party') : 'Not an owner submission';

/** The caller's own live assertion of this attribute (the one a new statement may replace), newest first. */
export function ownLiveAssertion(attribute: AttributeView): Assertion | null {
  const seen = new Set<string>();
  const all = [attribute.current, ...attribute.conflicts, ...(attribute.history ?? [])]
    .filter((a): a is Assertion => !!a && !!a.assertion_uid)
    .filter((a) => (seen.has(a.assertion_uid) ? false : (seen.add(a.assertion_uid), true)));
  const own = all.filter((a) => a.submission?.submitted_by_caller && a.live !== false && !a.superseded_at);
  own.sort((x, y) => String(y.recorded_at ?? '').localeCompare(String(x.recorded_at ?? '')));
  return own[0] ?? null;
}
