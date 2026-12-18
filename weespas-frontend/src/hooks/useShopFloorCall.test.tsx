// useShopFloorCall — the WebRTC lifecycle against a fake RTCPeerConnection.
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useShopFloorCall } from './useShopFloorCall';
import { giveMicConsent, resetMicForTests } from '../components/shopfloor/mic';
import {
  callDoc, FakePeerConnection, mockMicrophone, mockPeerConnection, mockShopFloorApi, type SfReply,
} from '../test-utils/shopFloorHarness';

const flush = async (ms = 0) => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
};

describe('useShopFloorCall', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    mockPeerConnection();
    resetMicForTests();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    resetMicForTests();
  });

  it('refuses to touch the microphone without consent', async () => {
    const mic = mockMicrophone();
    const api = mockShopFloorApi({});
    const { result } = renderHook(() => useShopFloorCall({ token: 't', side: 'customer' }));
    await act(async () => { await result.current.start('conv-1'); });
    expect(mic.getUserMedia).not.toHaveBeenCalled();
    expect(api.calls).toHaveLength(0);
    expect(result.current.call).toBeNull();
    expect(result.current.error).toMatch(/microphone/i);
  });

  it('customer: offers only once accepted, reports connected, and end stops the tracks and closes the connection', async () => {
    const mic = mockMicrophone();
    let state: 'ringing' | 'accepted' | 'connected' = 'ringing';
    let signals: SfReply['body'][] = [];
    const answeredBy = { name: 'Wanjiru K.', role_title: 'Shop assistant' };
    const doc = () => callDoc({ state, answered_by: state === 'ringing' ? null : answeredBy });
    const api = mockShopFloorApi({
      'POST /me/conversations/conv-1/calls': () => ({ status: 201, body: callDoc() }),
      'GET /ice-config': { body: { ice_servers: [{ urls: 'stun:stun.example:3478' }], relay_configured: false, recording: false, ring_timeout_s: 30, note: null } },
      'GET /me/calls/call-1/signal': (call) => {
        const after = Number(call.query.get('after'));
        const items = state === 'ringing' ? [] : signals.slice(after);
        return { body: { call: doc(), signals: items, next: after + items.length } };
      },
      'POST /me/calls/call-1/signal': { body: { queued: 1 } },
      'POST /me/calls/call-1/connected': () => { state = 'connected'; return { body: doc() }; },
      'POST /me/calls/call-1/end': { body: callDoc({ state: 'ended', ended_by: 'customer', end_reason: 'hung-up' }) },
    });
    giveMicConsent();
    const { result } = renderHook(() => useShopFloorCall({ token: 't', side: 'customer' }));

    await act(async () => { await result.current.start('conv-1'); });
    expect(mic.getUserMedia).toHaveBeenCalledWith({ audio: true });
    expect(result.current.call?.state).toBe('ringing');

    // ringing: polled, but no peer connection and no offer yet
    await flush(1000);
    await flush(1000);
    expect(api.of('GET', '/me/calls/call-1/signal').length).toBeGreaterThanOrEqual(2);
    expect(FakePeerConnection.instances).toHaveLength(0);
    expect(api.of('POST', '/me/calls/call-1/signal')).toHaveLength(0);

    // a member accepts
    state = 'accepted';
    await flush(1000);
    expect(result.current.call?.state).toBe('accepted');
    expect(result.current.call?.answered_by?.name).toBe('Wanjiru K.');
    expect(FakePeerConnection.instances).toHaveLength(1);
    const pc = FakePeerConnection.instances[0];
    expect(pc.config).toEqual({ iceServers: [{ urls: 'stun:stun.example:3478' }] });
    expect(pc.addTrack).toHaveBeenCalledTimes(1);
    expect(pc.setLocalDescription).toHaveBeenCalledWith({ type: 'offer', sdp: 'offer-sdp' });
    const sent = api.of('POST', '/me/calls/call-1/signal');
    expect(sent).toHaveLength(1);
    expect(sent[0].body).toEqual({ type: 'offer', payload: { type: 'offer', sdp: 'offer-sdp' } });

    // our ICE candidate goes out; the member's answer and candidate come in (300 ms polling, `next` honoured)
    act(() => pc.emitCandidate({ candidate: 'cand-local', sdpMid: '0' }));
    expect(api.of('POST', '/me/calls/call-1/signal')[1].body).toEqual({ type: 'candidate', payload: { candidate: 'cand-local', sdpMid: '0' } });
    signals = [
      { type: 'candidate', payload: { candidate: 'cand-early' } },
      { type: 'answer', payload: { type: 'answer', sdp: 'answer-sdp' } },
      { type: 'candidate', payload: { candidate: 'cand-late' } },
    ];
    await flush(300);
    expect(pc.setRemoteDescription).toHaveBeenCalledWith({ type: 'answer', sdp: 'answer-sdp' });
    // the early candidate waited for the remote description
    expect(pc.addIceCandidate.mock.calls.map((c) => (c as unknown[])[0])).toEqual([{ candidate: 'cand-early' }, { candidate: 'cand-late' }]);
    await flush(300);
    const reads = api.of('GET', '/me/calls/call-1/signal');
    expect(reads[reads.length - 1].query.get('after')).toBe('3');

    // media flows
    await act(async () => { pc.become('connected'); });
    await flush(0);
    expect(api.of('POST', '/me/calls/call-1/connected')).toHaveLength(1);
    expect(result.current.call?.state).toBe('connected');
    expect(result.current.connectedAt).not.toBeNull();

    // mute toggles the local track
    const track = mic.streams[0].tracks[0];
    act(() => result.current.toggleMute());
    expect(track.enabled).toBe(false);
    expect(result.current.muted).toBe(true);
    act(() => result.current.toggleMute());
    expect(track.enabled).toBe(true);

    // end
    await act(async () => { await result.current.end(); });
    expect(api.of('POST', '/me/calls/call-1/end')).toHaveLength(1);
    expect(pc.close).toHaveBeenCalledTimes(1);
    expect(track.stop).toHaveBeenCalled();
    expect(track.readyState).toBe('ended');
    expect(result.current.call?.state).toBe('ended');
    // and nothing polls afterwards
    const before = api.calls.length;
    await flush(2000);
    expect(api.calls.length).toBe(before);
  });

  it('customer: a call the shop declined releases the microphone without a peer connection', async () => {
    const mic = mockMicrophone();
    mockShopFloorApi({
      'POST /me/conversations/conv-1/calls': { status: 201, body: callDoc() },
      'GET /me/calls/call-1/signal': { body: { call: callDoc({ state: 'declined', end_reason: 'declined' }), signals: [], next: 0 } },
    });
    giveMicConsent();
    const { result } = renderHook(() => useShopFloorCall({ token: 't', side: 'customer' }));
    await act(async () => { await result.current.start('conv-1'); });
    await flush(1000);
    expect(result.current.call?.state).toBe('declined');
    expect(mic.streams[0].tracks[0].stop).toHaveBeenCalled();
    expect(FakePeerConnection.instances).toHaveLength(0);
    act(() => result.current.dismiss());
    expect(result.current.call).toBeNull();
  });

  it('customer: a failed connection is reported and cleaned up', async () => {
    const mic = mockMicrophone();
    const api = mockShopFloorApi({
      'POST /me/conversations/conv-1/calls': { status: 201, body: callDoc() },
      'GET /ice-config': { body: { ice_servers: [] } },
      'GET /me/calls/call-1/signal': { body: { call: callDoc({ state: 'accepted' }), signals: [], next: 0 } },
      'POST /me/calls/call-1/signal': { body: { queued: 1 } },
      'POST /me/calls/call-1/failed': { body: callDoc({ state: 'failed' }) },
    });
    giveMicConsent();
    const { result } = renderHook(() => useShopFloorCall({ token: 't', side: 'customer' }));
    await act(async () => { await result.current.start('conv-1'); });
    await flush(1000);
    const pc = FakePeerConnection.instances[0];
    await act(async () => { pc.become('failed'); });
    expect(api.of('POST', '/me/calls/call-1/failed')).toHaveLength(1);
    expect(result.current.call?.state).toBe('failed');
    expect(pc.close).toHaveBeenCalled();
    expect(mic.streams[0].tracks[0].readyState).toBe('ended');
  });

  it('member: accepts, answers the customer\'s offer, and cannot start a call', async () => {
    const mic = mockMicrophone();
    let signals: unknown[] = [];
    const accepted = callDoc({ state: 'accepted', mine: true, customer_label: 'Visitor 4F2A', answered_by: { name: 'Me', role_title: 'Owner' } });
    const api = mockShopFloorApi({
      'POST /shops/shop-1/calls/call-1/accept': { body: accepted },
      'GET /ice-config': { body: { ice_servers: [] } },
      'GET /shops/shop-1/calls/call-1/signal': (call) => {
        const after = Number(call.query.get('after'));
        const items = signals.slice(after);
        return { body: { call: accepted, signals: items, next: after + items.length } };
      },
      'POST /shops/shop-1/calls/call-1/signal': { body: { queued: 1 } },
      'POST /shops/shop-1/calls/call-1/end': { body: { ...accepted, state: 'ended' } },
    });
    giveMicConsent();
    const { result, unmount } = renderHook(() => useShopFloorCall({ token: 't', side: 'shop', shopId: 'shop-1' }));

    // a member has no way to start one
    await act(async () => { await result.current.start('conv-1'); });
    expect(api.calls).toHaveLength(0);
    expect(mic.getUserMedia).not.toHaveBeenCalled();

    await act(async () => { await result.current.accept(callDoc()); });
    expect(api.of('POST', '/shops/shop-1/calls/call-1/accept')).toHaveLength(1);
    const pc = FakePeerConnection.instances[0];
    expect(pc.createOffer).not.toHaveBeenCalled();           // the customer is the offerer

    signals = [{ type: 'offer', payload: { type: 'offer', sdp: 'offer-sdp' } }];
    await flush(300);
    expect(pc.setRemoteDescription).toHaveBeenCalledWith({ type: 'offer', sdp: 'offer-sdp' });
    expect(pc.setLocalDescription).toHaveBeenCalledWith({ type: 'answer', sdp: 'answer-sdp' });
    expect(api.of('POST', '/shops/shop-1/calls/call-1/signal')[0].body).toEqual({ type: 'answer', payload: { type: 'answer', sdp: 'answer-sdp' } });

    // leaving the page ends the call and releases the microphone
    unmount();
    expect(api.of('POST', '/shops/shop-1/calls/call-1/end')).toHaveLength(1);
    expect(pc.close).toHaveBeenCalled();
    expect(mic.streams[0].tracks[0].readyState).toBe('ended');
  });
});
