// The shop-floor API client: error mapping, paths and what an upload carries.
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  callBase, conversationBase, fetchCustomerSync, sendAttachment, sendLocationMessage, sendPrompt, sfErrorMessage,
  sfMessageOf, ShopFloorError,
} from './shopfloor';
import { customerSync, mockShopFloorApi, problem } from '../test-utils/shopFloorHarness';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('shop-floor API client', () => {
  it('sends the Weespas bearer and never lets the sync document be cached', async () => {
    const api = mockShopFloorApi({ 'GET /me/sync': { body: customerSync() } });
    await fetchCustomerSync('tok-1');
    expect(api.calls[0].headers.Authorization).toBe('Bearer tok-1');
    const init = api.fetchMock.mock.calls[0][1] as RequestInit;
    expect(init.cache).toBe('no-store');
    expect(init.credentials).toBe('include');
  });

  it('turns a refusal into a ShopFloorError carrying the code, and a human sentence', async () => {
    mockShopFloorApi({ 'POST /shops/s1/prompts': problem(429, 'rate-limited', { retry_after: 7 }) });
    const err = await sendPrompt('t', 's1', 'ref-12345678', 'hello').catch((e) => e);
    expect(err).toBeInstanceOf(ShopFloorError);
    expect(err.status).toBe(429);
    expect(err.code).toBe('rate-limited');
    expect(err.retryAfter).toBe(7);
    expect(err.message).toMatch(/Try again in 7 s/);
  });

  it.each([
    ['blocked', /blocked/i],
    ['conversation-ended', /ended/i],
    ['customer-not-present', /no longer in the shop/i],
    ['prompt-expired', /^This prompt has expired$/],
    ['location-consent-required', /consent/i],
    ['microphone-consent-required', /consent/i],
    ['call-initiation-gated', /started by the customer/i],
    ['permission-denied', /permission/i],
    ['not-found', /not be found/i],
    ['shop-floor-unavailable', /temporarily unavailable/i],
  ])('has a short message for %s', (code, pattern) => {
    expect(sfErrorMessage(code)).toMatch(pattern);
  });

  it('a network failure is reported as such, an unknown code generically', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('offline'); }));
    const err = await fetchCustomerSync('t').catch((e) => e);
    expect(sfMessageOf(err)).toMatch(/Could not reach the server/);
    expect(sfErrorMessage('something-new')).toMatch(/Something went wrong/);
  });

  it('builds each side\'s conversation and call prefix', () => {
    expect(conversationBase('customer', 'c 1')).toBe('/me/conversations/c%201');
    expect(conversationBase('shop', 'c1', 's1')).toBe('/shops/s1/conversations/c1');
    expect(callBase('customer', 'k1')).toBe('/me/calls/k1');
    expect(callBase('shop', 'k1', 's1')).toBe('/shops/s1/calls/k1');
  });

  it('a location message always states consent; a voice note states microphone consent', async () => {
    const api = mockShopFloorApi({
      'POST /me/conversations/c1/messages': { status: 201, body: {} },
      'POST /me/conversations/c1/attachments': { status: 201, body: {} },
    });
    await sendLocationMessage('t', '/me/conversations/c1', { lat: 1, lng: 2, accuracy_m: 3 }, 'c_1');
    expect(api.calls[0].body).toEqual({ kind: 'location', lat: 1, lng: 2, accuracy_m: 3, consent: true, client_id: 'c_1' });

    await sendAttachment('t', '/me/conversations/c1', {
      file: new Blob(['a'], { type: 'audio/webm' }), filename: 'v.webm', kind: 'audio', durationMs: 1500.4, micConsent: true, clientId: 'c_2',
    });
    const form = api.calls[1].body as FormData;
    expect(form.get('kind')).toBe('audio');
    expect(form.get('duration_ms')).toBe('1500');
    expect(form.get('mic_consent')).toBe('true');
    expect(form.get('file')).toBeInstanceOf(Blob);
    // multipart: the browser sets the boundary, so no JSON content type is forced
    expect(api.calls[1].headers['Content-Type']).toBeUndefined();
  });
});
