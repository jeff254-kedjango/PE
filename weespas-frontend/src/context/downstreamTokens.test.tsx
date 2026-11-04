// The commerce (downstream) token lifecycle in the real AuthProvider + react-query:
//  * a rotated Weespas token (phone / password change, sign out other devices) mints a NEW
//    commerce token — the cached one carries the revoked epoch;
//  * commerce refusing its token → one re-mint from the current Weespas token and the request
//    re-sent with it, the Weespas session untouched; concurrent refusals share that one mint, and
//    a refusal of the FRESH token straight after is not re-minted again (no loop).
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import { useAuth } from './AuthContext';
import { useCommerceSession } from '../hooks/useCommerceSession';
import { DownstreamAuthError } from '../api/config';
import { getMarkets, type CommerceSession } from '../api/commerce';
import { VERIFIED_USER, mockApi, renderWithAuth } from '../test-utils/authHarness';

let auth: ReturnType<typeof useAuth>;
let commerce: CommerceSession | null = null;
const Probe = () => {
  auth = useAuth();
  const { session } = useCommerceSession();
  commerce = session;
  return (
    <>
      <div data-testid="authed">{String(auth.isAuthenticated)}</div>
      <div data-testid="commerce">{session?.token ?? 'none'}</div>
    </>
  );
};

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('weespas_token', 'old-token');
  localStorage.setItem('weespas_user', JSON.stringify(VERIFIED_USER));
});
afterEach(() => {
  vi.unstubAllGlobals();
});

function commerceApi(refuse: (bearer: string) => boolean = () => false) {
  let minted = 0;
  return mockApi({
    'GET /weesstock/markets': (call) =>
      refuse(new Headers(call.headers as HeadersInit).get('Authorization') ?? '')
        ? { status: 401, body: { detail: 'Session revoked' } }
        : { body: { entries: [] } },
    'GET /auth/me': () => ({ body: VERIFIED_USER }),
    'GET /commerce/session-token': (call) => {
      minted += 1;
      const weespas = call.headers.Authorization.replace('Bearer ', '');
      return { body: { token: `commerce-${minted}-from-${weespas}`, commerce_url: 'http://commerce.test' } };
    },
  });
}

describe('downstream (commerce) tokens', () => {
  it('a rotated Weespas token mints a fresh commerce token from the NEW credentials', async () => {
    const api = commerceApi();
    renderWithAuth(<Probe />);
    await waitFor(() => expect(screen.getByTestId('commerce')).toHaveTextContent('commerce-1-from-old-token'));

    act(() => auth.adoptToken('rotated-token'));
    await waitFor(() => expect(screen.getByTestId('commerce')).toHaveTextContent('commerce-2-from-rotated-token'));
    expect(screen.getByTestId('authed')).toHaveTextContent('true');
    // Every mint after the rotation used the new token; the revoked one was never sent again.
    const after = api.callsTo('GET /commerce/session-token').slice(1);
    expect(after.every((c) => c.headers.Authorization === 'Bearer rotated-token')).toBe(true);
  });

  it('a commerce refusal re-mints once, re-sends the request, keeps the Weespas session, and does not loop', async () => {
    // commerce refuses the first commerce token only (as if it had expired).
    const api = commerceApi((bearer) => bearer.startsWith('Bearer commerce-1-'));
    renderWithAuth(<Probe />);
    await waitFor(() => expect(screen.getByTestId('commerce')).toHaveTextContent('commerce-1'));
    const stale = commerce!;

    // Two requests refused at once share ONE renewal and both succeed with the fresh token.
    await expect(Promise.all([getMarkets(stale), getMarkets(stale)])).resolves.toEqual([{ entries: [] }, { entries: [] }]);
    expect(api.callsTo('GET /commerce/session-token')).toHaveLength(2);
    await waitFor(() => expect(screen.getByTestId('commerce')).toHaveTextContent('commerce-2-from-old-token'));
    expect(localStorage.getItem('weespas_token')).toBe('old-token');
    expect(screen.getByTestId('authed')).toHaveTextContent('true');
  });

  it('a refusal of the freshly minted token is an error, with no further mint', async () => {
    const api = commerceApi(() => true);   // commerce refuses every token
    renderWithAuth(<Probe />);
    await waitFor(() => expect(screen.getByTestId('commerce')).toHaveTextContent('commerce-1'));
    const first = await getMarkets(commerce!).catch((e) => e);
    expect(first).toBeInstanceOf(DownstreamAuthError);
    const again = await getMarkets(commerce!).catch((e) => e);
    expect(again).toBeInstanceOf(DownstreamAuthError);
    expect(api.callsTo('GET /commerce/session-token')).toHaveLength(2);   // initial + ONE renewal
    expect(localStorage.getItem('weespas_token')).toBe('old-token');
  });
});
