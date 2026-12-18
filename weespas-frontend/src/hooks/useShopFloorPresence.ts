// useShopFloorPresence — "I am in this shop now" (WP-C12).
//
// While a signed-in customer has a shop's page open, POST the shop-floor presence heartbeat at
// once and then every `heartbeat_every_s` seconds (the server says how often); on leaving the
// page (unmount, or the page being hidden for good) DELETE the presence so the shop's floor
// drops the customer immediately instead of after the server's own lapse.
//
// `shopId` is the COMMERCE shop id. Idle without a shop id, a session, or the ShopFloorProvider.
// Errors are silent: presence lapses by itself, and a shop page must never break over it.
import { useEffect } from 'react';
import { presenceHeartbeat, presenceLeave } from '../api/shopfloor';
import { useShopFloorOptional } from '../components/shopfloor/ShopFloorContext';

const DEFAULT_EVERY_S = 20;

export function useShopFloorPresence(shopId: string | null | undefined): void {
  const floor = useShopFloorOptional();
  const token = floor?.token ?? null;
  const registerShopPage = floor?.registerShopPage;

  useEffect(() => {
    if (!shopId || !token || !registerShopPage) return;
    const unregister = registerShopPage();
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const beat = async () => {
      timer = null;
      let everyS = DEFAULT_EVERY_S;
      try {
        const reply = await presenceHeartbeat(token, shopId);
        if (typeof reply?.heartbeat_every_s === 'number' && reply.heartbeat_every_s > 0) everyS = reply.heartbeat_every_s;
      } catch {
        /* silent */
      }
      if (!stopped) timer = setTimeout(beat, everyS * 1000);
    };
    void beat();

    const onPageHide = () => presenceLeave(token, shopId);
    window.addEventListener('pagehide', onPageHide);

    return () => {
      stopped = true;
      if (timer !== null) clearTimeout(timer);
      window.removeEventListener('pagehide', onPageHide);
      unregister();
      presenceLeave(token, shopId);
    };
  }, [shopId, token, registerShopPage]);
}
