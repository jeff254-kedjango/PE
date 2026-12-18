// One message of a shop-floor conversation, and its attachment.
//
// Attachments are fetched WITH the bearer into a Blob and shown through an object URL that is
// revoked when the message leaves the screen — there is no public URL for one.
import React, { useEffect, useRef, useState } from 'react';
import { fetchAttachmentBlob, type SfAttachment, type SfMessage } from '../../api/shopfloor';
import TrustedImage from '../ui/TrustedImage';
import { formatElapsed, formatTime, SfAvatar } from './ui';

export type SfBubbleStatus = 'sending' | 'sent' | 'delivered' | 'read' | 'failed' | 'received';

const STATUS_TEXT: Record<SfBubbleStatus, string> = {
  sending: 'Sending…',
  sent: 'Sent',
  delivered: 'Delivered',
  read: 'Read',
  failed: 'Not delivered',
  received: '',
};

/** Why the SENDER's attachment did not reach the other side (the recipient never gets such a message). */
export function attachmentFailureText(message: Pick<SfMessage, 'failure'>): string {
  return message.failure === 'attachment-unsafe'
    ? 'Not delivered — failed the safety scan'
    : 'Not delivered — could not be scanned';
}

function useAttachmentUrl(token: string, base: string, attachment: SfAttachment, eager: boolean) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const urlRef = useRef<string | null>(null);
  const loading = useRef<Promise<string | null> | null>(null);
  const alive = useRef(true);

  const load = (): Promise<string | null> => {
    if (urlRef.current) return Promise.resolve(urlRef.current);
    if (!loading.current) {
      loading.current = fetchAttachmentBlob(token, base, attachment.id)
        .then((blob) => {
          const created = URL.createObjectURL(blob);
          if (!alive.current) {
            URL.revokeObjectURL(created);
            return null;
          }
          urlRef.current = created;
          setUrl(created);
          return created;
        })
        .catch(() => {
          loading.current = null;
          if (alive.current) setFailed(true);
          return null;
        });
    }
    return loading.current;
  };

  useEffect(() => {
    alive.current = true;
    if (eager) void load();
    return () => {
      alive.current = false;
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
      urlRef.current = null;
      loading.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, base, attachment.id, eager]);

  return { url, failed, load };
}

const ImageAttachment: React.FC<{ token: string; base: string; attachment: SfAttachment }> = ({ token, base, attachment }) => {
  const { url, failed } = useAttachmentUrl(token, base, attachment, true);
  if (failed) return <span className="sf-msg__note">This image is not available.</span>;
  if (!url) return <span className="sf-msg__note">Loading image…</span>;
  // a blob: URL of bytes fetched with the bearer — the only kind of URL this image can have
  return (
    <TrustedImage className="sf-msg__image" src={url} localPreview alt="Image sent in this conversation" data-testid="sf-image"
      fallback={<span className="sf-msg__note">This image is not available.</span>} />
  );
};

const VoiceAttachment: React.FC<{ token: string; base: string; attachment: SfAttachment }> = ({ token, base, attachment }) => {
  const { url, failed, load } = useAttachmentUrl(token, base, attachment, false);
  const audio = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState(false);
  const duration = attachment.duration_ms != null ? formatElapsed(attachment.duration_ms) : null;

  const wantPlay = useRef(false);

  // the element's source is the object URL (set by React once the bytes have arrived)
  useEffect(() => {
    if (!url || !wantPlay.current) return;
    wantPlay.current = false;
    const played = audio.current?.play();
    if (played && typeof played.catch === 'function') played.catch(() => undefined);
  }, [url]);

  const toggle = async () => {
    const el = audio.current;
    if (!el) return;
    if (playing) {
      el.pause();
      return;
    }
    if (url) {
      try {
        await el.play();
      } catch {
        /* playback refused by the browser */
      }
      return;
    }
    wantPlay.current = true;
    await load();
  };

  return (
    <span className="sf-msg__voice">
      <button
        type="button"
        className="sf-btn sf-btn--small"
        data-testid="sf-voice-play"
        aria-label={playing ? 'Pause voice note' : `Play voice note${duration ? `, ${duration}` : ''}`}
        onClick={toggle}
      >
        {playing ? 'Pause' : 'Play'}
      </button>
      <span className="sf-msg__voice-label">Voice note{duration ? ` · ${duration}` : ''}</span>
      {failed && <span className="sf-msg__note">This voice note is not available.</span>}
      <audio
        ref={audio}
        src={url ?? undefined}
        preload="none"
        data-testid="sf-voice-audio"
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onEnded={() => setPlaying(false)}
      />
    </span>
  );
};

/** A location: the coordinates and a link to OpenStreetMap — no embedded third-party map. */
export const LocationCard: React.FC<{ location: NonNullable<SfMessage['location']> }> = ({ location }) => {
  const lat = Number(location.lat).toFixed(5);
  const lng = Number(location.lng).toFixed(5);
  return (
    <span className="sf-msg__location" data-testid="sf-location-card">
      <strong>Location shared</strong>
      <span>
        {lat}, {lng}
        {location.accuracy_m != null ? ` (within about ${Math.round(location.accuracy_m)} m)` : ''}
      </span>
      <a
        href={`https://www.openstreetmap.org/?mlat=${lat}&mlon=${lng}#map=17/${lat}/${lng}`}
        target="_blank"
        rel="noopener noreferrer"
        data-testid="sf-location-link"
      >
        Open in OpenStreetMap
      </a>
    </span>
  );
};

export interface BubbleProps {
  token: string;
  base: string;
  message: SfMessage;
  /** Overrides the server's status (a message still being sent, or one whose send failed). */
  status?: SfBubbleStatus;
  error?: string | null;
  onRetry?: () => void;
  onDiscard?: () => void;
}

export const ShopFloorMessage: React.FC<BubbleProps> = ({ token, base, message, status, error, onRetry, onDiscard }) => {
  const shown: SfBubbleStatus = status ?? (message.mine ? (message.status ?? 'sent') : 'received');
  const attachment = message.attachment;
  const system = message.from === 'system';

  let content: React.ReactNode;
  if (message.kind === 'location' && message.location) {
    content = <LocationCard location={message.location} />;
  } else if (attachment && message.id && !status) {
    if (!attachment.available) {
      content = <span className="sf-msg__failure" data-testid="sf-attachment-failure">{attachmentFailureText(message)}</span>;
    } else if (attachment.kind === 'audio' || message.kind === 'voice_note') {
      content = <VoiceAttachment token={token} base={base} attachment={attachment} />;
    } else {
      content = <ImageAttachment token={token} base={base} attachment={attachment} />;
    }
  } else if (message.kind === 'image') {
    content = <span className="sf-msg__note">Image</span>;
  } else if (message.kind === 'voice_note') {
    content = <span className="sf-msg__note">Voice note</span>;
  } else if (message.kind === 'reference' && message.reference) {
    content = <span className="sf-msg__note">Shared {message.reference.kind}</span>;
  } else {
    content = <span className="sf-msg__text">{message.body}</span>;
  }

  return (
    <li
      className={`sf-msg sf-msg--${system ? 'system' : message.mine ? 'mine' : 'theirs'}`}
      data-testid="sf-message"
      data-from={message.from}
      data-kind={message.kind}
      data-status={shown}
    >
      {message.from === 'shop' && message.sender && (
        <span className="sf-msg__sender" data-testid="sf-message-sender">
          <SfAvatar src={message.sender.avatar} name={message.sender.name} size={22} />
          <span className="sf-msg__sender-name">{message.sender.name || 'Shop staff'}</span>
          {message.sender.role_title && <span className="sf-msg__sender-role">{message.sender.role_title}</span>}
          {message.sender.shop_name && <span className="sf-msg__sender-shop">{message.sender.shop_name}</span>}
        </span>
      )}
      <span className="sf-msg__bubble">{content}</span>
      {!system && (
        <span className="sf-msg__meta">
          {message.created_at && <time dateTime={message.created_at}>{formatTime(message.created_at)}</time>}
          {STATUS_TEXT[shown] && (
            <span className={`sf-msg__status sf-msg__status--${shown}`} data-testid="sf-message-status">{STATUS_TEXT[shown]}</span>
          )}
        </span>
      )}
      {shown === 'failed' && (error || onRetry) && (
        <span className="sf-msg__failed" role="alert">
          {error && <span data-testid="sf-message-error">{error}</span>}
          {onRetry && (
            <button type="button" className="sf-btn sf-btn--small" data-testid="sf-retry" onClick={onRetry}>Retry</button>
          )}
          {onDiscard && (
            <button type="button" className="sf-btn sf-btn--small" data-testid="sf-discard" onClick={onDiscard}>Discard</button>
          )}
        </span>
      )}
    </li>
  );
};
