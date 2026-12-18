// "Chat with this shop" — on a shop's page. Opens (or reopens) the customer's conversation with
// the shop and shows it in the floating window. Renders nothing for a signed-out visitor or
// where the ShopFloorProvider is not mounted.
import React, { useRef, useState } from 'react';
import { sfMessageOf } from '../../api/shopfloor';
import { useShopFloorOptional } from './ShopFloorContext';
import './shopfloor.css';

export const ShopFloorLauncher: React.FC<{ shopId: string | null | undefined; className?: string }> = ({ shopId, className }) => {
  const floor = useShopFloorOptional();
  const ref = useRef<HTMLButtonElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!floor || !floor.token || !shopId) return null;

  const open = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await floor.startChatWithShop(shopId, ref.current);
    } catch (err) {
      setError(sfMessageOf(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <span className={`sf-launcher${className ? ` ${className}` : ''}`}>
      <button ref={ref} type="button" className="sf-btn sf-btn--primary" data-testid="sf-chat-launcher" aria-busy={busy} onClick={() => void open()}>
        Chat with this shop
      </button>
      {error && <span className="sf-launcher__error" role="alert" data-testid="sf-launcher-error">{error}</span>}
    </span>
  );
};

export default ShopFloorLauncher;
