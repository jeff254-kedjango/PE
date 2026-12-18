// BIM model (IFC) section of PropertyConditionPage — COMPONENT tests with a STUBBED API (jsdom; `fetch`
// replaced by stubApi). They show how the screen renders each answer of the IFC routes of
// weespas/routers/property_condition.py and what it sends; they do not exercise the backend, the twin's
// IFC validation or a real browser. The section is mounted through the page, as a person reaches it.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import PropertyConditionPage from '../../pages/PropertyConditionPage';
import { renderWithAuth, type FakeReply } from '../../test-utils/authHarness';
import { fakeToken, profileRoute, seedSession, stubApi, userWithRoles } from '../../test-utils/protectedPageHarness';
import ProtectedPage from '../../test-utils/ProtectedPage';
import {
  BIM, BIM_PROFILE, CONDITION, DISCLAIMER, NOT_LINKED_MESSAGE, SHA_B, bimProfile, linkedBim, linkedCondition, product,
} from '../../test-utils/conditionFixtures';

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

function mount(handlers: Handlers) {
  seedSession(TOKEN, AGENT);
  const api = stubApi({
    'GET /auth/me': () => ({ body: AGENT }),
    [`GET ${CONDITION}`]: () => ({ body: linkedCondition() }),
    [`GET ${BIM}`]: () => ({ body: linkedBim() }),
    [`GET ${BIM_PROFILE}`]: () => ({ body: bimProfile() }),
    ...handlers,
  });
  renderWithAuth(<ProtectedPage errors={[]}><PropertyConditionPage /></ProtectedPage>, {
    route: '/properties/p-1/condition', path: '/properties/:propertyId/condition', extraRoutes: profileRoute,
  });
  return api;
}

const ifc = (name = 'house.ifc', size = 64) => new File(['I'.repeat(size)], name, { type: 'application/x-step' });

async function upload(file: File) {
  fireEvent.change(await screen.findByTestId('bim-upload-input', undefined, WAIT), { target: { files: [file] } });
  await act(async () => {
    fireEvent.click(screen.getByTestId('bim-upload-submit'));
  });
}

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

const outcome = (over: Record<string, unknown>) => ({
  property_id: 'p-1', product_uid: 'bim-2', status: 'accepted', replay: false, reasons: [], facts: { schema: 'IFC4' },
  published: true, development_data: false, development_label: null, limitations: [], disclaimer: DISCLAIMER, ...over,
});

describe('BIM section — reading', () => {
  it('with no submission: says there is no current model, shows the maximum size and the upload control', async () => {
    mount({});
    expect(await screen.findByTestId('bim-no-current', undefined, WAIT)).toBeInTheDocument();
    expect(screen.getByTestId('bim-products-empty')).toBeInTheDocument();
    expect(screen.getByTestId('bim-max-size')).toHaveTextContent('Maximum size: 32.0 MB');
    const input = screen.getByTestId('bim-upload-input') as HTMLInputElement;
    expect(input.accept).toBe('.ifc');
    expect(screen.getByLabelText('IFC file (.ifc)')).toBe(input);
    expect(screen.queryByTestId('bim-current-product')).not.toBeInTheDocument();
    expect(screen.queryByTestId('bim-withdraw')).not.toBeInTheDocument();
  });

  it('renders the supported profile generically, including keys this screen has never heard of', async () => {
    mount({});
    const body = await screen.findByTestId('bim-profile-body', undefined, WAIT);
    expect(screen.getByTestId('bim-profile').tagName).toBe('DETAILS');          // collapsible
    expect(body).toHaveTextContent('It states what is implemented and tested');
    expect(body).toHaveTextContent('IFC2X3, IFC4');                              // schemas
    expect(body).toHaveTextContent('IfcSIUnit LENGTHUNIT METRE');                // units
    expect(body).toHaveTextContent('conversion-based length units (foot, inch)'); // what is rejected
    expect(body).toHaveTextContent('map_conversion');                            // georeferencing options (list of objects)
    expect(body).toHaveTextContent('site_reference');
    expect(body).toHaveTextContent('IfcBooleanResult, CSG solids');              // geometry rejected
    expect(within(body).getByText('a key added later')).toBeInTheDocument();     // unknown key → key / value
    expect(body).toHaveTextContent('x, y');
  });

  it('a profile that cannot be loaded does not take the section down', async () => {
    mount({ [`GET ${BIM_PROFILE}`]: () => ({ status: 503, body: { detail: { code: 'twin-unavailable', message: 'The building registry did not answer.' } } }) });
    expect(await screen.findByTestId('bim-profile-error', undefined, WAIT)).toHaveTextContent('The building registry did not answer.');
    expect(screen.getByTestId('bim-upload-submit')).toBeInTheDocument();
  });

  it('shows the current product card and every IFC submission with its status', async () => {
    const current = product();
    const rejected = product({
      product_uid: 'bim-0', status: 'rejected', current: false, published: false, original_retained: false,
      reasons: [{ code: 'bim.no_georeferencing', message: 'The file has no georeferencing. Add an IfcMapConversion or IfcSite reference.' }],
      recorded_at: '2026-12-09T08:00:00Z',
    });
    const withdrawn = product({ product_uid: 'bim-w', status: 'withdrawn', current: false, published: false, recorded_at: '2026-12-08T08:00:00Z' });
    mount({
      [`GET ${BIM}`]: () => ({ body: linkedBim({ current_product_uid: 'bim-1', current, products: [current, rejected, withdrawn] }) }),
    });

    const card = await screen.findByTestId('bim-current-product', undefined, WAIT);
    expect(card).toHaveAttribute('data-product', 'bim-1');
    expect(screen.getByTestId('bim-private-note')).toHaveTextContent('Visible to you only — there is no public BIM product');
    expect(screen.getByTestId('bim-fact-schema')).toHaveTextContent('IFC4');
    expect(screen.getByTestId('bim-fact-storeys')).toHaveTextContent('3');
    expect(screen.getByTestId('bim-fact-exterior')).toHaveTextContent('9');
    expect(screen.getByTestId('bim-fact-interior')).toHaveTextContent('7');
    expect(screen.getByTestId('bim-fact-element-counts')).toHaveTextContent('IfcWall: 12, IfcSlab: 4');
    expect(screen.getByTestId('bim-converter')).toHaveTextContent('pe-ifc-tiles 1.0.0');
    expect(screen.getByTestId('bim-original')).toHaveTextContent('sha256 b1c2d3e4f5a6…');
    expect(screen.getByTestId('bim-original').textContent).not.toContain(SHA_B);
    expect(screen.getByTestId('bim-provenance')).toHaveTextContent('Source: Owner IFC upload (owner.bim_ifc)');
    expect(screen.getByTestId('bim-provenance')).toHaveTextContent('processed by pe-ifc-tiles 1.0.0');
    expect(screen.getByTestId('bim-limitations')).toHaveTextContent('not verified against any datum');
    expect(card).toHaveTextContent('originating system');                         // a fact the card has no field for
    expect(within(card).queryAllByRole('link')).toEqual([]);                      // no download

    expect(screen.getByTestId('bim-product-status-bim-1')).toHaveTextContent('Accepted');
    expect(screen.getByTestId('bim-product-status-bim-0')).toHaveTextContent('Rejected');
    expect(screen.getByTestId('bim-product-bim-0')).toHaveTextContent('The file has no georeferencing.');
    expect(screen.getByTestId('bim-product-status-bim-w')).toHaveTextContent('Withdrawn');
    expect(screen.getAllByTestId(/^bim-product-status-/)).toHaveLength(3);
  });

  it('a product without provenance says PROVENANCE MISSING', async () => {
    const current = product({ provenance: null });
    mount({ [`GET ${BIM}`]: () => ({ body: linkedBim({ current_product_uid: 'bim-1', current, products: [current] }) }) });
    expect(await screen.findByTestId('bim-provenance-missing', undefined, WAIT)).toHaveTextContent('PROVENANCE MISSING');
  });

  it('a BIM answer that is not linked, or fails, is shown — with no upload control', async () => {
    mount({
      [`GET ${BIM}`]: () => ({
        body: { property_id: 'p-1', linked: false, link_status: 'unchecked', not_linked: { code: 'building_not_linked', message: NOT_LINKED_MESSAGE }, configured: true, max_bytes: 33554432 },
      }),
    });
    expect(await screen.findByTestId('bim-not-linked', undefined, WAIT)).toHaveTextContent(NOT_LINKED_MESSAGE);
    expect(screen.queryByTestId('bim-upload-input')).not.toBeInTheDocument();
  });

  it('503 on the BIM read: message and retry, no upload control', async () => {
    let n = 0;
    mount({
      [`GET ${BIM}`]: () => {
        n += 1;
        return n === 1
          ? { status: 503, body: { detail: { code: 'twin-not-configured', message: 'Building condition records are not available on this deployment yet' } } }
          : { body: linkedBim() };
      },
    });
    const box = await screen.findByTestId('bim-error', undefined, WAIT);
    expect(box).toHaveAttribute('data-code', 'twin-not-configured');
    expect(box).toHaveTextContent('not available on this deployment yet');
    expect(screen.queryByTestId('bim-upload-input')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('bim-retry'));
    expect(await screen.findByTestId('bim-upload-input', undefined, WAIT)).toBeInTheDocument();
  });
});

describe('BIM section — upload', () => {
  it('accepted (201): sends the file as multipart `file`, shows the outcome, and re-reads the submissions', async () => {
    const accepted = product({ product_uid: 'bim-2' });
    let reads = 0;
    const api = mount({
      [`GET ${BIM}`]: () => {
        reads += 1;
        return { body: reads === 1 ? linkedBim() : linkedBim({ current_product_uid: 'bim-2', current: accepted, products: [accepted] }) };
      },
      [`POST ${BIM}`]: () => ({ status: 201, body: outcome({ limitations: ['Openings are not subtracted.'] }) }),
    });
    await upload(ifc('house.ifc'));

    const box = await screen.findByTestId('bim-outcome', undefined, WAIT);
    expect(box).toHaveAttribute('data-status', 'accepted');
    expect(box).toHaveAttribute('data-http', '201');
    expect(box).toHaveAttribute('data-replay', 'false');
    expect(box).toHaveTextContent('It is now the current model — visible to you only.');
    expect(box).toHaveTextContent('Openings are not subtracted.');
    expect(screen.queryByTestId('bim-reason')).not.toBeInTheDocument();

    const form = postedForm(api, BIM);
    expect(formKeys(form)).toEqual(['file']);
    const sent = form.get('file') as File;
    expect(sent.name).toBe('house.ifc');
    expect(sent.size).toBe(64);

    expect(await screen.findByTestId('bim-current-product', undefined, WAIT)).toHaveAttribute('data-product', 'bim-2');
    expect(reads).toBeGreaterThanOrEqual(2);
  });

  it('rejected (422 with the outcome at top level): every reason message is shown; nothing is published', async () => {
    const api = mount({
      [`POST ${BIM}`]: () => ({
        status: 422,
        body: outcome({
          product_uid: 'bim-3', status: 'rejected', published: false, original_retained: false,
          reasons: [
            { code: 'bim.unit_unsupported', message: 'The length unit is FOOT. Export the model in metres (IfcSIUnit METRE).' },
            { code: 'bim.no_georeferencing', message: 'The file has no georeferencing. Add an IfcMapConversion or an IfcSite reference point.' },
          ],
        }),
      }),
    });
    await upload(ifc());

    const box = await screen.findByTestId('bim-outcome', undefined, WAIT);
    expect(box).toHaveAttribute('data-status', 'rejected');
    expect(box).toHaveAttribute('data-http', '422');
    expect(box).toHaveAttribute('role', 'alert');
    const reasons = screen.getAllByTestId('bim-reason');
    expect(reasons.map((r) => r.textContent)).toEqual([
      'The length unit is FOOT. Export the model in metres (IfcSIUnit METRE).',
      'The file has no georeferencing. Add an IfcMapConversion or an IfcSite reference point.',
    ]);
    expect(reasons.map((r) => r.getAttribute('data-code'))).toEqual(['bim.unit_unsupported', 'bim.no_georeferencing']);
    expect(screen.getByTestId('bim-outcome-published')).toHaveTextContent('Not published. The original file was not kept.');
    expect(box).not.toHaveTextContent('It is now the current model');
    expect(screen.queryByTestId('bim-upload-error')).not.toBeInTheDocument();     // an outcome, not a crash
    expect(screen.queryByTestId('bim-current-product')).not.toBeInTheDocument();
    expect(posts(api, BIM)).toHaveLength(1);
  });

  it('quarantined (422): says the file was isolated, with the reason', async () => {
    mount({
      [`POST ${BIM}`]: () => ({
        status: 422,
        body: outcome({
          product_uid: null, status: 'quarantined', published: false, original_retained: true, facts: {},
          reasons: [{ code: 'bim.not_step', message: 'The file is not ISO 10303-21 text: it does not start with ISO-10303-21.' }],
        }),
      }),
    });
    await upload(ifc('renamed.ifc'));

    const box = await screen.findByTestId('bim-outcome', undefined, WAIT);
    expect(box).toHaveAttribute('data-status', 'quarantined');
    expect(box).toHaveTextContent('Quarantined');
    expect(box).toHaveTextContent('It was isolated and will never be processed or shown.');
    expect(screen.getByTestId('bim-reason')).toHaveTextContent('The file is not ISO 10303-21 text: it does not start with ISO-10303-21.');
    expect(screen.getByTestId('bim-outcome-published')).toHaveTextContent('Not published. The original file is held in isolation.');
  });

  it('replay (200): the same file is already the current model — nothing changed', async () => {
    const current = product();
    mount({
      [`GET ${BIM}`]: () => ({ body: linkedBim({ current_product_uid: 'bim-1', current, products: [current] }) }),
      [`POST ${BIM}`]: () => ({ status: 200, body: outcome({ product_uid: 'bim-1', replay: true }) }),
    });
    await upload(ifc());

    const box = await screen.findByTestId('bim-outcome', undefined, WAIT);
    expect(box).toHaveAttribute('data-status', 'accepted');
    expect(box).toHaveAttribute('data-http', '200');
    expect(box).toHaveAttribute('data-replay', 'true');
    expect(box).toHaveTextContent('This exact file is already the current model. Nothing was changed.');
  });

  it('other failures are errors with the server message: 413 string detail, 422 without an outcome body', async () => {
    let n = 0;
    mount({
      [`POST ${BIM}`]: () => {
        n += 1;
        return n === 1
          ? { status: 413, body: { detail: 'The IFC file exceeds 32 MB.' } }
          : { status: 422, body: { detail: [{ loc: ['body', 'file'], msg: 'Field required', type: 'missing' }] } };
      },
    });
    await upload(ifc());
    const error = await screen.findByTestId('bim-upload-error', undefined, WAIT);
    expect(error).toHaveAttribute('data-source', 'server');
    expect(error).toHaveTextContent('The IFC file exceeds 32 MB.');
    expect(screen.queryByTestId('bim-outcome')).not.toBeInTheDocument();

    await upload(ifc());
    await waitFor(() => expect(screen.getByTestId('bim-upload-error')).toHaveTextContent('Field required'), WAIT);
    expect(screen.queryByTestId('bim-outcome')).not.toBeInTheDocument();
  });

  it('client-side: no file, a file that is not .ifc, and a file over max_bytes are not sent', async () => {
    const api = mount({
      [`GET ${BIM}`]: () => ({ body: linkedBim({ max_bytes: 100 }) }),
      [`POST ${BIM}`]: () => ({ status: 201, body: outcome({}) }),
    });
    await screen.findByTestId('bim-upload-input', undefined, WAIT);

    await act(async () => { fireEvent.click(screen.getByTestId('bim-upload-submit')); });
    expect(screen.getByTestId('bim-upload-error')).toHaveTextContent('Choose an IFC file (.ifc) to upload.');

    await upload(new File(['PK'], 'model.ifczip', { type: 'application/zip' }));
    expect(screen.getByTestId('bim-upload-error')).toHaveTextContent('ifcZIP and ifcXML are not supported');

    await upload(ifc('big.ifc', 101));
    expect(screen.getByTestId('bim-upload-error')).toHaveTextContent('The IFC file is larger than 100 B.');
    expect(screen.getByTestId('bim-upload-error')).toHaveAttribute('data-source', 'form');

    expect(posts(api, BIM)).toEqual([]);
  });
});

describe('BIM section — withdraw', () => {
  const WITHDRAWAL = `${BIM}/bim-1/withdrawal`;

  it('asks for confirmation and a reason, posts the reason, and shows the model gone after the re-read', async () => {
    const current = product();
    let withdrawn = false;
    const api = mount({
      [`GET ${BIM}`]: () => ({
        body: withdrawn
          ? linkedBim({ products: [product({ status: 'withdrawn', current: false, published: false })] })
          : linkedBim({ current_product_uid: 'bim-1', current, products: [current] }),
      }),
      [`POST ${WITHDRAWAL}`]: () => {
        withdrawn = true;
        return { body: { property_id: 'p-1', status: 'withdrawn', withdrawn_product_uid: 'bim-1', note: 'The BIM product was withdrawn; its record is kept.' } };
      },
    });

    fireEvent.click(await screen.findByTestId('bim-withdraw', undefined, WAIT));
    expect(posts(api, WITHDRAWAL)).toEqual([]);                                  // the first click only asks
    expect(screen.getByTestId('bim-withdraw-confirm')).toHaveTextContent('Withdraw this model?');
    const reason = screen.getByTestId('bim-withdraw-reason');
    expect(screen.getByLabelText('Reason (optional)')).toBe(reason);
    fireEvent.change(reason, { target: { value: '  Superseded by the as-built model  ' } });
    await act(async () => {
      fireEvent.click(screen.getByTestId('bim-withdraw-confirm-button'));
    });

    expect(await screen.findByTestId('bim-withdrawn', undefined, WAIT)).toHaveTextContent('The BIM product was withdrawn; its record is kept.');
    const form = postedForm(api, WITHDRAWAL);
    expect(formEntries(form)).toEqual([['reason', 'Superseded by the as-built model']]);
    await waitFor(() => expect(screen.queryByTestId('bim-current-product')).not.toBeInTheDocument(), WAIT);
    expect(screen.getByTestId('bim-no-current')).toBeInTheDocument();
    expect(screen.getByTestId('bim-product-status-bim-1')).toHaveTextContent('Withdrawn');
  });

  it('"Keep the model" cancels without a request; a refused withdrawal shows the server message and keeps the model', async () => {
    const current = product();
    const api = mount({
      [`GET ${BIM}`]: () => ({ body: linkedBim({ current_product_uid: 'bim-1', current, products: [current] }) }),
      [`POST ${WITHDRAWAL}`]: () => ({ status: 409, body: { detail: { code: 'not_current', message: 'This product is not the current model.' } } }),
    });

    fireEvent.click(await screen.findByTestId('bim-withdraw', undefined, WAIT));
    fireEvent.click(screen.getByTestId('bim-withdraw-cancel'));
    expect(screen.queryByTestId('bim-withdraw-confirm')).not.toBeInTheDocument();
    expect(posts(api, WITHDRAWAL)).toEqual([]);

    fireEvent.click(screen.getByTestId('bim-withdraw'));
    await act(async () => {
      fireEvent.click(screen.getByTestId('bim-withdraw-confirm-button'));
    });
    expect(await screen.findByTestId('bim-withdraw-error', undefined, WAIT)).toHaveTextContent('This product is not the current model.');
    expect(screen.getByTestId('bim-current-product')).toBeInTheDocument();
    expect(formKeys(postedForm(api, WITHDRAWAL))).toEqual([]);          // no reason typed → the server's default
  });
});
