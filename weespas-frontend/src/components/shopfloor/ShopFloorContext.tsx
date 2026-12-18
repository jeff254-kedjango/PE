// ShopFloorProvider — the customer's side of the digital shop floor (WP-C12), app-wide.
//
// It owns: the polling of GET /shopfloor/me/sync, the floating chat window's state (kept in
// sessionStorage so it survives route changes and reloads), the quick prompts on screen, the
// customer's privacy settings, and the customer's call.
//
// POLLING. Signed in and the tab visible: every 1 s while a shop page is open, the chat window is
// expanded or a call is live; otherwise every 15 s (unread badges). Signed out or hidden: never.
//
// PROMPTS. A prompt's 10 seconds are counted by the SERVER; each sync says how many ms are left.
// On first receipt a local timer is set for exactly that long (measured from when the request was
// SENT, so a slow response can only shorten it) and the card is removed then — without waiting
// for a poll. It is also removed as soon as a sync no longer lists it. The body lives in ONE
// place (the `prompts` state + its mirror ref) and is dropped with the card: sync documents are
// never stored whole, never cached, never logged.
import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { useAuth } from '../../context/AuthContext';
import {
  dismissPrompt, fetchCustomerSync, openPrompt, reportPrompt, sfMessageOf, startConversation, updateSettings,
  ShopFloorError, SF_LIVE_CALL_STATES,
  type SfCall, type SfConversation, type SfReportReason, type SfSender, type SfSettings, type SfShop,
} from '../../api/shopfloor';
import { useShopFloorCall, type ShopFloorCall } from '../../hooks/useShopFloorCall';
import { resetMicConsent } from './mic';

export const FAST_POLL_MS = 1000;
export const SLOW_POLL_MS = 15000;
const STORAGE_KEY = 'weespas.shopfloor.window';

export type SfWindowState = 'closed' | 'expanded' | 'minimised';

/** A prompt on screen. `hideAt` is on the performance.now() clock. */
export interface SfPromptCard {
  id: string;
  shop: SfShop | null;
  sender: SfSender | null;
  body: string;
  hideAt: number;
}

export interface ShopFloorValue {
  token: string | null;
  conversations: SfConversation[];
  calls: SfCall[];
  settings: SfSettings | null;
  prompts: SfPromptCard[];
  promptNotice: string | null;
  windowState: SfWindowState;
  activeConversationId: string | null;
  unreadTotal: number;
  /** Text for the polite live region (never a message or prompt body). */
  liveText: string;
  call: ShopFloorCall;
  registerShopPage: () => () => void;
  /** Open (or reopen) the chat with a shop the customer is in, and show it. Throws ShopFloorError. */
  startChatWithShop: (shopId: string, launcher?: HTMLElement | null) => Promise<void>;
  openConversation: (conversationId: string) => void;
  showList: () => void;
  expand: () => void;
  minimise: () => void;
  close: () => void;
  /** A conversation document returned by an action: reflected at once. */
  patchConversation: (conversation: SfConversation) => void;
  saveSettings: (patch: Partial<Pick<SfSettings, 'presence_visibility' | 'share_phone_with_shops'>>) => Promise<void>;
  openPromptCard: (id: string) => Promise<void>;
  dismissPromptCard: (id: string) => void;
  reportPromptCard: (id: string, reason: SfReportReason) => Promise<void>;
  clearPromptNotice: () => void;
  announce: (text: string) => void;
}

const ShopFloorContext = createContext<ShopFloorValue | null>(null);

/** The shop floor, or null where the provider is not mounted (isolated component tests). */
export function useShopFloorOptional(): ShopFloorValue | null {
  return useContext(ShopFloorContext);
}

export function useShopFloor(): ShopFloorValue {
  const value = useContext(ShopFloorContext);
  if (!value) throw new Error('useShopFloor must be used inside <ShopFloorProvider>');
  return value;
}

function readStored(): { state: SfWindowState; cid: string | null } {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      const state = parsed?.state;
      if (state === 'expanded' || state === 'minimised' || state === 'closed') {
        return { state, cid: typeof parsed.cid === 'string' ? parsed.cid : null };
      }
    }
  } catch {
    /* storage unavailable or malformed */
  }
  return { state: 'closed', cid: null };
}

const now = () => (typeof performance !== 'undefined' ? performance.now() : Date.now());

export const ShopFloorProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { token } = useAuth();
  const stored = useMemo(readStored, []);
  const [windowState, setWindowState] = useState<SfWindowState>(stored.state);
  const [activeConversationId, setActiveConversationId] = useState<string | null>(stored.cid);
  const [conversations, setConversations] = useState<SfConversation[]>([]);
  const [calls, setCalls] = useState<SfCall[]>([]);
  const [settings, setSettings] = useState<SfSettings | null>(null);
  const [prompts, setPromptsState] = useState<SfPromptCard[]>([]);
  const [promptNotice, setPromptNotice] = useState<string | null>(null);
  const [liveText, setLiveText] = useState('');
  const [shopPages, setShopPages] = useState(0);
  const [visible, setVisible] = useState(() => typeof document === 'undefined' || document.visibilityState !== 'hidden');

  const call = useShopFloorCall({ token, side: 'customer' });
  const callLive = !!call.call && SF_LIVE_CALL_STATES.includes(call.call.state);

  const promptsRef = useRef<SfPromptCard[]>([]);
  const promptTimers = useRef(new Map<string, ReturnType<typeof setTimeout>>());
  const removedPromptIds = useRef(new Set<string>());      // ids only — so a late response cannot bring one back
  const unreadRef = useRef<Map<string, number> | null>(null);
  const launcherRef = useRef<HTMLElement | null>(null);
  const settingsEpoch = useRef(0);

  const setPrompts = useCallback((next: SfPromptCard[]) => {
    promptsRef.current = next;
    setPromptsState(next);
  }, []);

  const removePrompt = useCallback((id: string) => {
    const timer = promptTimers.current.get(id);
    if (timer !== undefined) clearTimeout(timer);
    promptTimers.current.delete(id);
    removedPromptIds.current.add(id);
    if (promptsRef.current.some((p) => p.id === id)) setPrompts(promptsRef.current.filter((p) => p.id !== id));
  }, [setPrompts]);

  const dropAllPrompts = useCallback(() => {
    promptTimers.current.forEach((timer) => clearTimeout(timer));
    promptTimers.current.clear();
    if (promptsRef.current.length) setPrompts([]);
  }, [setPrompts]);

  const announce = useCallback((text: string) => setLiveText(text), []);

  // ---- window state, persisted ----
  useEffect(() => {
    try {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ state: windowState, cid: activeConversationId }));
    } catch {
      /* storage unavailable */
    }
  }, [windowState, activeConversationId]);

  const focusLauncherOr = useCallback((fallbackTestId?: string) => {
    setTimeout(() => {
      const launcher = launcherRef.current;
      if (launcher && document.contains(launcher)) launcher.focus();
      else if (fallbackTestId) document.querySelector<HTMLElement>(`[data-testid="${fallbackTestId}"]`)?.focus();
    }, 0);
  }, []);

  const openConversation = useCallback((conversationId: string) => {
    setActiveConversationId(conversationId);
    setWindowState('expanded');
  }, []);
  const showList = useCallback(() => setActiveConversationId(null), []);
  const expand = useCallback(() => setWindowState('expanded'), []);
  const minimise = useCallback(() => {
    setWindowState('minimised');
    focusLauncherOr('sf-window-expand');
  }, [focusLauncherOr]);
  const close = useCallback(() => {
    if (callLive) {
      // a call is in progress: the window is put away, the call (and its indicator) stays
      setWindowState('minimised');
      focusLauncherOr('sf-window-expand');
      return;
    }
    setWindowState('closed');
    resetMicConsent();
    focusLauncherOr();
  }, [callLive, focusLauncherOr]);

  const patchConversation = useCallback((conversation: SfConversation) => {
    setConversations((list) => {
      const at = list.findIndex((c) => c.id === conversation.id);
      if (at === -1) return [conversation, ...list];
      const next = list.slice();
      next[at] = conversation;
      return next;
    });
  }, []);

  // ---- sync ----
  const applySync = useCallback((sync: Awaited<ReturnType<typeof fetchCustomerSync>>, sentAt: number, epoch: number) => {
    setConversations(sync.conversations ?? []);
    setCalls(sync.calls ?? []);
    if (sync.settings && epoch === settingsEpoch.current) setSettings(sync.settings);

    // unread: announce an increase (after the first sync), never the text
    const unread = new Map((sync.conversations ?? []).map((c) => [c.id, c.unread] as const));
    if (unreadRef.current) {
      for (const c of sync.conversations ?? []) {
        if (c.unread > (unreadRef.current.get(c.id) ?? 0)) {
          setLiveText(`New message from ${c.shop?.name || 'a shop'}`);
          break;
        }
      }
    }
    unreadRef.current = unread;

    // prompts
    const listed = sync.prompts ?? [];
    const listedIds = new Set(listed.map((p) => p.id));
    let next = promptsRef.current;
    for (const shown of promptsRef.current) {
      if (!listedIds.has(shown.id)) {
        const timer = promptTimers.current.get(shown.id);
        if (timer !== undefined) clearTimeout(timer);
        promptTimers.current.delete(shown.id);
        removedPromptIds.current.add(shown.id);
        next = next.filter((p) => p.id !== shown.id);
      }
    }
    for (const p of listed) {
      if (removedPromptIds.current.has(p.id) || next.some((shown) => shown.id === p.id)) continue;
      const remaining = Number(p.remaining_ms ?? 0);
      if (!p.body || !(remaining > 0)) continue;
      const hideAt = sentAt + remaining;
      const delay = Math.max(0, hideAt - now());
      const id = p.id;
      promptTimers.current.set(id, setTimeout(() => removePrompt(id), delay));
      next = [...next, { id, shop: p.shop ?? null, sender: p.sender ?? null, body: p.body, hideAt }];
      setLiveText(`New prompt from ${p.sender?.name || 'staff'} at ${p.shop?.name || 'a shop'}`);
    }
    if (next !== promptsRef.current) setPrompts(next);
  }, [removePrompt, setPrompts]);

  const fast = shopPages > 0 || windowState === 'expanded' || callLive;
  const polling = !!token && visible;

  useEffect(() => {
    if (typeof document === 'undefined') return;
    const onVisibility = () => setVisible(document.visibilityState !== 'hidden');
    document.addEventListener('visibilitychange', onVisibility);
    return () => document.removeEventListener('visibilitychange', onVisibility);
  }, []);

  useEffect(() => {
    if (!token || !polling) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const tick = async () => {
      timer = null;
      const sentAt = now();
      const epoch = settingsEpoch.current;
      try {
        const sync = await fetchCustomerSync(token);
        if (!stopped) applySync(sync, sentAt, epoch);
      } catch {
        /* a missed poll: the next one catches up; prompt timers do not depend on it */
      }
      if (!stopped) timer = setTimeout(tick, fast ? FAST_POLL_MS : SLOW_POLL_MS);
    };
    void tick();
    return () => {
      stopped = true;
      if (timer !== null) clearTimeout(timer);
    };
  }, [token, polling, fast, applySync]);

  // signed out: nothing of the previous person stays
  const hadToken = useRef(false);
  useEffect(() => {
    if (token) {
      hadToken.current = true;
      return;
    }
    if (!hadToken.current) return;   // not yet signed in (e.g. the session is still being restored)
    hadToken.current = false;
    dropAllPrompts();
    removedPromptIds.current.clear();
    unreadRef.current = null;
    setConversations([]);
    setCalls([]);
    setSettings(null);
    setPromptNotice(null);
    setLiveText('');
    setWindowState('closed');
    setActiveConversationId(null);
    resetMicConsent();
  }, [token, dropAllPrompts]);

  useEffect(() => () => {
    // eslint-disable-next-line react-hooks/exhaustive-deps
    promptTimers.current.forEach((timer) => clearTimeout(timer));
  }, []);

  const registerShopPage = useCallback(() => {
    setShopPages((n) => n + 1);
    let done = false;
    return () => {
      if (done) return;
      done = true;
      setShopPages((n) => Math.max(0, n - 1));
    };
  }, []);

  const startChatWithShop = useCallback(async (shopId: string, launcher?: HTMLElement | null) => {
    if (!token) throw new ShopFloorError(401, 'signed-out');
    if (launcher) launcherRef.current = launcher;
    const conversation = await startConversation(token, shopId);
    patchConversation(conversation);
    openConversation(conversation.id);
  }, [token, patchConversation, openConversation]);

  const saveSettings = useCallback(async (patch: Partial<Pick<SfSettings, 'presence_visibility' | 'share_phone_with_shops'>>) => {
    if (!token) return;
    settingsEpoch.current += 1;      // a sync already in flight must not put the old value back
    const saved = await updateSettings(token, patch);
    settingsEpoch.current += 1;
    setSettings(saved);
  }, [token]);

  const openPromptCard = useCallback(async (id: string) => {
    if (!token) return;
    removePrompt(id);                // the card (and its text) leaves the screen whatever the answer
    try {
      const result = await openPrompt(token, id);
      setPromptNotice(null);
      openConversation(result.conversation_id);
    } catch (err) {
      setPromptNotice(err instanceof ShopFloorError && err.status === 410 ? 'This prompt has expired' : sfMessageOf(err));
    }
  }, [token, removePrompt, openConversation]);

  const dismissPromptCard = useCallback((id: string) => {
    removePrompt(id);
    if (token) dismissPrompt(token, id).catch(() => undefined);
  }, [token, removePrompt]);

  const reportPromptCard = useCallback(async (id: string, reason: SfReportReason) => {
    removePrompt(id);
    if (!token) return;
    try {
      await reportPrompt(token, id, reason, true);
      setPromptNotice('Reported. This shop is now blocked.');
    } catch (err) {
      setPromptNotice(sfMessageOf(err));
    }
  }, [token, removePrompt]);

  const clearPromptNotice = useCallback(() => setPromptNotice(null), []);

  const unreadTotal = useMemo(() => conversations.reduce((sum, c) => sum + (c.unread || 0), 0), [conversations]);

  const value = useMemo<ShopFloorValue>(() => ({
    token, conversations, calls, settings, prompts, promptNotice, windowState, activeConversationId, unreadTotal,
    liveText, call, registerShopPage, startChatWithShop, openConversation, showList, expand, minimise, close,
    patchConversation, saveSettings, openPromptCard, dismissPromptCard, reportPromptCard, clearPromptNotice, announce,
  }), [
    token, conversations, calls, settings, prompts, promptNotice, windowState, activeConversationId, unreadTotal,
    liveText, call, registerShopPage, startChatWithShop, openConversation, showList, expand, minimise, close,
    patchConversation, saveSettings, openPromptCard, dismissPromptCard, reportPromptCard, clearPromptNotice, announce,
  ]);

  return <ShopFloorContext.Provider value={value}>{children}</ShopFloorContext.Provider>;
};
