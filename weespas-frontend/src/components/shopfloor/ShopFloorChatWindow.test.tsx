// The customer's floating chat window: quick prompts and their expiry, window state, privacy
// indicators, the launcher, calls, and accessibility.
import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ShopFloorProvider } from './ShopFloorContext';
import ShopFloorChatWindow from './ShopFloorChatWindow';
import ShopFloorLauncher from './ShopFloorLauncher';
import { resetMicForTests } from './mic';
import type { SfCustomerSync, SfPrompt } from '../../api/shopfloor';
import {
  callDoc, conversation, customerSync, mockMicrophone, mockPeerConnection, mockShopFloorApi, problem, settings,
  shopMessage, SHOP, type SfReply,
} from '../../test-utils/shopFloorHarness';

const auth = vi.hoisted(() => ({ token: 'tok' as string | null }));
vi.mock('../../context/AuthContext', () => ({ useAuth: () => ({ token: auth.token }) }));

const STORAGE_KEY = 'weespas.shopfloor.window';
const BODY = 'Fresh mangoes just arrived — want me to keep two aside?';

const prompt = (over: Partial<SfPrompt> = {}): SfPrompt => ({
  id: 'p-1',
  shop_id: SHOP.shop_id,
  state: 'pending',
  created_at: '2026-12-17T10:00:00+00:00',
  expires_at: '2026-12-17T10:00:10+00:00',
  conversation_id: null,
  shop: { ...SHOP },
  sender: { name: 'Wanjiru K.', role_title: 'Shop assistant', avatar: null },
  body: BODY,
  remaining_ms: 4000,
  ...over,
});

const App: React.FC<{ launcher?: boolean }> = ({ launcher = false }) => (
  <ShopFloorProvider>
    {launcher && <ShopFloorLauncher shopId="shop-1" />}
    <ShopFloorChatWindow />
  </ShopFloorProvider>
);

const flush = async (ms = 0) => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
};

const threadRoutes = (messages = [shopMessage({ body: 'Karibu!' })], conv = conversation()) => ({
  'GET /me/conversations/conv-1/messages': (call: { query: URLSearchParams }): SfReply => {
    const after = Number(call.query.get('after_seq') ?? 0);
    return { body: { conversation: conv, messages: messages.filter((m) => m.seq > after) } };
  },
  'POST /me/conversations/conv-1/read': { body: conv },
});

describe('ShopFloorChatWindow', () => {
  beforeEach(() => {
    auth.token = 'tok';
    sessionStorage.clear();
    resetMicForTests();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    resetMicForTests();
  });

  describe('quick prompts', () => {
    beforeEach(() => {
      vi.useFakeTimers();
    });

    it('shows who is speaking and removes the card exactly at remaining_ms, with no further poll', async () => {
      let served = 0;
      const api = mockShopFloorApi({
        // the first sync carries the prompt; every later poll never answers
        'GET /me/sync': () => {
          served += 1;
          return served === 1 ? { body: customerSync({ prompts: [prompt()] }) } : (new Promise<SfReply>(() => undefined) as unknown as SfReply);
        },
      });
      render(<App />);
      await flush(0);
      const card = screen.getByTestId('sf-prompt');
      expect(screen.getByTestId('sf-prompt-sender')).toHaveTextContent('Wanjiru K.');
      expect(screen.getByTestId('sf-prompt-sender')).toHaveTextContent('Shop assistant');
      expect(screen.getByTestId('sf-prompt-sender')).toHaveTextContent('Mama Mboga');
      expect(screen.getByTestId('sf-prompt-body')).toHaveTextContent(BODY);
      expect(screen.getByTestId('sf-prompt-countdown')).toHaveTextContent('4');
      expect(card).toBeInTheDocument();
      // shown although the window is closed
      expect(screen.queryByTestId('sf-window')).toBeNull();
      // announced politely — without the text
      expect(screen.getByTestId('sf-live')).toHaveTextContent('New prompt from Wanjiru K. at Mama Mboga');
      expect(screen.getByTestId('sf-live')).not.toHaveTextContent('mangoes');

      await flush(2000);
      expect(screen.getByTestId('sf-prompt-countdown')).toHaveTextContent('2');
      await flush(1999);
      expect(screen.getByTestId('sf-prompt')).toBeInTheDocument();
      await flush(1);
      expect(screen.queryByTestId('sf-prompt')).toBeNull();
      expect(document.body.textContent).not.toContain('mangoes');
      expect(api.of('GET', '/me/sync').length).toBeLessThanOrEqual(5);
      // nothing of it was stored
      expect(JSON.stringify({ ...sessionStorage }) + JSON.stringify({ ...localStorage })).not.toContain('mangoes');
    });

    it('a late poll never extends the card, and never brings an expired one back', async () => {
      let served = 0;
      mockShopFloorApi({
        'GET /me/sync': () => {
          served += 1;
          // the server keeps listing it (with a stale, longer remaining time) on every poll
          return { body: customerSync({ prompts: [prompt({ remaining_ms: served === 1 ? 3000 : 9000 })] }) };
        },
      });
      // a shop page would make it poll each second; open the window list to get the same rate
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ state: 'expanded', cid: null }));
      render(<App />);
      await flush(0);
      expect(screen.getByTestId('sf-prompt')).toBeInTheDocument();
      await flush(2999);
      expect(served).toBeGreaterThan(1);
      expect(screen.getByTestId('sf-prompt')).toBeInTheDocument();
      await flush(1);
      expect(screen.queryByTestId('sf-prompt')).toBeNull();
      await flush(5000);
      expect(screen.queryByTestId('sf-prompt')).toBeNull();
      expect(document.body.textContent).not.toContain('mangoes');
    });

    it('is removed as soon as a later sync no longer lists it', async () => {
      let listed = true;
      mockShopFloorApi({ 'GET /me/sync': () => ({ body: customerSync({ prompts: listed ? [prompt({ remaining_ms: 9000 })] : [] }) }) });
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ state: 'expanded', cid: null }));
      render(<App />);
      await flush(0);
      expect(screen.getByTestId('sf-prompt')).toBeInTheDocument();
      listed = false;
      await flush(1000);
      expect(screen.queryByTestId('sf-prompt')).toBeNull();
      expect(document.body.textContent).not.toContain('mangoes');
    });

    it('opening it posts /open and shows the conversation in the window', async () => {
      let opened = false;
      const api = mockShopFloorApi({
        'GET /me/sync': () => ({ body: customerSync(opened ? { conversations: [conversation()] } : { prompts: [prompt()] }) }),
        'POST /prompts/p-1/open': () => { opened = true; return { body: { conversation_id: 'conv-1', state: 'opened' } }; },
        ...threadRoutes([shopMessage({ body: BODY })]),
      });
      render(<App />);
      await flush(0);
      fireEvent.click(screen.getByTestId('sf-prompt-open'));
      expect(screen.queryByTestId('sf-prompt')).toBeNull();
      await flush(0);
      expect(api.of('POST', '/prompts/p-1/open')).toHaveLength(1);
      expect(screen.getByTestId('sf-window')).toHaveAttribute('data-state', 'expanded');
      await flush(1000);
      expect(screen.getByRole('dialog')).toHaveAccessibleName('Chat with Mama Mboga');
      // the opened prompt is now the first message of the persistent conversation
      expect(screen.getByTestId('sf-message')).toHaveTextContent(BODY);
      expect(screen.getByTestId('sf-message')).toHaveAttribute('data-from', 'shop');
    });

    it('an expired prompt answers 410 and says so; dismiss and report call their endpoints', async () => {
      const api = mockShopFloorApi({
        'GET /me/sync': { body: customerSync({ prompts: [prompt(), prompt({ id: 'p-2' }), prompt({ id: 'p-3' })] }) },
        'POST /prompts/p-1/open': problem(410, 'prompt-expired'),
        'POST /prompts/p-2/dismiss': { body: { state: 'dismissed' } },
        'POST /prompts/p-3/report': { body: { report_id: 'r1', state: 'open', blocked: true } },
      });
      render(<App />);
      await flush(0);
      expect(screen.getAllByTestId('sf-prompt')).toHaveLength(3);
      fireEvent.click(screen.getAllByTestId('sf-prompt-open')[0]);
      await flush(0);
      expect(screen.getByTestId('sf-prompt-notice')).toHaveTextContent('This prompt has expired');
      expect(screen.queryByTestId('sf-window')).toBeNull();

      fireEvent.click(screen.getAllByTestId('sf-prompt-dismiss')[0]);
      await flush(0);
      expect(api.of('POST', '/prompts/p-2/dismiss')).toHaveLength(1);
      expect(screen.getAllByTestId('sf-prompt')).toHaveLength(1);

      fireEvent.click(screen.getByTestId('sf-prompt-report'));
      const dialog = screen.getByTestId('sf-prompt-report-dialog');
      expect(dialog).toHaveAttribute('aria-modal', 'true');
      expect(dialog).not.toHaveTextContent('mangoes');
      fireEvent.change(screen.getByTestId('sf-prompt-report-reason'), { target: { value: 'harassment' } });
      fireEvent.click(screen.getByTestId('sf-prompt-report-submit'));
      await flush(0);
      expect(api.of('POST', '/prompts/p-3/report')[0].body).toEqual({ reason: 'harassment', also_block: true });
      expect(screen.queryByTestId('sf-prompt')).toBeNull();
    });
  });

  it('expand / minimise / reopen keeps the thread and the unread badge, and survives a remount', async () => {
    const conv = conversation({ unread: 2 });
    mockShopFloorApi({ 'GET /me/sync': { body: customerSync({ conversations: [conv] }) }, ...threadRoutes(undefined, conv) });
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ state: 'expanded', cid: 'conv-1' }));
    const view = render(<App />);
    expect(await screen.findByText('Karibu!')).toBeInTheDocument();
    expect(screen.getByTestId('sf-window')).toHaveAttribute('data-state', 'expanded');

    fireEvent.click(screen.getByTestId('sf-window-minimise'));
    const minimised = screen.getByTestId('sf-window');
    expect(minimised).toHaveAttribute('data-state', 'minimised');
    expect(minimised).not.toHaveAttribute('role', 'dialog');
    expect(screen.queryByText('Karibu!')).toBeNull();
    expect(screen.getByTestId('sf-unread')).toHaveTextContent('2');
    expect(screen.getByTestId('sf-window-expand')).toHaveAccessibleName('Open your shop chats, 2 unread');
    expect(JSON.parse(sessionStorage.getItem(STORAGE_KEY) as string)).toEqual({ state: 'minimised', cid: 'conv-1' });

    // a reload / route change: still minimised, same conversation
    view.unmount();
    render(<App />);
    expect(await screen.findByTestId('sf-unread')).toHaveTextContent('2');
    fireEvent.click(screen.getByTestId('sf-window-expand'));
    expect(screen.getByTestId('sf-window')).toHaveAttribute('data-state', 'expanded');
    expect(await screen.findByText('Karibu!')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('sf-window-close'));
    expect(screen.queryByTestId('sf-window')).toBeNull();
    expect(JSON.parse(sessionStorage.getItem(STORAGE_KEY) as string).state).toBe('closed');
  });

  it('lists several conversations and opens the one chosen', async () => {
    const other = conversation({ id: 'conv-2', shop: { shop_id: 'shop-2', name: 'Duka la Juma', avatar_url: null, development_data: false }, unread: 1 });
    mockShopFloorApi({ 'GET /me/sync': { body: customerSync({ conversations: [conversation(), other] }) }, ...threadRoutes() });
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ state: 'expanded', cid: null }));
    render(<App />);
    const items = await screen.findAllByTestId('sf-conversation-item');
    expect(items).toHaveLength(2);
    expect(items[1]).toHaveTextContent('Duka la Juma');
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Your shop chats');
    fireEvent.click(items[0]);
    expect(await screen.findByText('Karibu!')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('sf-back'));
    expect(await screen.findAllByTestId('sf-conversation-item')).toHaveLength(2);
  });

  describe('privacy', () => {
    const open = async (sync: Partial<SfCustomerSync>) => {
      mockShopFloorApi({ 'GET /me/sync': { body: customerSync({ conversations: [conversation()], ...sync }) }, ...threadRoutes() });
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ state: 'expanded', cid: 'conv-1' }));
      const view = render(<App />);
      await screen.findByText('Karibu!');
      return view;
    };

    it.each([
      ['pseudonymous', 'Shown to shops as: a visitor (your name and photo are hidden)'],
      ['named', 'Shown to shops as: your name and photo'],
      ['hidden', 'Shown to shops as: hidden — shops cannot see you'],
    ] as const)('says how shops see a %s customer', async (visibility, text) => {
      await open({ settings: settings({ presence_visibility: visibility }) });
      expect(screen.getByTestId('sf-privacy-indicator')).toHaveTextContent(text);
      expect(screen.getByTestId('sf-privacy-indicator')).toHaveTextContent('Phone number: not shared');
    });

    it('says when the phone number is shared', async () => {
      await open({ settings: settings({ share_phone_with_shops: true }) });
      expect(screen.getByTestId('sf-privacy-indicator')).toHaveTextContent('Phone number: shared with shops you talk to');
    });

    it('marks development data and unknown provenance; a real shop has no badge', async () => {
      const view = await open({});
      expect(screen.getByTestId('sf-dev-badge')).toHaveTextContent('Development data');
      view.unmount();
      vi.unstubAllGlobals();
      const unknown = conversation({ shop: { ...SHOP, development_data: null } });
      mockShopFloorApi({ 'GET /me/sync': { body: customerSync({ conversations: [unknown] }) }, ...threadRoutes(undefined, unknown) });
      const second = render(<App />);
      expect(await screen.findByTestId('sf-dev-badge')).toHaveTextContent('Provenance unknown');
      second.unmount();
      vi.unstubAllGlobals();
      const real = conversation({ shop: { ...SHOP, development_data: false } });
      mockShopFloorApi({ 'GET /me/sync': { body: customerSync({ conversations: [real] }) }, ...threadRoutes(undefined, real) });
      render(<App />);
      await screen.findByText('Karibu!');
      expect(screen.queryByTestId('sf-dev-badge')).toBeNull();
    });

    it('changes the settings with PUT /me/settings and reflects them at once', async () => {
      let current = settings();
      const api = mockShopFloorApi({
        'GET /me/sync': () => ({ body: customerSync({ conversations: [conversation()], settings: current }) }),
        'PUT /me/settings': (call) => { current = settings({ ...current, ...call.body }); return { body: current }; },
        ...threadRoutes(),
      });
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ state: 'expanded', cid: 'conv-1' }));
      render(<App />);
      await screen.findByText('Karibu!');
      fireEvent.click(screen.getByTestId('sf-privacy-settings'));
      const popover = screen.getByTestId('sf-privacy-popover');
      expect(popover).toHaveAttribute('role', 'dialog');
      expect(screen.getByTestId('sf-privacy-interim')).toHaveTextContent(/interim/);
      expect(screen.getByTestId('sf-privacy-visibility-pseudonymous')).toBeChecked();

      fireEvent.click(screen.getByTestId('sf-privacy-visibility-hidden'));
      await waitFor(() => expect(api.of('PUT', '/me/settings')).toHaveLength(1));
      expect(api.of('PUT', '/me/settings')[0].body).toEqual({ presence_visibility: 'hidden' });
      await waitFor(() => expect(screen.getByTestId('sf-privacy-indicator')).toHaveTextContent('hidden — shops cannot see you'));

      fireEvent.click(screen.getByTestId('sf-privacy-phone-toggle'));
      await waitFor(() => expect(api.of('PUT', '/me/settings')).toHaveLength(2));
      expect(api.of('PUT', '/me/settings')[1].body).toEqual({ share_phone_with_shops: true });
      await waitFor(() => expect(screen.getByTestId('sf-privacy-indicator')).toHaveTextContent('shared with shops you talk to'));
      fireEvent.click(screen.getByTestId('sf-privacy-close'));
      expect(screen.queryByTestId('sf-privacy-popover')).toBeNull();
    });
  });

  describe('launcher and accessibility', () => {
    it('the launcher opens the conversation; Escape minimises and focus returns to the launcher', async () => {
      const api = mockShopFloorApi({
        'GET /me/sync': { body: customerSync({ conversations: [conversation()] }) },
        'POST /shops/shop-1/conversation': { body: conversation() },
        ...threadRoutes(),
      });
      render(<App launcher />);
      const launcher = screen.getByTestId('sf-chat-launcher');
      expect(launcher).toHaveAccessibleName('Chat with this shop');
      expect(screen.queryByTestId('sf-window')).toBeNull();
      fireEvent.click(launcher);
      const dialog = await screen.findByRole('dialog');
      expect(api.of('POST', '/shops/shop-1/conversation')).toHaveLength(1);
      expect(dialog).toHaveAttribute('data-testid', 'sf-window');
      expect(dialog).toHaveAttribute('data-state', 'expanded');
      expect(dialog).toHaveAttribute('aria-modal', 'false');
      expect(dialog).toHaveAccessibleName('Chat with Mama Mboga');
      await waitFor(() => expect(dialog).toHaveFocus());
      await screen.findByText('Karibu!');

      // every interactive control is a real, named control
      for (const control of [...screen.getAllByRole('button'), ...screen.getAllByRole('textbox')]) {
        expect(control).toHaveAccessibleName();
        expect(['BUTTON', 'TEXTAREA', 'INPUT']).toContain(control.tagName);
      }
      expect(screen.getByTestId('sf-window-minimise')).toHaveAccessibleName('Minimise chat');
      expect(screen.getByTestId('sf-window-close')).toHaveAccessibleName('Close chat');
      expect(screen.getByTestId('sf-live')).toHaveAttribute('aria-live', 'polite');

      fireEvent.keyDown(screen.getByTestId('sf-message-input'), { key: 'Escape' });
      expect(screen.getByTestId('sf-window')).toHaveAttribute('data-state', 'minimised');
      await waitFor(() => expect(launcher).toHaveFocus());
    });

    it('Escape inside a consent dialog cancels the dialog, not the window', async () => {
      mockShopFloorApi({ 'GET /me/sync': { body: customerSync({ conversations: [conversation()] }) }, ...threadRoutes() });
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ state: 'expanded', cid: 'conv-1' }));
      render(<App />);
      fireEvent.click(await screen.findByTestId('sf-share-location'));
      fireEvent.keyDown(screen.getByTestId('sf-location-consent'), { key: 'Escape' });
      expect(screen.queryByTestId('sf-location-consent')).toBeNull();
      expect(screen.getByTestId('sf-window')).toHaveAttribute('data-state', 'expanded');
    });

    it('a refused launch says why (the customer is not in the shop)', async () => {
      mockShopFloorApi({ 'GET /me/sync': { body: customerSync() }, 'POST /shops/shop-1/conversation': problem(409, 'not-in-shop') });
      render(<App launcher />);
      fireEvent.click(screen.getByTestId('sf-chat-launcher'));
      expect(await screen.findByTestId('sf-launcher-error')).toHaveTextContent(/Open the shop/);
      expect(screen.queryByTestId('sf-window')).toBeNull();
    });

    it('renders nothing for a signed-out visitor and polls nothing', async () => {
      auth.token = null;
      const api = mockShopFloorApi({});
      render(<App launcher />);
      expect(screen.queryByTestId('sf-chat-launcher')).toBeNull();
      expect(screen.queryByTestId('sf-window')).toBeNull();
      await new Promise((r) => setTimeout(r, 30));
      expect(api.calls).toHaveLength(0);
    });
  });

  it('a call needs microphone consent first, shows who answered and that it is not recorded, and survives minimising', async () => {
    const mic = mockMicrophone();
    mockPeerConnection();
    let state: 'ringing' | 'accepted' = 'ringing';
    const answered = () => callDoc({ state, answered_by: state === 'accepted' ? { name: 'Wanjiru K.', role_title: 'Shop assistant' } : null });
    const api = mockShopFloorApi({
      'GET /me/sync': { body: customerSync({ conversations: [conversation()] }) },
      ...threadRoutes(),
      'POST /me/conversations/conv-1/calls': { status: 201, body: callDoc() },
      'GET /ice-config': { body: { ice_servers: [] } },
      'GET /me/calls/call-1/signal': () => ({ body: { call: answered(), signals: [], next: 0 } }),
      'POST /me/calls/call-1/signal': { body: { queued: 1 } },
      'POST /me/calls/call-1/end': { body: callDoc({ state: 'ended' }) },
    });
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ state: 'expanded', cid: 'conv-1' }));
    render(<App />);
    fireEvent.click(await screen.findByTestId('sf-call-start'));
    const consent = await screen.findByTestId('sf-mic-consent');
    expect(consent).toHaveTextContent(/live voice call/);
    expect(mic.getUserMedia).not.toHaveBeenCalled();
    expect(api.of('POST', '/me/conversations/conv-1/calls')).toHaveLength(0);

    fireEvent.click(screen.getByTestId('sf-mic-consent-accept'));
    const panel = await screen.findByTestId('sf-call-panel');
    expect(mic.getUserMedia).toHaveBeenCalledTimes(1);
    expect(panel).toHaveAttribute('data-state', 'ringing');
    expect(panel).toHaveTextContent('This call is not recorded.');
    expect(screen.getByTestId('sf-mic-indicator')).toBeInTheDocument();
    expect(screen.getByTestId('sf-call-start')).toBeDisabled();
    expect(screen.getByTestId('sf-voice-record')).toBeDisabled();

    state = 'accepted';
    await waitFor(() => expect(screen.getByTestId('sf-call-panel')).toHaveAttribute('data-state', 'accepted'), { timeout: 3000 });
    expect(screen.getByTestId('sf-call-answered-by')).toHaveTextContent('Answered by Wanjiru K. · Shop assistant');

    // minimised, or "closed": the call and its indicator stay
    fireEvent.click(screen.getByTestId('sf-window-close'));
    expect(screen.getByTestId('sf-window')).toHaveAttribute('data-state', 'minimised');
    expect(screen.getByTestId('sf-call-panel')).toBeInTheDocument();
    expect(screen.getByTestId('sf-mic-indicator')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('sf-call-mute'));
    expect(mic.streams[0].tracks[0].enabled).toBe(false);
    expect(screen.getByTestId('sf-call-mute')).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(screen.getByTestId('sf-call-end'));
    await waitFor(() => expect(screen.getByTestId('sf-call-panel')).toHaveAttribute('data-state', 'ended'));
    expect(api.of('POST', '/me/calls/call-1/end')).toHaveLength(1);
    expect(mic.streams[0].tracks[0].readyState).toBe('ended');
    expect(screen.queryByTestId('sf-mic-indicator')).toBeNull();
    fireEvent.click(screen.getByTestId('sf-call-dismiss'));
    expect(screen.queryByTestId('sf-call-panel')).toBeNull();
  });
});
