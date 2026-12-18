// ShopFloorThread — messages, composer, and the consent rules for location and the microphone.
import React, { useState } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ShopFloorThread } from './ShopFloorThread';
import { MicIndicator } from './ui';
import { resetMicForTests } from './mic';
import type { SfConversation, SfMessage } from '../../api/shopfloor';
import {
  conversation, FakeMediaRecorder, message, mockGeolocation, mockMediaRecorder, mockMicrophone, mockShopFloorApi, problem,
  shopConversation, shopMessage, type SfReply,
} from '../../test-utils/shopFloorHarness';

const BASE = '/me/conversations/conv-1';

const Harness: React.FC<{ initial?: SfConversation; side?: 'customer' | 'shop'; base?: string }> = ({
  initial = conversation(), side = 'customer', base = BASE,
}) => {
  const [conv, setConv] = useState(initial);
  return (
    <>
      <MicIndicator />
      <ShopFloorThread token="tok" side={side} base={base} conversation={conv} onConversation={setConv} />
    </>
  );
};

function threadApi(messages: SfMessage[], extra: Record<string, SfReply | ((c: any) => SfReply)> = {}, conv = conversation()) {
  return mockShopFloorApi({
    [`GET ${BASE}/messages`]: (call) => {
      const after = Number(call.query.get('after_seq') ?? 0);
      return { body: { conversation: conv, messages: messages.filter((m) => m.seq > after) } };
    },
    [`POST ${BASE}/read`]: { body: conv },
    ...extra,
  });
}

describe('ShopFloorThread', () => {
  beforeEach(() => {
    resetMicForTests();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    resetMicForTests();
  });

  it('renders each message with who sent it, its kind and its delivery status in words', async () => {
    const list = [
      message({ body: 'Do you have sukuma?', status: 'read' }),
      shopMessage({ body: 'Yes, fresh today' }),
      message({ body: 'Great', status: 'delivered' }),
      message({ body: 'On my way', status: 'sent' }),
      message({ from: 'system', mine: false, kind: 'call', body: 'Voice call · 1 min 05 s', status: null }),
    ];
    const api = threadApi(list);
    render(<Harness />);
    const rows = await screen.findAllByTestId('sf-message');
    expect(rows.map((r) => [r.dataset.from, r.dataset.kind, r.dataset.status])).toEqual([
      ['customer', 'text', 'read'],
      ['shop', 'text', 'received'],
      ['customer', 'text', 'delivered'],
      ['customer', 'text', 'sent'],
      ['system', 'call', 'received'],
    ]);
    // status is said in words, not only colour
    expect(within(rows[0]).getByTestId('sf-message-status')).toHaveTextContent('Read');
    expect(within(rows[2]).getByTestId('sf-message-status')).toHaveTextContent('Delivered');
    expect(within(rows[3]).getByTestId('sf-message-status')).toHaveTextContent('Sent');
    // a shop-originated message: sender name, role title and shop name
    const sender = within(rows[1]).getByTestId('sf-message-sender');
    expect(sender).toHaveTextContent('Wanjiru K.');
    expect(sender).toHaveTextContent('Shop assistant');
    expect(sender).toHaveTextContent('Mama Mboga');
    expect(within(rows[0]).queryByTestId('sf-message-sender')).toBeNull();
    // the incoming message is marked read
    await waitFor(() => expect(api.of('POST', `${BASE}/read`)).toHaveLength(1));
    expect(api.of('POST', `${BASE}/read`)[0].body).toEqual({ seq: list[4].seq });
  });

  it('tells the SENDER why an attachment was not delivered', async () => {
    const att = { id: 'a1', kind: 'image' as const, content_type: 'image/png', size_bytes: 10, duration_ms: null };
    threadApi([
      message({ kind: 'image', body: null, status: 'failed', failure: 'attachment-unsafe', attachment: { ...att, available: false, scan: 'infected' } }),
      message({ kind: 'voice_note', body: null, status: 'failed', failure: 'attachment-not-scanned', attachment: { ...att, id: 'a2', kind: 'audio', available: false, scan: 'scan_failed' } }),
    ]);
    render(<Harness />);
    const rows = await screen.findAllByTestId('sf-message');
    expect(rows[0]).toHaveAttribute('data-status', 'failed');
    expect(rows[0]).toHaveTextContent('Not delivered — failed the safety scan');
    expect(rows[1]).toHaveAttribute('data-status', 'failed');
    expect(rows[1]).toHaveTextContent('Not delivered — could not be scanned');
    expect(screen.queryByTestId('sf-image')).toBeNull();
    expect(screen.queryByTestId('sf-voice-play')).toBeNull();
  });

  it('shows a clean image from a Blob fetched with the bearer, and a voice note with its duration', async () => {
    const revoke = vi.spyOn(URL, 'revokeObjectURL');
    const api = threadApi([
      shopMessage({ kind: 'image', body: null, attachment: { id: 'a1', kind: 'image', content_type: 'image/png', size_bytes: 9, duration_ms: null, available: true, scan: 'clean' } }),
      shopMessage({ kind: 'voice_note', body: null, attachment: { id: 'a2', kind: 'audio', content_type: 'audio/webm', size_bytes: 9, duration_ms: 65000, available: true, scan: 'clean' } }),
    ], { [`GET ${BASE}/attachments/a1`]: { blob: new Blob(['png']) }, [`GET ${BASE}/attachments/a2`]: { blob: new Blob(['webm']) } });
    const view = render(<Harness />);
    const img = await screen.findByTestId('sf-image');
    expect(img.getAttribute('src')).toMatch(/^blob:/);
    expect(api.of('GET', `${BASE}/attachments/a1`)[0].headers.Authorization).toBe('Bearer tok');
    const play = screen.getByTestId('sf-voice-play');
    expect(play).toHaveAccessibleName('Play voice note, 1:05');
    // the audio bytes are fetched only when asked for
    expect(api.of('GET', `${BASE}/attachments/a2`)).toHaveLength(0);
    HTMLMediaElement.prototype.play = vi.fn(async () => undefined);
    fireEvent.click(play);
    await waitFor(() => expect(screen.getByTestId('sf-voice-audio').getAttribute('src')).toMatch(/^blob:/));
    view.unmount();
    expect(revoke).toHaveBeenCalled();
    revoke.mockRestore();
  });

  it('sends text with Enter (Shift+Enter is a newline), shows it as sending, then as sent', async () => {
    let release: (r: SfReply) => void = () => undefined;
    const api = threadApi([], {
      [`POST ${BASE}/messages`]: () => new Promise<SfReply>((resolve) => { release = resolve; }) as unknown as SfReply,
    });
    render(<Harness />);
    const input = await screen.findByTestId('sf-message-input');
    fireEvent.change(input, { target: { value: 'line one' } });
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true });
    expect(api.of('POST', `${BASE}/messages`)).toHaveLength(0);
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(api.of('POST', `${BASE}/messages`)).toHaveLength(1));
    const sent = api.of('POST', `${BASE}/messages`)[0].body;
    expect(sent.kind).toBe('text');
    expect(sent.body).toBe('line one');
    expect(sent.client_id).toMatch(/^[A-Za-z0-9_-]+$/);
    expect(input).toHaveValue('');
    const bubble = screen.getByTestId('sf-message');
    expect(bubble).toHaveAttribute('data-status', 'sending');
    expect(bubble).toHaveTextContent('Sending…');
    await act(async () => {
      release({ status: 201, body: message({ body: 'line one', client_id: sent.client_id, status: 'sent' }) });
    });
    await waitFor(() => expect(screen.getByTestId('sf-message')).toHaveAttribute('data-status', 'sent'));
    expect(screen.getAllByTestId('sf-message')).toHaveLength(1);
  });

  it('a failed send stays on its bubble with the reason and a retry', async () => {
    let fail = true;
    const api = threadApi([], {
      [`POST ${BASE}/messages`]: (call) => (fail
        ? problem(429, 'rate-limited', { retry_after: 12 })
        : { status: 201, body: message({ body: call.body.body, client_id: call.body.client_id }) }),
    });
    render(<Harness />);
    fireEvent.change(await screen.findByTestId('sf-message-input'), { target: { value: 'hello' } });
    fireEvent.click(screen.getByTestId('sf-send'));
    await waitFor(() => expect(screen.getByTestId('sf-message')).toHaveAttribute('data-status', 'failed'));
    expect(screen.getByTestId('sf-message-error')).toHaveTextContent(/Try again in 12 s/);
    expect(screen.getByTestId('sf-message-status')).toHaveTextContent('Not delivered');
    fail = false;
    fireEvent.click(screen.getByTestId('sf-retry'));
    await waitFor(() => expect(screen.getByTestId('sf-message')).toHaveAttribute('data-status', 'sent'));
    const posts = api.of('POST', `${BASE}/messages`);
    expect(posts).toHaveLength(2);
    expect(posts[1].body.client_id).toBe(posts[0].body.client_id);   // idempotent retry
  });

  it('inserts an emoji from the built-in grid and uploads a picked image as multipart', async () => {
    const api = threadApi([], {
      [`POST ${BASE}/attachments`]: (call) => ({
        status: 201,
        body: message({ kind: 'image', body: null, client_id: String(call.body.get('client_id')), attachment: { id: 'a9', kind: 'image', content_type: 'image/png', size_bytes: 3, duration_ms: null, available: true, scan: 'clean' } }),
      }),
      [`GET ${BASE}/attachments/a9`]: { blob: new Blob(['png']) },
    });
    render(<Harness />);
    const input = await screen.findByTestId('sf-message-input');
    fireEvent.click(screen.getByTestId('sf-emoji-toggle'));
    const options = screen.getAllByTestId('sf-emoji-option');
    expect(options).toHaveLength(24);
    fireEvent.click(options[0]);
    expect((input as HTMLTextAreaElement).value).toBe(options[0].textContent);

    const picker = screen.getByTestId('sf-image-input');
    expect(picker).toHaveAttribute('accept', 'image/jpeg,image/png,image/webp');
    const file = new File(['png'], 'photo.png', { type: 'image/png' });
    fireEvent.change(picker, { target: { files: [file] } });
    await waitFor(() => expect(api.of('POST', `${BASE}/attachments`)).toHaveLength(1));
    const form = api.of('POST', `${BASE}/attachments`)[0].body as FormData;
    expect(form.get('kind')).toBe('image');
    expect((form.get('file') as File).name).toBe('photo.png');
    expect(form.get('mic_consent')).toBeNull();
    await screen.findByTestId('sf-image');
  });

  describe('location', () => {
    it('asks every time, touches geolocation only after consent, shows the indicator, and sends consent:true', async () => {
      const geo = mockGeolocation();
      const api = threadApi([], {
        [`POST ${BASE}/messages`]: (call) => ({
          status: 201,
          body: message({ kind: 'location', body: null, client_id: call.body.client_id, location: { lat: call.body.lat, lng: call.body.lng, accuracy_m: call.body.accuracy_m } }),
        }),
      });
      render(<Harness />);
      fireEvent.click(await screen.findByTestId('sf-share-location'));
      const dialog = screen.getByTestId('sf-location-consent');
      expect(dialog).toHaveAttribute('role', 'dialog');
      expect(dialog).toHaveAttribute('aria-modal', 'true');
      expect(dialog).toHaveAccessibleName('Share your location?');
      expect(dialog).toHaveTextContent('your current location, once, to Mama Mboga');
      expect(dialog.contains(document.activeElement)).toBe(true);
      expect(geo.getCurrentPosition).not.toHaveBeenCalled();
      expect(screen.queryByTestId('sf-location-indicator')).toBeNull();

      // cancel: nothing is read, nothing is sent
      fireEvent.click(screen.getByTestId('sf-location-consent-cancel'));
      expect(screen.queryByTestId('sf-location-consent')).toBeNull();
      expect(geo.getCurrentPosition).not.toHaveBeenCalled();
      expect(api.of('POST', `${BASE}/messages`)).toHaveLength(0);

      // Escape cancels too
      fireEvent.click(screen.getByTestId('sf-share-location'));
      fireEvent.keyDown(screen.getByTestId('sf-location-consent'), { key: 'Escape' });
      expect(screen.queryByTestId('sf-location-consent')).toBeNull();
      expect(geo.getCurrentPosition).not.toHaveBeenCalled();

      // accept: only now is the position asked for, with the indicator on
      fireEvent.click(screen.getByTestId('sf-share-location'));
      fireEvent.click(screen.getByTestId('sf-location-consent-accept'));
      expect(geo.getCurrentPosition).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('sf-location-indicator')).toHaveTextContent('Sharing your location…');
      expect(api.of('POST', `${BASE}/messages`)).toHaveLength(0);
      act(() => geo.resolve(-1.2921, 36.8219, 12));
      await waitFor(() => expect(api.of('POST', `${BASE}/messages`)).toHaveLength(1));
      expect(api.of('POST', `${BASE}/messages`)[0].body).toMatchObject({ kind: 'location', lat: -1.2921, lng: 36.8219, accuracy_m: 12, consent: true });
      await waitFor(() => expect(screen.queryByTestId('sf-location-indicator')).toBeNull());

      // rendered as a card with coordinates and an OpenStreetMap link — no embedded map
      const card = await screen.findByTestId('sf-location-card');
      expect(card).toHaveTextContent('-1.29210, 36.82190');
      expect(screen.getByTestId('sf-location-link').getAttribute('href')).toContain('https://www.openstreetmap.org/');
      expect(document.querySelector('iframe')).toBeNull();

      // the second time: consent is asked again
      fireEvent.click(screen.getByTestId('sf-share-location'));
      expect(screen.getByTestId('sf-location-consent')).toBeInTheDocument();
      expect(geo.getCurrentPosition).toHaveBeenCalledTimes(1);
    });

    it('a refused position shares nothing', async () => {
      const geo = mockGeolocation();
      const api = threadApi([]);
      render(<Harness />);
      fireEvent.click(await screen.findByTestId('sf-share-location'));
      fireEvent.click(screen.getByTestId('sf-location-consent-accept'));
      act(() => geo.reject());
      expect(screen.queryByTestId('sf-location-indicator')).toBeNull();
      expect(screen.getByTestId('sf-notice')).toHaveTextContent(/nothing was shared/);
      expect(api.of('POST', `${BASE}/messages`)).toHaveLength(0);
    });
  });

  describe('voice notes', () => {
    it('asks for the microphone first; the indicator is on while recording and gone once the tracks stop; the upload states consent', async () => {
      const mic = mockMicrophone();
      mockMediaRecorder();
      const api = threadApi([], {
        [`POST ${BASE}/attachments`]: (call) => ({
          status: 201,
          body: message({ kind: 'voice_note', body: null, client_id: String(call.body.get('client_id')), attachment: { id: 'v1', kind: 'audio', content_type: 'audio/webm', size_bytes: 5, duration_ms: 1000, available: true, scan: 'clean' } }),
        }),
      });
      render(<Harness />);
      fireEvent.click(await screen.findByTestId('sf-voice-record'));
      const dialog = await screen.findByTestId('sf-mic-consent');
      expect(dialog).toHaveAttribute('role', 'dialog');
      expect(dialog).toHaveAttribute('aria-modal', 'true');
      expect(dialog).toHaveTextContent(/record a voice note/);
      expect(mic.getUserMedia).not.toHaveBeenCalled();
      expect(screen.queryByTestId('sf-mic-indicator')).toBeNull();

      // cancel: the microphone is never asked for
      fireEvent.click(screen.getByTestId('sf-mic-consent-cancel'));
      await waitFor(() => expect(screen.queryByTestId('sf-mic-consent')).toBeNull());
      expect(mic.getUserMedia).not.toHaveBeenCalled();

      fireEvent.click(screen.getByTestId('sf-voice-record'));
      fireEvent.click(await screen.findByTestId('sf-mic-consent-accept'));
      const indicator = await screen.findByTestId('sf-mic-indicator');
      expect(mic.getUserMedia).toHaveBeenCalledWith({ audio: true });
      expect(indicator).toHaveTextContent(/Microphone on/);
      expect(indicator.parentElement).toHaveAttribute('aria-live', 'polite');
      expect(FakeMediaRecorder.instances[0].mimeType).toBe('audio/webm;codecs=opus');
      const track = mic.streams[0].tracks[0];
      expect(track.readyState).toBe('live');

      fireEvent.click(screen.getByTestId('sf-voice-stop'));
      await waitFor(() => expect(screen.queryByTestId('sf-mic-indicator')).toBeNull());
      expect(track.stop).toHaveBeenCalled();
      expect(track.readyState).toBe('ended');
      expect(api.of('POST', `${BASE}/attachments`)).toHaveLength(0);       // nothing sent until the user says so

      fireEvent.click(screen.getByTestId('sf-voice-send'));
      await waitFor(() => expect(api.of('POST', `${BASE}/attachments`)).toHaveLength(1));
      const form = api.of('POST', `${BASE}/attachments`)[0].body as FormData;
      expect(form.get('kind')).toBe('audio');
      expect(form.get('mic_consent')).toBe('true');
      expect(form.get('duration_ms')).toMatch(/^\d+$/);
      expect((form.get('file') as File).type).toBe('audio/webm');
      await screen.findByTestId('sf-voice-play');

      // within the same window session the dialog is not repeated, and a cancelled note is not sent
      fireEvent.click(screen.getByTestId('sf-voice-record'));
      await screen.findByTestId('sf-mic-indicator');
      expect(screen.queryByTestId('sf-mic-consent')).toBeNull();
      fireEvent.click(screen.getByTestId('sf-voice-stop'));
      fireEvent.click(await screen.findByTestId('sf-voice-cancel'));
      expect(screen.queryByTestId('sf-voice-review')).toBeNull();
      expect(api.of('POST', `${BASE}/attachments`)).toHaveLength(1);
      expect(mic.streams[1].tracks[0].readyState).toBe('ended');
    });

    it('leaving the thread while recording stops the microphone', async () => {
      const mic = mockMicrophone();
      mockMediaRecorder();
      threadApi([]);
      const view = render(<Harness />);
      fireEvent.click(await screen.findByTestId('sf-voice-record'));
      fireEvent.click(await screen.findByTestId('sf-mic-consent-accept'));
      await screen.findByTestId('sf-mic-indicator');
      view.unmount();
      expect(mic.streams[0].tracks[0].readyState).toBe('ended');
    });
  });

  describe('customer controls', () => {
    it('mute, report (reason, note, also block) and end call the right endpoints and reflect at once', async () => {
      const api = threadApi([], {
        [`POST ${BASE}/mute`]: { body: conversation({ muted: true }) },
        [`POST ${BASE}/unmute`]: { body: conversation({ muted: false }) },
        [`POST ${BASE}/end`]: { body: conversation({ state: 'ended', ended_by: 'customer' }) },
        [`POST ${BASE}/report`]: { status: 201, body: { report_id: 'r1', state: 'open', conversation: conversation({ blocked: true, blocked_by_me: true, state: 'ended' }) } },
      });
      render(<Harness />);
      const menu = await screen.findByTestId('sf-menu');
      expect(menu).toHaveAttribute('aria-expanded', 'false');
      fireEvent.click(menu);
      fireEvent.click(screen.getByTestId('sf-mute'));
      expect(await screen.findByTestId('sf-muted-note')).toBeInTheDocument();
      fireEvent.click(menu);
      fireEvent.click(screen.getByTestId('sf-unmute'));
      await waitFor(() => expect(screen.queryByTestId('sf-muted-note')).toBeNull());

      fireEvent.click(menu);
      fireEvent.click(screen.getByTestId('sf-end'));
      expect(await screen.findByTestId('sf-ended-note')).toHaveTextContent(/reopens it/);

      fireEvent.click(menu);
      fireEvent.click(screen.getByTestId('sf-report'));
      const dialog = screen.getByTestId('sf-report-dialog');
      expect(dialog).toHaveAttribute('aria-modal', 'true');
      expect(within(dialog).getAllByRole('option').map((o) => (o as HTMLOptionElement).value)).toEqual(['spam', 'harassment', 'scam', 'inappropriate', 'other']);
      fireEvent.change(screen.getByTestId('sf-report-reason'), { target: { value: 'scam' } });
      fireEvent.change(screen.getByTestId('sf-report-note'), { target: { value: ' asked for my PIN ' } });
      fireEvent.click(screen.getByTestId('sf-report-also-block'));
      fireEvent.click(screen.getByTestId('sf-report-submit'));
      await waitFor(() => expect(api.of('POST', `${BASE}/report`)).toHaveLength(1));
      expect(api.of('POST', `${BASE}/report`)[0].body).toEqual({ reason: 'scam', note: 'asked for my PIN', also_block: true });
      // blocked: the composer is replaced by the explanation and Unblock
      expect(await screen.findByTestId('sf-blocked-note')).toHaveTextContent(/You blocked Mama Mboga/);
      expect(screen.queryByTestId('sf-message-input')).toBeNull();
      expect(screen.getByTestId('sf-unblock')).toBeInTheDocument();
    });

    it('block asks for confirmation; unblock restores the composer', async () => {
      const api = threadApi([], {
        [`POST ${BASE}/block`]: { body: conversation({ blocked: true, blocked_by_me: true, state: 'ended' }) },
        [`POST ${BASE}/unblock`]: { body: conversation({ blocked: false, blocked_by_me: false, state: 'ended' }) },
      });
      render(<Harness />);
      fireEvent.click(await screen.findByTestId('sf-menu'));
      fireEvent.click(screen.getByTestId('sf-block'));
      expect(api.of('POST', `${BASE}/block`)).toHaveLength(0);
      fireEvent.click(screen.getByTestId('sf-block-cancel'));
      expect(api.of('POST', `${BASE}/block`)).toHaveLength(0);
      fireEvent.click(screen.getByTestId('sf-menu'));
      fireEvent.click(screen.getByTestId('sf-block'));
      expect(screen.getByTestId('sf-block-confirm')).toHaveAttribute('role', 'dialog');
      fireEvent.click(screen.getByTestId('sf-block-accept'));
      expect(await screen.findByTestId('sf-composer-disabled')).toBeInTheDocument();
      fireEvent.click(screen.getByTestId('sf-unblock'));
      expect(await screen.findByTestId('sf-message-input')).toBeInTheDocument();
    });

    it('a conversation blocked by the other side explains itself and offers no unblock', async () => {
      threadApi([], {}, conversation({ blocked: true, blocked_by_me: false }));
      render(<Harness initial={conversation({ blocked: true, blocked_by_me: false })} />);
      expect(await screen.findByTestId('sf-blocked-note')).toHaveTextContent(/blocked/i);
      expect(screen.queryByTestId('sf-unblock')).toBeNull();
    });
  });

  it('member side: uses the shop prefix, has no mute, and cannot write into an ended conversation', async () => {
    const base = '/shops/shop-1/conversations/conv-1';
    const conv = shopConversation({ state: 'ended', ended_by: 'customer' });
    const api = mockShopFloorApi({ [`GET ${base}/messages`]: { body: { conversation: conv, messages: [message({ mine: false, status: null, body: 'hi' })] } }, [`POST ${base}/read`]: { body: conv } });
    render(<Harness initial={conv} side="shop" base={base} />);
    await screen.findByTestId('sf-message');
    expect(api.of('GET', `${base}/messages`).length).toBeGreaterThan(0);
    expect(screen.getByTestId('sf-blocked-note')).toHaveTextContent(/Only the customer can reopen it/);
    expect(screen.queryByTestId('sf-message-input')).toBeNull();
    fireEvent.click(screen.getByTestId('sf-menu'));
    expect(screen.queryByTestId('sf-mute')).toBeNull();
    expect(screen.getByTestId('sf-block')).toHaveTextContent('Block this customer');
  });

  it('accessibility: every control has an accessible name; Escape closes the menu and the emoji grid', async () => {
    threadApi([shopMessage({ body: 'hello' })]);
    render(<Harness />);
    await screen.findByTestId('sf-message');
    fireEvent.click(screen.getByTestId('sf-menu'));
    fireEvent.click(screen.getByTestId('sf-emoji-toggle'));
    for (const control of [...screen.getAllByRole('button'), ...screen.getAllByRole('menuitem'), ...screen.getAllByRole('textbox')]) {
      expect(control).toHaveAccessibleName();
    }
    expect(screen.getByTestId('sf-image-input')).toHaveAccessibleName('Choose an image to send');
    expect(screen.getByTestId('sf-message-input')).toHaveAccessibleName('Message to Mama Mboga');
    expect(screen.getByRole('menu')).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(screen.getByTestId('sf-menu')).toHaveFocus();
    fireEvent.keyDown(screen.getAllByTestId('sf-emoji-option')[0], { key: 'Escape' });
    expect(screen.queryByTestId('sf-emoji-option')).toBeNull();
  });

  it('the consent dialog traps focus and returns it to the button that opened it', async () => {
    mockGeolocation();
    threadApi([]);
    render(<Harness />);
    const opener = await screen.findByTestId('sf-share-location');
    opener.focus();
    fireEvent.click(opener);
    const cancel = screen.getByTestId('sf-location-consent-cancel');
    const accept = screen.getByTestId('sf-location-consent-accept');
    expect(cancel).toHaveFocus();
    accept.focus();
    fireEvent.keyDown(accept, { key: 'Tab' });
    expect(cancel).toHaveFocus();
    fireEvent.keyDown(cancel, { key: 'Tab', shiftKey: true });
    expect(accept).toHaveFocus();
    fireEvent.click(cancel);
    expect(opener).toHaveFocus();
  });
});
