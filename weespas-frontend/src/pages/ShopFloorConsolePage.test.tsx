// The shop-floor console: what each capability opens, prompts and their outcomes, conversations,
// and incoming calls (a member answers; a member never starts one).
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ShopFloorConsolePage, { ShopFloorConsole } from './ShopFloorConsolePage';
import { resetMicForTests } from '../components/shopfloor/mic';
import type { SfPrompt, SfShopSync } from '../api/shopfloor';
import {
  callDoc, FakePeerConnection, mockMicrophone, mockPeerConnection, mockShopFloorApi, problem, shopConversation,
  shopMessage, shopSync, SHOP, type SfReply,
} from '../test-utils/shopFloorHarness';

const auth = vi.hoisted(() => ({ token: 'tok' as string | null }));
vi.mock('../context/AuthContext', () => ({ useAuth: () => ({ token: auth.token }) }));

const SYNC = 'GET /shops/shop-1/sync';
const CONV = '/shops/shop-1/conversations/conv-1';
const visitor = { presence_ref: 'ref-aaaaaaaa', label: 'Visitor 4F2A', avatar: null, named: false, conversation_id: null as string | null };

const memberPrompt = (over: Partial<SfPrompt> = {}): SfPrompt => ({
  id: 'p-1', shop_id: SHOP.shop_id, state: 'pending', created_at: '2026-12-17T09:59:57+00:00',
  expires_at: '2026-12-17T10:00:07+00:00', conversation_id: null, presence_ref: visitor.presence_ref, customer_label: visitor.label,
  ...over,
});

const renderConsole = () => render(
  <MemoryRouter><ShopFloorConsole token="tok" shopId="shop-1" /></MemoryRouter>,
);

const threadRoutes = (conv = shopConversation()) => ({
  [`GET ${CONV}/messages`]: { body: { conversation: conv, messages: [shopMessage({ mine: true, status: 'sent', body: 'How can we help?' })] } },
  [`POST ${CONV}/read`]: { body: conv },
});

describe('ShopFloorConsole', () => {
  beforeEach(() => {
    auth.token = 'tok';
    resetMicForTests();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    resetMicForTests();
  });

  it.each([403, 404])('a person without access gets one refusal and nothing else (%i)', async (status) => {
    mockShopFloorApi({ [SYNC]: problem(status, status === 403 ? 'permission-denied' : 'not-found') });
    renderConsole();
    expect(await screen.findByTestId('sfc-denied')).toHaveTextContent("You do not have access to this shop's floor");
    expect(screen.getByTestId('sfc-root')).toBeInTheDocument();
    expect(screen.queryByTestId('sfc-presence')).toBeNull();
    expect(screen.queryByTestId('sfc-conversations')).toBeNull();
    expect(screen.queryByTestId('sfc-calls')).toBeNull();
  });

  it.each([
    [{ presence: true, conversations: false, profile: false }, ['sfc-presence'], ['sfc-conversations', 'sfc-calls']],
    [{ presence: false, conversations: true, profile: false }, ['sfc-conversations', 'sfc-calls'], ['sfc-presence']],
    [{ presence: true, conversations: true, profile: true }, ['sfc-presence', 'sfc-conversations', 'sfc-calls'], []],
  ] as const)('renders only the sections the capabilities allow: %j', async (capabilities, shown, hidden) => {
    mockShopFloorApi({ [SYNC]: { body: shopSync({ capabilities: { ...capabilities }, presence: [visitor], conversations: [shopConversation()] }) } });
    renderConsole();
    await screen.findByTestId('sfc-interim');
    for (const id of shown) expect(screen.getByTestId(id)).toBeInTheDocument();
    for (const id of hidden) expect(screen.queryByTestId(id)).toBeNull();
    expect(screen.getByTestId('sfc-title')).toHaveTextContent('Shop floor — Mama Mboga');
    expect(screen.getByTestId('sf-dev-badge')).toHaveTextContent('Development data');
    expect(screen.getByTestId('sfc-interim')).toHaveTextContent('staff initiated calls: gated (OD-37 open)');
    expect(screen.getByTestId('sfc-interim')).toHaveTextContent('offline prompts: not queued (OD-35 open)');
  });

  it('a member has no way to start a call — only the note that the customer does', async () => {
    mockShopFloorApi({ [SYNC]: { body: shopSync({ presence: [visitor], conversations: [shopConversation()] }) }, ...threadRoutes() });
    renderConsole();
    fireEvent.click(await screen.findByTestId('sfc-conversation'));
    await screen.findByTestId('sf-message');
    expect(screen.queryByTestId('sf-call-start')).toBeNull();
    expect(screen.queryByRole('button', { name: /call/i })).toBeNull();
    expect(screen.getByTestId('sfc-call-note')).toHaveTextContent('Calls are started by the customer (staff-initiated calls are not enabled)');
  });

  describe('prompts', () => {
    it('sends a prompt to someone on the floor, clears the text, and shows what became of it', async () => {
      let prompts: SfPrompt[] = [];
      const api = mockShopFloorApi({
        [SYNC]: () => ({ body: shopSync({ presence: [visitor], prompts }) }),
        'POST /shops/shop-1/prompts': () => { prompts = [memberPrompt()]; return { status: 201, body: memberPrompt() }; },
      });
      renderConsole();
      const entry = await screen.findByTestId('sfc-presence-entry');
      expect(entry).toHaveAttribute('data-ref', 'ref-aaaaaaaa');
      expect(entry).toHaveTextContent('Visitor 4F2A');
      const input = screen.getByTestId('sfc-prompt-input');
      expect(input).toHaveAttribute('maxlength', '280');
      expect(input).toHaveAccessibleName('Quick prompt to Visitor 4F2A');
      expect(screen.getByTestId('sfc-prompt-note')).toHaveTextContent('Shown to the customer for 10 seconds; not kept if unopened');
      expect(screen.getByTestId('sfc-prompt-send')).toBeDisabled();

      fireEvent.change(input, { target: { value: 'Two for one on avocados today' } });
      fireEvent.click(screen.getByTestId('sfc-prompt-send'));
      await waitFor(() => expect(api.of('POST', '/shops/shop-1/prompts')).toHaveLength(1));
      expect(api.of('POST', '/shops/shop-1/prompts')[0].body).toEqual({ presence_ref: 'ref-aaaaaaaa', body: 'Two for one on avocados today' });
      expect(input).toHaveValue('');
      expect(document.body.textContent).not.toContain('avocados');

      const status = await screen.findByTestId('sfc-prompt-status', undefined, { timeout: 3000 });
      expect(status).toHaveAttribute('data-state', 'pending');
      expect(status).toHaveTextContent('7 s left');

      prompts = [memberPrompt({ state: 'expired' })];
      await waitFor(() => expect(screen.getByTestId('sfc-prompt-status')).toHaveAttribute('data-state', 'expired'), { timeout: 3000 });
      expect(screen.getByTestId('sfc-prompt-status')).toHaveTextContent(/expired unopened — it was not kept/);

      prompts = [memberPrompt({ state: 'dismissed' })];
      await waitFor(() => expect(screen.getByTestId('sfc-prompt-status')).toHaveTextContent(/dismissed/), { timeout: 3000 });
    });

    it('an opened prompt links to its conversation', async () => {
      mockShopFloorApi({
        [SYNC]: { body: shopSync({ presence: [{ ...visitor, conversation_id: 'conv-1' }], conversations: [shopConversation()], prompts: [memberPrompt({ state: 'opened', conversation_id: 'conv-1' })] }) },
        ...threadRoutes(),
      });
      renderConsole();
      expect(await screen.findByTestId('sfc-prompt-status')).toHaveAttribute('data-state', 'opened');
      expect(screen.getByTestId('sfc-presence-conversation')).toBeInTheDocument();
      fireEvent.click(screen.getByTestId('sfc-prompt-conversation'));
      expect(await within(screen.getByTestId('sfc-thread')).findByTestId('sf-message')).toHaveTextContent('How can we help?');
    });

    it.each([
      [problem(429, 'rate-limited', { retry_after: 42 }), /Too many prompts\. Try again in 42 s\./],
      [problem(409, 'customer-not-present'), /has left the shop/],
      [problem(403, 'customer-not-accepting-prompts'), /not accepting prompts/],
      [problem(403, 'permission-denied'), /do not have permission/],
    ])('maps a refused prompt to a sentence', async (reply, text) => {
      mockShopFloorApi({ [SYNC]: { body: shopSync({ presence: [visitor] }) }, 'POST /shops/shop-1/prompts': reply });
      renderConsole();
      fireEvent.change(await screen.findByTestId('sfc-prompt-input'), { target: { value: 'hello there' } });
      fireEvent.click(screen.getByTestId('sfc-prompt-send'));
      expect(await screen.findByTestId('sfc-prompt-error')).toHaveTextContent(text);
      expect(screen.getByTestId('sfc-prompt-input')).toHaveValue('');
    });
  });

  describe('conversations', () => {
    it('lists them with label, state and unread; the thread is the shared one on the member prefix, with the customer card', async () => {
      const conv = shopConversation({ unread: 3 });
      const api = mockShopFloorApi({
        [SYNC]: { body: shopSync({ conversations: [conv] }) },
        ...threadRoutes(conv),
        [`GET ${CONV}/customer`]: { body: { presence_ref: 'ref-aaaaaaaa', label: 'Visitor 4F2A', avatar: null, named: false, phone_shared: false, phone: null, note: 'not shared' } },
        [`POST ${CONV}/messages`]: (call) => ({ status: 201, body: shopMessage({ mine: true, status: 'sent', body: call.body.body, client_id: call.body.client_id }) }),
      });
      renderConsole();
      const row = await screen.findByTestId('sfc-conversation');
      expect(row).toHaveTextContent('Visitor 4F2A');
      expect(within(row).getByTestId('sfc-conversation-unread')).toHaveTextContent('3');
      expect(within(row).getByTestId('sfc-conversation-state')).toHaveTextContent('In the shop');
      fireEvent.click(row);

      const thread = screen.getByTestId('sfc-thread');
      expect(await within(thread).findByTestId('sf-message')).toHaveTextContent('How can we help?');
      const card = await screen.findByTestId('sfc-customer-card');
      expect(card).toHaveTextContent('Visitor 4F2A');
      expect(card).toHaveTextContent('Phone not shared');
      // the same composer as the customer's window
      for (const id of ['sf-message-input', 'sf-send', 'sf-emoji-toggle', 'sf-attach-image', 'sf-share-location', 'sf-voice-record', 'sf-menu']) {
        expect(within(thread).getByTestId(id)).toBeInTheDocument();
      }
      fireEvent.change(within(thread).getByTestId('sf-message-input'), { target: { value: 'We open at eight' } });
      fireEvent.click(within(thread).getByTestId('sf-send'));
      await waitFor(() => expect(api.of('POST', `${CONV}/messages`)).toHaveLength(1));
      expect(api.of('POST', `${CONV}/messages`)[0].body).toMatchObject({ kind: 'text', body: 'We open at eight' });
    });

    it('shows the phone number only when the customer shares it, and no card without the profile permission', async () => {
      mockShopFloorApi({
        [SYNC]: { body: shopSync({ conversations: [shopConversation()] }) },
        ...threadRoutes(),
        [`GET ${CONV}/customer`]: { body: { presence_ref: 'r', label: 'Achieng O.', avatar: null, named: true, phone_shared: true, phone: '+254700000001', note: null } },
      });
      const view = renderConsole();
      fireEvent.click(await screen.findByTestId('sfc-conversation'));
      const card = await screen.findByTestId('sfc-customer-card');
      expect(card).toHaveTextContent('Achieng O.');
      expect(card).toHaveTextContent('Phone: +254700000001');
      view.unmount();
      vi.unstubAllGlobals();

      const api = mockShopFloorApi({
        [SYNC]: { body: shopSync({ capabilities: { presence: true, conversations: true, profile: false }, conversations: [shopConversation()] }) },
        ...threadRoutes(),
      });
      renderConsole();
      fireEvent.click(await screen.findByTestId('sfc-conversation'));
      await screen.findByTestId('sf-message');
      expect(screen.queryByTestId('sfc-customer-card')).toBeNull();
      expect(api.of('GET', `${CONV}/customer`)).toHaveLength(0);
    });

    it('member controls: end, block (confirmed) and report go to the member prefix', async () => {
      const api = mockShopFloorApi({
        [SYNC]: { body: shopSync({ capabilities: { presence: true, conversations: true, profile: false }, conversations: [shopConversation()] }) },
        ...threadRoutes(),
        [`POST ${CONV}/end`]: { body: shopConversation({ state: 'ended', ended_by: 'shop' }) },
        [`POST ${CONV}/block`]: { body: shopConversation({ state: 'ended', blocked: true, blocked_by_shop: true }) },
        [`POST ${CONV}/report`]: { status: 201, body: { report_id: 'r', state: 'open', conversation: shopConversation() } },
      });
      renderConsole();
      fireEvent.click(await screen.findByTestId('sfc-conversation'));
      await screen.findByTestId('sf-message');
      fireEvent.click(screen.getByTestId('sf-menu'));
      fireEvent.click(screen.getByTestId('sf-report'));
      fireEvent.click(screen.getByTestId('sf-report-submit'));
      await waitFor(() => expect(api.of('POST', `${CONV}/report`)).toHaveLength(1));
      expect(api.of('POST', `${CONV}/report`)[0].body).toEqual({ reason: 'spam', note: null, also_block: false });
      await screen.findByText(/Your report was sent/);
      fireEvent.click(screen.getByTestId('sf-menu'));
      fireEvent.click(screen.getByTestId('sf-end'));
      await waitFor(() => expect(api.of('POST', `${CONV}/end`)).toHaveLength(1));
      await screen.findByText('Conversation ended.');
      fireEvent.click(screen.getByTestId('sf-menu'));
      fireEvent.click(screen.getByTestId('sf-block'));
      fireEvent.click(screen.getByTestId('sf-block-accept'));
      await waitFor(() => expect(api.of('POST', `${CONV}/block`)).toHaveLength(1));
    });
  });

  describe('calls', () => {
    const ringing = () => callDoc({ customer_label: 'Visitor 4F2A', mine: false });

    it('decline posts /decline and never touches the microphone', async () => {
      const mic = mockMicrophone();
      const api = mockShopFloorApi({
        [SYNC]: { body: shopSync({ conversations: [shopConversation()], calls: [ringing()] }) },
        'POST /shops/shop-1/calls/call-1/decline': { body: callDoc({ state: 'declined' }) },
      });
      renderConsole();
      const banner = await screen.findByTestId('sfc-call-incoming');
      expect(banner).toHaveAccessibleName('Incoming voice call from Visitor 4F2A');
      fireEvent.click(screen.getByTestId('sfc-call-decline'));
      await waitFor(() => expect(api.of('POST', '/shops/shop-1/calls/call-1/decline')).toHaveLength(1));
      expect(api.of('POST', '/shops/shop-1/calls/call-1/accept')).toHaveLength(0);
      expect(mic.getUserMedia).not.toHaveBeenCalled();
    });

    it('accept asks for the microphone first, then posts /accept and shows the call panel; end hangs up', async () => {
      const mic = mockMicrophone();
      mockPeerConnection();
      let live: SfShopSync['calls'] = [ringing()];
      const accepted = callDoc({ state: 'accepted', mine: true, customer_label: 'Visitor 4F2A', answered_by: { name: 'Me', role_title: 'Owner' } });
      const api = mockShopFloorApi({
        [SYNC]: () => ({ body: shopSync({ conversations: [shopConversation()], calls: live }) }),
        ...threadRoutes(),
        'POST /shops/shop-1/calls/call-1/accept': () => { live = [accepted]; return { body: accepted }; },
        'GET /ice-config': { body: { ice_servers: [] } },
        'GET /shops/shop-1/calls/call-1/signal': { body: { call: accepted, signals: [], next: 0 } },
        'POST /shops/shop-1/calls/call-1/end': () => { live = []; return { body: { ...accepted, state: 'ended' } } as SfReply; },
      });
      renderConsole();
      fireEvent.click(await screen.findByTestId('sfc-call-accept'));
      expect(await screen.findByTestId('sf-mic-consent')).toHaveTextContent(/live voice call/);
      expect(mic.getUserMedia).not.toHaveBeenCalled();
      expect(api.of('POST', '/shops/shop-1/calls/call-1/accept')).toHaveLength(0);

      fireEvent.click(screen.getByTestId('sf-mic-consent-accept'));
      const panel = await screen.findByTestId('sf-call-panel');
      expect(mic.getUserMedia).toHaveBeenCalledTimes(1);
      expect(api.of('POST', '/shops/shop-1/calls/call-1/accept')).toHaveLength(1);
      expect(panel).toHaveAttribute('data-state', 'accepted');
      expect(panel).toHaveTextContent('This call is not recorded.');
      expect(screen.getByTestId('sf-mic-indicator')).toBeInTheDocument();
      expect(screen.queryByTestId('sfc-call-incoming')).toBeNull();
      expect(FakePeerConnection.instances).toHaveLength(1);
      expect(FakePeerConnection.instances[0].createOffer).not.toHaveBeenCalled();

      fireEvent.click(screen.getByTestId('sf-call-end'));
      await waitFor(() => expect(api.of('POST', '/shops/shop-1/calls/call-1/end')).toHaveLength(1));
      expect(mic.streams[0].tracks[0].readyState).toBe('ended');
      expect(FakePeerConnection.instances[0].close).toHaveBeenCalled();
      await waitFor(() => expect(screen.queryByTestId('sf-mic-indicator')).toBeNull());
    });
  });

  it('accessibility: named controls, headed sections and a polite live region', async () => {
    mockShopFloorApi({
      [SYNC]: { body: shopSync({ presence: [visitor], conversations: [shopConversation()], calls: [callDoc({ customer_label: 'Visitor 4F2A' })] }) },
      ...threadRoutes(),
    });
    renderConsole();
    fireEvent.click(await screen.findByTestId('sfc-conversation'));
    await screen.findByTestId('sf-message');
    for (const control of [...screen.getAllByRole('button'), ...screen.getAllByRole('textbox'), ...screen.getAllByRole('link')]) {
      expect(control).toHaveAccessibleName();
    }
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Shop floor — Mama Mboga');
    expect(screen.getByRole('region', { name: 'On the floor now' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Conversations' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Calls' })).toBeInTheDocument();
    expect(screen.getByTestId('sfc-live')).toHaveAttribute('aria-live', 'polite');
  });

  it('the page reads the shop id from the route and the session from auth', async () => {
    const api = mockShopFloorApi({ 'GET /shops/shop-9/sync': { body: shopSync() } });
    render(
      <MemoryRouter initialEntries={['/trade/sell/shops/shop-9/floor']}>
        <Routes>
          <Route path="/trade/sell/shops/:shopId/floor" element={<ShopFloorConsolePage />} />
          <Route path="/trade/sell/shops/:shopId/:tab?" element={<p>operations</p>} />
        </Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByTestId('sfc-title')).toBeInTheDocument();
    expect(api.of('GET', '/shops/shop-9/sync')[0].headers.Authorization).toBe('Bearer tok');
    expect(screen.queryByText('operations')).toBeNull();
  });
});
