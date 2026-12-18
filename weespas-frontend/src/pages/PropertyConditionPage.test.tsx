// PropertyConditionPage — COMPONENT tests with a STUBBED API (jsdom; `fetch` replaced by stubApi).
//
// What these show: given an answer shaped like weespas/routers/property_condition.py, the screen renders
// the states, labels and warnings it must, and the form sends exactly the multipart request the route
// reads. What they do NOT show: that the backend, the twin or a real browser behave this way — nothing
// here talks to a server. The real AuthProvider, SessionGate, router and query client are used.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import PropertyConditionPage from './PropertyConditionPage';
import { deferred, renderWithAuth, type FakeReply } from '../test-utils/authHarness';
import { fakeToken, profileRoute, seedSession, stubApi, userWithRoles } from '../test-utils/protectedPageHarness';
import ProtectedPage from '../test-utils/ProtectedPage';
import {
  ASSERTIONS, BIM, BIM_PROFILE, CONDITION, DEVELOPMENT_NOTE, DISCLAIMER, NOT_LINKED_MESSAGE, SHA_A,
  assertion, attribute, bimProfile, emptyAttributes, linkedBim, linkedCondition, notLinkedCondition,
} from '../test-utils/conditionFixtures';

const AGENT = userWithRoles('agent');
const TOKEN = fakeToken('sess-owner');
const WAIT = { timeout: 10_000 };
vi.setConfig({ testTimeout: 30_000 });

type Handlers = Record<string, (c: never) => FakeReply | Promise<FakeReply>>;

beforeEach(() => {
  localStorage.clear();
});
afterEach(() => {
  vi.unstubAllGlobals();
});

function mount(handlers: Handlers, { user = AGENT as object | null } = {}) {
  if (user) seedSession(TOKEN, user);
  const api = stubApi({
    'GET /auth/me': () => ({ body: user ?? {} }),
    [`GET ${BIM}`]: () => ({ body: linkedBim() }),
    [`GET ${BIM_PROFILE}`]: () => ({ body: bimProfile() }),
    ...handlers,
  });
  const errors: Error[] = [];
  renderWithAuth(<ProtectedPage errors={errors}><PropertyConditionPage /></ProtectedPage>, {
    route: `/properties/p-1/condition`, path: '/properties/:propertyId/condition', extraRoutes: profileRoute,
  });
  return { api, errors };
}

const withCondition = (body: unknown, more: Handlers = {}) => mount({ [`GET ${CONDITION}`]: () => ({ body }), ...more });

/** The FormData the page handed to fetch for `POST path`. */
function postedForm(api: ReturnType<typeof stubApi>, path: string): FormData {
  const call = api.fetchMock.mock.calls.find(([input, init]) => String(input).endsWith(path) && init?.method === 'POST');
  if (!call) throw new Error(`no POST ${path}`);
  return call[1]?.body as FormData;
}
/** FormData field names / entries in order (the app's tsconfig has no DOM.Iterable, so no `.keys()`). */
function formEntries(form: FormData): [string, FormDataEntryValue][] {
  const out: [string, FormDataEntryValue][] = [];
  form.forEach((value, key) => { out.push([key, value]); });
  return out;
}
const formKeys = (form: FormData) => formEntries(form).map(([k]) => k);
const posts = (api: ReturnType<typeof stubApi>, path: string) => api.calls.filter((c) => c.method === 'POST' && c.path === path);

const change = (testId: string, value: string) => fireEvent.change(screen.getByTestId(testId), { target: { value } });
const pdf = (name = 'report.pdf') => new File(['%PDF-1.4 test'], name, { type: 'application/pdf' });
const submit = () => act(async () => {
  fireEvent.click(screen.getByTestId('condition-submit'));
});

const CREATED = {
  status: 201,
  body: {
    property_id: 'p-1', wsp_id: 'WSP-KE-0001',
    submission: { submission_uid: 's-9', replay: false, assertions: [{ assertion_uid: 'a-9', attribute: 'construction_year' }] },
    evidence_state: 'submitted', evidence_state_label: 'Submitted — not verified', verified: false,
    development_data: false, development_label: null, disclaimer: DISCLAIMER, evidence: [],
  },
};

describe('PropertyConditionPage — states', () => {
  it('shows a loading state (with the disclaimer already on screen), then the records', async () => {
    const pending = deferred<FakeReply>();
    mount({ [`GET ${CONDITION}`]: () => pending.promise });

    expect(await screen.findByTestId('condition-loading', undefined, WAIT)).toBeInTheDocument();
    expect(screen.getByTestId('condition-disclaimer')).toHaveTextContent('not a professional certification');
    expect(screen.queryByTestId('condition-current')).not.toBeInTheDocument();

    await act(async () => {
      pending.resolve({ body: linkedCondition() });
    });
    expect(await screen.findByTestId('condition-current', undefined, WAIT)).toBeInTheDocument();
    expect(screen.queryByTestId('condition-loading')).not.toBeInTheDocument();
    expect(screen.getByTestId('condition-property')).toHaveTextContent('Listing p-1');
    expect(screen.getByTestId('condition-property')).toHaveTextContent('WSP-KE-0001');
  });

  it('not linked: shows the server message, no form, no BIM section — and asks for nothing else', async () => {
    const { api } = withCondition(notLinkedCondition());

    expect(await screen.findByTestId('condition-not-linked', undefined, WAIT)).toHaveTextContent(NOT_LINKED_MESSAGE);
    expect(screen.getByTestId('condition-disclaimer')).toHaveTextContent('not a professional certification');
    expect(screen.queryByTestId('condition-form')).not.toBeInTheDocument();
    expect(screen.queryByTestId('condition-submit')).not.toBeInTheDocument();
    expect(screen.queryByTestId('bim-section')).not.toBeInTheDocument();
    expect(screen.queryByTestId('condition-not-configured')).not.toBeInTheDocument();
    expect(api.calls.filter((c) => c.path.startsWith(BIM))).toEqual([]);
  });

  it('not linked on a deployment without a building registry says so', async () => {
    withCondition(notLinkedCondition({ configured: false }));
    expect(await screen.findByTestId('condition-not-configured', undefined, WAIT)).toBeInTheDocument();
  });

  it('503 twin-not-configured: a clear message, no data, and "Try again" re-asks', async () => {
    let answers = 0;
    const { api } = mount({
      [`GET ${CONDITION}`]: () => {
        answers += 1;
        return answers === 1
          ? { status: 503, body: { detail: { code: 'twin-not-configured', message: 'Building condition records are not available on this deployment yet' } } }
          : { body: linkedCondition() };
      },
    });

    const box = await screen.findByTestId('condition-unavailable', undefined, WAIT);
    expect(box).toHaveAttribute('data-code', 'twin-not-configured');
    expect(box).toHaveTextContent('Building condition records are not available on this deployment yet');
    expect(screen.getByTestId('condition-disclaimer')).toBeInTheDocument();
    expect(screen.queryByTestId('condition-current')).not.toBeInTheDocument();
    expect(screen.queryByTestId('condition-form')).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId('condition-retry'));
    expect(await screen.findByTestId('condition-current', undefined, WAIT)).toBeInTheDocument();
    expect(screen.queryByTestId('condition-unavailable')).not.toBeInTheDocument();
    expect(api.calls.filter((c) => c.path === CONDITION)).toHaveLength(2);
  });

  it('503 twin-unavailable is shown as unreachable, with the server message', async () => {
    mount({ [`GET ${CONDITION}`]: () => ({ status: 503, body: { detail: { code: 'twin-unavailable', message: 'The building registry did not answer.' } } }) });
    const box = await screen.findByTestId('condition-unavailable', undefined, WAIT);
    expect(box).toHaveTextContent('cannot be reached right now');
    expect(box).toHaveTextContent('The building registry did not answer.');
  });
});

describe('PropertyConditionPage — who may see it', () => {
  it('a signed-out visitor is sent away before any condition request, and sees no data', async () => {
    const { api } = mount({ [`GET ${CONDITION}`]: () => ({ body: linkedCondition() }) }, { user: null });

    await waitFor(() => expect(screen.getByText('Profile page')).toBeInTheDocument(), WAIT);
    expect(screen.queryByTestId('condition-current')).not.toBeInTheDocument();
    expect(screen.queryByTestId('condition-disclaimer')).not.toBeInTheDocument();
    expect(api.calls.filter((c) => c.path.startsWith('/properties/'))).toEqual([]);
  });

  it('a signed-in user without an agent / staff / admin role is sent away before any condition request', async () => {
    const { api } = mount({ [`GET ${CONDITION}`]: () => ({ body: linkedCondition() }) }, { user: userWithRoles('user') });

    await waitFor(() => expect(screen.getByText('Profile page')).toBeInTheDocument(), WAIT);
    expect(api.calls.filter((c) => c.path.startsWith('/properties/'))).toEqual([]);
  });

  it('an agent who does not own the listing (403) sees the refusal and no data, form or BIM section', async () => {
    const { api } = mount({ [`GET ${CONDITION}`]: () => ({ status: 403, body: { detail: 'Only the owner of this property can do this' } }) });

    const refusal = await screen.findByTestId('condition-refusal', undefined, WAIT);
    expect(refusal).toHaveAttribute('data-status', '403');
    expect(refusal).toHaveTextContent('Only the owner of this property can do this');
    expect(screen.queryByTestId('condition-current')).not.toBeInTheDocument();
    expect(screen.queryByTestId('condition-form')).not.toBeInTheDocument();
    expect(screen.queryByTestId('bim-section')).not.toBeInTheDocument();
    expect(screen.queryByTestId('condition-retry')).not.toBeInTheDocument();
    expect(api.calls.filter((c) => c.path.startsWith(BIM))).toEqual([]);
    expect(api.calls.find((c) => c.path === CONDITION)?.authorized).toBe(true);
  });
});

describe('PropertyConditionPage — header', () => {
  it('always renders the server disclaimer and the professional-verification notice; no Development badge when not flagged', async () => {
    withCondition(linkedCondition());
    await screen.findByTestId('condition-current', undefined, WAIT);

    expect(screen.getByTestId('condition-disclaimer')).toHaveTextContent(DISCLAIMER);
    expect(screen.getByTestId('professional-verification-notice')).toHaveTextContent('Neither is installed');
    expect(screen.queryByTestId('development-data-badge')).not.toBeInTheDocument();
    expect(screen.queryByTestId('development-data-note')).not.toBeInTheDocument();
  });

  it('shows the "Development data" badge and note when the answer is flagged', async () => {
    withCondition(linkedCondition({ development_data: true, development_label: 'Development data', development_note: DEVELOPMENT_NOTE }));

    expect(await screen.findByTestId('development-data-badge', undefined, WAIT)).toHaveTextContent('Development data');
    expect(screen.getByTestId('development-data-note')).toHaveTextContent(DEVELOPMENT_NOTE);
    expect(screen.getByTestId('condition-disclaimer')).toHaveTextContent(DISCLAIMER);
  });

  it('shows the InSAR notice (detail + rule) and labels synthetic data as not evidence', async () => {
    withCondition(linkedCondition());
    const notice = await screen.findByTestId('insar-notice', undefined, WAIT);
    expect(notice).toHaveAttribute('data-state', 'synthetic_only');
    expect(screen.getByTestId('insar-state')).toHaveTextContent('It is not evidence and is not shown');
    expect(screen.getByTestId('insar-detail')).toHaveTextContent('Only synthetic InSAR series are linked');
    expect(screen.getByTestId('insar-rule')).toHaveTextContent('not a safety certification');
  });
});

describe('PropertyConditionPage — current condition', () => {
  it('an attribute without a record says so, and that this is not evidence of good condition', async () => {
    withCondition(linkedCondition());
    const row = await screen.findByTestId('condition-row-construction_year', undefined, WAIT);
    expect(row).toHaveAttribute('data-state', 'not_recorded');
    expect(row).toHaveTextContent('Not recorded — this is not evidence of good condition');
  });

  it('shows value, source category, evidence state, provenance and "Not verified"; unknown confidence is "unknown", never a number', async () => {
    const current = assertion({ confidence: null, confidence_label: 'unknown' });
    withCondition(linkedCondition({
      attributes: [attribute({ state: 'recorded', current, history: [current] })],
    }));

    const row = await screen.findByTestId('condition-row-construction_year', undefined, WAIT);
    expect(screen.getByTestId('condition-value-construction_year')).toHaveTextContent('1998');
    expect(screen.getByTestId('condition-construction_year-source')).toHaveTextContent('Owner-submitted assertion');
    expect(screen.getByTestId('condition-construction_year-evidence')).toHaveTextContent('Submitted — not verified');
    expect(screen.getByTestId('condition-construction_year-verified')).toHaveTextContent('Not verified');
    expect(within(row).getAllByTestId('provenance-line')[0]).toHaveTextContent('Source: Owner statement (owner.property_condition) · version 1 · method: owner submission');

    const confidence = screen.getByTestId('condition-construction_year-confidence');
    expect(confidence).toHaveTextContent('Confidence: unknown');
    expect(row.textContent).not.toMatch(/100\s*%/);
    expect(row.textContent).not.toMatch(/Confidence:\s*1(\.0+)?\b/);
    expect(confidence.textContent).not.toMatch(/\d/);
  });

  it('a stated confidence is shown as the server labelled it; a null confidence with a stray label still reads unknown', async () => {
    withCondition(linkedCondition({
      attributes: [
        attribute({ state: 'recorded', current: assertion({ confidence: 0.8, confidence_label: '0.80' }) }),
        attribute({
          attribute: 'floor_area', label: 'Gross floor area', unit: 'm2', value_kind: 'number', state: 'recorded',
          current: assertion({ assertion_uid: 'a-2', attribute: 'floor_area', value: 120.5, unit: 'm2', confidence: null, confidence_label: '1.00' }),
        }),
      ],
    }));
    expect(await screen.findByTestId('condition-construction_year-confidence', undefined, WAIT)).toHaveTextContent('Confidence: 0.80');
    expect(screen.getByTestId('condition-floor_area-confidence')).toHaveTextContent('Confidence: unknown');
    expect(screen.getByTestId('condition-value-floor_area')).toHaveTextContent('120.5 m2');
  });

  it('PROVENANCE MISSING is rendered and the row is not verified — even if the answer claimed verified', async () => {
    const orphan = assertion({
      verified: true,                      // a contradictory answer: the screen must not repeat it
      source_category: 'unknown', source_category_label: 'Source unknown',
      provenance: { state: 'PROVENANCE MISSING', present: false, limitations: [] },
      provenance_state: 'PROVENANCE MISSING',
      limitations: ['PROVENANCE MISSING: the source of this value cannot be shown; it is not verified'],
      submission: null,
    });
    withCondition(linkedCondition({ attributes: [attribute({ state: 'recorded', current: orphan })] }));

    const row = await screen.findByTestId('condition-row-construction_year', undefined, WAIT);
    const missing = within(row).getByTestId('provenance-missing');
    expect(missing).toHaveTextContent('PROVENANCE MISSING');
    expect(missing).toHaveClass('cond-prov--missing');
    expect(screen.getByTestId('condition-construction_year-verified')).toHaveTextContent('Not verified');
    expect(within(row).queryByText('Verified')).not.toBeInTheDocument();
    expect(within(row).queryByTestId('provenance-line')).not.toBeInTheDocument();
  });

  it('"Verified" appears only when the server says verified and the provenance is present', async () => {
    withCondition(linkedCondition({
      attributes: [attribute({
        state: 'recorded',
        current: assertion({ verified: true, evidence_state: 'professionally_verified', evidence_state_label: 'Professionally verified' }),
      })],
    }));
    expect(await screen.findByTestId('condition-construction_year-verified', undefined, WAIT)).toHaveTextContent(/^Verified$/);
  });

  it('a conflict shows the badge and lists EVERY conflicting live value with its source, evidence state and date', async () => {
    const current = assertion({ assertion_uid: 'a-1', value: 1998 });
    const other1 = assertion({
      assertion_uid: 'a-2', value: 2004, recorded_at: '2026-11-02T10:00:00Z',
      source_category: 'surveyed_or_reference', source_category_label: 'Surveyed observation or external reference dataset',
      evidence_state: 'under_review', evidence_state_label: 'Under review — not verified',
      submission: { submission_uid: 's-2', submitted_by_caller: false, basis: 'document', evidence_items: 1, submitted_at: '2026-11-02T10:00:00Z' },
    });
    const other2 = assertion({ assertion_uid: 'a-3', value: 2010, recorded_at: '2026-10-15T07:45:00Z' });
    withCondition(linkedCondition({
      attributes: [
        attribute({ state: 'recorded', current, has_conflict: true, conflicts: [other1, other2], history: [current, other1, other2] }),
        attribute({ attribute: 'floor_area', label: 'Gross floor area', unit: 'm2', value_kind: 'number' }),
      ],
    }));

    expect(await screen.findByTestId('conflict-badge-construction_year', undefined, WAIT)).toHaveTextContent('Conflict');
    expect(screen.queryByTestId('conflict-badge-floor_area')).not.toBeInTheDocument();

    const list = screen.getByTestId('conflicts-construction_year');
    expect(list).toHaveAttribute('open');                     // never hidden by default
    const first = screen.getByTestId('conflict-value-construction_year-0');
    expect(first).toHaveTextContent('2004');
    expect(first).toHaveTextContent('Surveyed observation or external reference dataset');
    expect(first).toHaveTextContent('Under review — not verified');
    expect(first).toHaveTextContent('Recorded 2026-11-02 10:00 UTC');
    expect(first).toHaveTextContent('Not verified');
    const second = screen.getByTestId('conflict-value-construction_year-1');
    expect(second).toHaveTextContent('2010');
    expect(second).toHaveTextContent('Recorded 2026-10-15 07:45 UTC');
    expect(within(list).getAllByTestId(/^conflict-value-construction_year-/)).toHaveLength(2);
  });

  it('history lists every statement including superseded ones, with who submitted, evidence count and limitations', async () => {
    const current = assertion({
      assertion_uid: 'a-2', value: 2001,
      submission: { submission_uid: 's-2', submitted_by_caller: true, basis: 'document', evidence_items: 2, submitted_at: '2026-12-05T12:00:00Z' },
    });
    const old = assertion({
      assertion_uid: 'a-1', value: 1998, live: false, superseded_at: '2026-12-05T12:00:00Z',
      evidence_state: 'superseded', evidence_state_label: 'Superseded',
      limitations: ['Replaced by a later statement of the same owner.'],
      submission: { submission_uid: 's-1', submitted_by_caller: false, basis: 'owner_knowledge', evidence_items: 0, submitted_at: '2026-12-01T09:30:00Z' },
    });
    withCondition(linkedCondition({ attributes: [attribute({ state: 'recorded', current, history: [current, old] })] }));

    const toggle = await screen.findByTestId('condition-history-toggle-construction_year', undefined, WAIT);
    expect(toggle).toHaveTextContent('History (2 statements');
    fireEvent.click(toggle);

    const live = screen.getByTestId('history-entry-construction_year-0');
    expect(live).toHaveAttribute('data-superseded', 'false');
    expect(live).toHaveTextContent('2001');
    expect(live).toHaveTextContent('Submitted by: You');
    expect(live).toHaveTextContent('2 evidence items');

    const superseded = screen.getByTestId('history-entry-construction_year-1');
    expect(superseded).toHaveAttribute('data-superseded', 'true');
    expect(superseded).toHaveTextContent('1998');
    expect(screen.getByTestId('history-superseded-construction_year-1')).toHaveTextContent('Superseded 2026-12-05 12:00 UTC');
    expect(superseded).toHaveTextContent('Submitted by: Another authorised party');
    expect(superseded).toHaveTextContent('0 evidence items');
    expect(superseded).toHaveTextContent('Replaced by a later statement of the same owner.');
  });

  it('lists submissions with their evidence as facts (type, size, short checksum) and no link to the files', async () => {
    withCondition(linkedCondition({
      submissions: [{
        submission_uid: 's-1', submitted_by_caller: true, basis: 'document', statement: 'Completion certificate attached.',
        evidence: [{ ref: 'weespas:property_document:d-1', sha256: SHA_A, bytes: 204800, media_type: 'application/pdf', kind: 'condition_evidence' }],
        submitted_at: '2026-12-01T09:30:00Z', development_data: false,
      }],
    }));

    const item = await screen.findByTestId('submission-s-1', undefined, WAIT);
    expect(item).toHaveTextContent('You');
    expect(item).toHaveTextContent('Completion certificate attached.');
    const evidence = screen.getByTestId('evidence-s-1-0');
    expect(evidence).toHaveTextContent('PDF · 200.0 KB · sha256 aaaaaaaaaaaa…');
    expect(evidence.textContent).not.toContain(SHA_A);
    expect(evidence.textContent).not.toContain('weespas:property_document');
    expect(within(screen.getByTestId('condition-submissions')).queryAllByRole('link')).toEqual([]);
  });
});

describe('PropertyConditionPage — submit a condition statement', () => {
  it('offers only owner-submittable attributes and builds the value input from value_kind', async () => {
    withCondition(linkedCondition());
    const select = await screen.findByTestId('condition-form-attribute', undefined, WAIT) as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.value)).toEqual(
      ['', 'construction_year', 'construction_material', 'last_inspection_date', 'floor_area'],
    );
    expect(screen.queryByTestId('condition-form-value')).not.toBeInTheDocument();     // nothing chosen yet

    change('condition-form-attribute', 'construction_year');                          // integer
    let value = screen.getByTestId('condition-form-value') as HTMLInputElement;
    expect(value.tagName).toBe('INPUT');
    expect(value.type).toBe('number');
    expect(value.step).toBe('1');
    expect(screen.getByTestId('condition-form-unit')).toHaveTextContent('Unit: year');

    change('condition-form-attribute', 'floor_area');                                 // number
    value = screen.getByTestId('condition-form-value') as HTMLInputElement;
    expect(value.type).toBe('number');
    expect(value.step).toBe('any');
    expect(screen.getByTestId('condition-form-unit')).toHaveTextContent('Unit: m2');

    change('condition-form-attribute', 'last_inspection_date');                       // date
    value = screen.getByTestId('condition-form-value') as HTMLInputElement;
    expect(value.type).toBe('date');

    change('condition-form-attribute', 'construction_material');                      // category
    const category = screen.getByTestId('condition-form-value') as HTMLSelectElement;
    expect(category.tagName).toBe('SELECT');
    expect(Array.from(category.options).map((o) => o.value)).toEqual(['', 'reinforced_concrete', 'stone_masonry', 'timber']);
    expect(screen.getByTestId('condition-form-unit')).toHaveTextContent('sent as “1”');

    // every control has an accessible name
    expect(screen.getByLabelText('What is the statement about?')).toBe(select);
    expect(screen.getByLabelText('Value')).toBe(category);
    expect(screen.getByLabelText('What is this statement based on?')).toBe(screen.getByTestId('condition-form-basis'));
    expect(screen.getByLabelText(/^Evidence files/)).toBe(screen.getByTestId('condition-form-files'));
    expect(screen.getByLabelText('Confidence, 0 to 1 (optional)')).toBe(screen.getByTestId('condition-form-confidence'));
  });

  it('sends the exact multipart request: `payload` JSON + one `files` part per file; shows "Submitted — not verified"; refreshes', async () => {
    const { api } = withCondition(linkedCondition(), { [`POST ${ASSERTIONS}`]: () => CREATED });
    await screen.findByTestId('condition-form-attribute', undefined, WAIT);

    change('condition-form-attribute', 'construction_year');
    change('condition-form-value', '1998');
    change('condition-form-confidence', '0.7');
    change('condition-form-valid-from', '1998-06-01');
    change('condition-form-basis', 'document');
    change('condition-form-statement', '  From the completion certificate.  ');
    const a = pdf('certificate.pdf');
    const b = new File(['png'], 'front.png', { type: 'image/png' });
    fireEvent.change(screen.getByTestId('condition-form-files'), { target: { files: [a, b] } });
    await submit();

    const result = await screen.findByTestId('condition-submit-result', undefined, WAIT);
    expect(result).toHaveTextContent('Your statement was recorded as “Submitted — not verified”');
    expect(screen.getByTestId('condition-submit-state')).toHaveTextContent(/^Submitted — not verified$/);
    expect((result.textContent ?? '').replace(/not verified/gi, '')).not.toMatch(/verified/i);   // never "verified" on its own

    const form = postedForm(api, ASSERTIONS);
    expect(formKeys(form)).toEqual(['payload', 'files', 'files']);
    expect(JSON.parse(String(form.get('payload')))).toEqual({
      basis: 'document',
      statement: 'From the completion certificate.',
      assertions: [{ attribute: 'construction_year', value: 1998, unit: 'year', confidence: 0.7, valid_from: '1998-06-01' }],
    });
    const sent = form.getAll('files') as File[];
    expect(sent.map((f) => [f.name, f.type])).toEqual([['certificate.pdf', 'application/pdf'], ['front.png', 'image/png']]);

    const post = api.fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
    const headers = (post?.[1]?.headers ?? {}) as Record<string, string>;
    expect(headers.Authorization).toBe(`Bearer ${TOKEN}`);
    expect(Object.keys(headers).map((k) => k.toLowerCase())).not.toContain('content-type');   // the browser sets the boundary

    await waitFor(() => expect(api.calls.filter((c) => c.method === 'GET' && c.path === CONDITION).length).toBeGreaterThanOrEqual(2), WAIT);
  });

  it('owner knowledge needs no file and omits everything optional (no confidence = unknown, no statement)', async () => {
    const { api } = withCondition(linkedCondition(), { [`POST ${ASSERTIONS}`]: () => CREATED });
    await screen.findByTestId('condition-form-attribute', undefined, WAIT);

    change('condition-form-attribute', 'construction_material');
    change('condition-form-value', 'stone_masonry');
    await submit();
    await screen.findByTestId('condition-submit-result', undefined, WAIT);

    const form = postedForm(api, ASSERTIONS);
    expect(formKeys(form)).toEqual(['payload']);
    expect(JSON.parse(String(form.get('payload')))).toEqual({
      basis: 'owner_knowledge',
      assertions: [{ attribute: 'construction_material', value: 'stone_masonry', unit: '1' }],
    });
  });

  it('several values go in ONE submission', async () => {
    const { api } = withCondition(linkedCondition(), { [`POST ${ASSERTIONS}`]: () => CREATED });
    await screen.findByTestId('condition-form-attribute', undefined, WAIT);

    change('condition-form-attribute', 'construction_year');
    change('condition-form-value', '2001');
    fireEvent.click(screen.getByTestId('condition-form-add'));
    change('condition-form-attribute-1', 'last_inspection_date');
    change('condition-form-value-1', '2026-03-14');
    await submit();
    await screen.findByTestId('condition-submit-result', undefined, WAIT);

    expect(posts(api, ASSERTIONS)).toHaveLength(1);
    expect(JSON.parse(String(postedForm(api, ASSERTIONS).get('payload'))).assertions).toEqual([
      { attribute: 'construction_year', value: 2001, unit: 'year' },
      { attribute: 'last_inspection_date', value: '2026-03-14', unit: 'date' },
    ]);
  });

  it('a basis other than owner knowledge requires a file: nothing is sent without one', async () => {
    const { api } = withCondition(linkedCondition(), { [`POST ${ASSERTIONS}`]: () => CREATED });
    await screen.findByTestId('condition-form-attribute', undefined, WAIT);

    change('condition-form-attribute', 'construction_year');
    change('condition-form-value', '1998');
    change('condition-form-basis', 'photograph');
    expect(screen.getByTestId('condition-form-files')).toHaveAttribute('aria-required', 'true');
    await submit();

    const error = await screen.findByTestId('condition-form-error', undefined, WAIT);
    expect(error).toHaveAttribute('data-source', 'form');
    expect(error).toHaveTextContent('Attach at least one evidence file');
    expect(posts(api, ASSERTIONS)).toEqual([]);
    expect(screen.queryByTestId('condition-submit-result')).not.toBeInTheDocument();

    fireEvent.change(screen.getByTestId('condition-form-files'), { target: { files: [new File(['x'], 'roof.jpg', { type: 'image/jpeg' })] } });
    await submit();
    await screen.findByTestId('condition-submit-result', undefined, WAIT);
    expect(posts(api, ASSERTIONS)).toHaveLength(1);
  });

  it('client-side checks mirror the rules: empty value, non-integer, confidence out of range, wrong file type', async () => {
    const { api } = withCondition(linkedCondition(), { [`POST ${ASSERTIONS}`]: () => CREATED });
    await screen.findByTestId('condition-form-attribute', undefined, WAIT);

    await submit();
    expect(screen.getByTestId('condition-form-error')).toHaveTextContent('Choose what the statement is about.');

    change('condition-form-attribute', 'construction_year');
    await submit();
    expect(screen.getByTestId('condition-form-error')).toHaveTextContent('Enter a value');

    change('condition-form-value', '1998.5');
    await submit();
    expect(screen.getByTestId('condition-form-error')).toHaveTextContent('must be a whole number');

    change('condition-form-value', '1998');
    change('condition-form-confidence', '1.5');
    await submit();
    expect(screen.getByTestId('condition-form-error')).toHaveTextContent('Confidence must be between 0 and 1');

    change('condition-form-confidence', '');
    fireEvent.change(screen.getByTestId('condition-form-files'), { target: { files: [new File(['x'], 'notes.txt', { type: 'text/plain' })] } });
    await submit();
    expect(screen.getByTestId('condition-form-error')).toHaveTextContent('“notes.txt” is not a PDF, PNG, JPEG or WebP file.');

    expect(posts(api, ASSERTIONS)).toEqual([]);
  });

  it('shows the server’s own message on 422 and keeps what was typed', async () => {
    const { api } = withCondition(linkedCondition(), {
      [`POST ${ASSERTIONS}`]: () => ({
        status: 422,
        body: { detail: { code: 'invalid_input', message: 'construction_year is later than the current year' } },
      }),
    });
    await screen.findByTestId('condition-form-attribute', undefined, WAIT);

    change('condition-form-attribute', 'construction_year');
    change('condition-form-value', '2999');
    await submit();

    const error = await screen.findByTestId('condition-form-error', undefined, WAIT);
    expect(error).toHaveAttribute('data-source', 'server');
    expect(error).toHaveAttribute('data-code', 'invalid_input');
    expect(error).toHaveTextContent('construction_year is later than the current year');
    expect(screen.queryByTestId('condition-submit-result')).not.toBeInTheDocument();
    expect((screen.getByTestId('condition-form-value') as HTMLInputElement).value).toBe('2999');
    expect(posts(api, ASSERTIONS)).toHaveLength(1);
  });

  it('shows a string `detail` (415) and a 409 building_not_linked message as given', async () => {
    let n = 0;
    withCondition(linkedCondition(), {
      [`POST ${ASSERTIONS}`]: () => {
        n += 1;
        return n === 1
          ? { status: 415, body: { detail: 'Unsupported evidence file type. Allowed: PDF, PNG, JPEG, WebP.' } }
          : { status: 409, body: { detail: { code: 'building_not_linked', message: NOT_LINKED_MESSAGE, link_status: 'unchecked' } } };
      },
    });
    await screen.findByTestId('condition-form-attribute', undefined, WAIT);
    change('condition-form-attribute', 'construction_year');
    change('condition-form-value', '1998');

    await submit();
    await waitFor(() => expect(screen.getByTestId('condition-form-error')).toHaveTextContent('Unsupported evidence file type. Allowed: PDF, PNG, JPEG, WebP.'), WAIT);
    await submit();
    await waitFor(() => expect(screen.getByTestId('condition-form-error')).toHaveTextContent(NOT_LINKED_MESSAGE), WAIT);
    expect(screen.getByTestId('condition-form-error')).toHaveAttribute('data-code', 'building_not_linked');
  });

  it('a replay (200) says the statement was already recorded — still "Submitted — not verified"', async () => {
    withCondition(linkedCondition(), {
      [`POST ${ASSERTIONS}`]: () => ({ status: 200, body: { ...CREATED.body, submission: { ...CREATED.body.submission, replay: true } } }),
    });
    await screen.findByTestId('condition-form-attribute', undefined, WAIT);
    change('condition-form-attribute', 'construction_year');
    change('condition-form-value', '1998');
    await submit();
    expect(await screen.findByTestId('condition-submit-result', undefined, WAIT))
      .toHaveTextContent('This statement was already recorded as “Submitted — not verified”');
  });

  it('"This replaces my earlier statement" appears only for an attribute with the caller’s own live assertion, and sends `supersedes`', async () => {
    const mine = assertion({ assertion_uid: 'a-mine', value: 1998 });
    const theirs = assertion({
      assertion_uid: 'a-theirs', attribute: 'floor_area', value: 90, unit: 'm2',
      submission: { submission_uid: 's-3', submitted_by_caller: false, basis: 'document', evidence_items: 1, submitted_at: null },
    });
    const attributes = emptyAttributes().map((a) =>
      a.attribute === 'construction_year' ? { ...a, state: 'recorded' as const, current: mine, history: [mine] }
        : a.attribute === 'floor_area' ? { ...a, state: 'recorded' as const, current: theirs, history: [theirs] }
          : a);
    const { api } = withCondition(linkedCondition({ attributes }), { [`POST ${ASSERTIONS}`]: () => CREATED });
    await screen.findByTestId('condition-form-attribute', undefined, WAIT);

    change('condition-form-attribute', 'floor_area');                 // someone else's statement: no checkbox
    expect(screen.queryByTestId('condition-form-supersedes')).not.toBeInTheDocument();
    change('condition-form-attribute', 'construction_material');      // nothing recorded: no checkbox
    expect(screen.queryByTestId('condition-form-supersedes')).not.toBeInTheDocument();

    change('condition-form-attribute', 'construction_year');
    const box = screen.getByTestId('condition-form-supersedes') as HTMLInputElement;
    expect(box.checked).toBe(false);
    expect(screen.getByLabelText(/This replaces my earlier statement/)).toBe(box);
    fireEvent.click(box);
    change('condition-form-value', '2001');
    await submit();
    await screen.findByTestId('condition-submit-result', undefined, WAIT);

    expect(JSON.parse(String(postedForm(api, ASSERTIONS).get('payload'))).assertions).toEqual([
      { attribute: 'construction_year', value: 2001, unit: 'year', supersedes: 'a-mine' },
    ]);
  });
});
