// What the application shows when a media FILE could not be loaded — the reference exists, the
// bytes did not arrive (a 404 from the media root, a network failure, an unplayable file).
//
// It is an honest state, not a stand-in: no stock picture, no silent blank, no browser
// broken-image glyph. The reference in the database is untouched; when the file is back in the
// media root the same reference displays again.
import React from 'react';
import './MediaUnavailable.css';

export type MediaKind = 'image' | 'video';

export interface MediaUnavailableProps {
  kind: MediaKind;
  /** What the media was (the image's alt text, the video's title) — announced with the state. */
  label?: string;
  className?: string;
  /** Compact: the label only, for thumbnails and tiles. */
  compact?: boolean;
}

const TEXT: Record<MediaKind, { title: string; detail: string }> = {
  image: { title: 'Image unavailable', detail: 'The file could not be loaded.' },
  video: { title: 'Video unavailable', detail: 'The file could not be loaded or played.' },
};

const MediaUnavailable: React.FC<MediaUnavailableProps> = ({ kind, label, className, compact = false }) => {
  const text = TEXT[kind];
  return (
    <span
      className={`media-unavailable media-unavailable--${kind}${compact ? ' media-unavailable--compact' : ''}${className ? ` ${className}` : ''}`}
      role="img"
      aria-label={label ? `${label} — ${text.title.toLowerCase()}` : text.title}
      data-media-state="unavailable"
      data-testid="media-unavailable"
    >
      <span className="media-unavailable__title" aria-hidden="true">{text.title}</span>
      {!compact && <span className="media-unavailable__detail" aria-hidden="true">{text.detail}</span>}
    </span>
  );
};

export default MediaUnavailable;
