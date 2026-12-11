// The application's only <img>.
//
// An image is requested as soon as it is rendered, so whoever supplies its URL chooses which
// server learns the viewer's IP address. Every image URL the app shows comes from API data
// (listing photos, avatars, shop banners, trade media), so none of it may reach an <img>
// unchecked. This component is that check: `src` is treated as untrusted, run through the
// trusted-media-origin policy (utils/media.ts `trustedMediaUrl`), and either the normalised
// URL is rendered or the `fallback` is — never the raw value.
//
// Rule: application code does not write <img>, srcSet, poster or a CSS image itself; it uses
// this component (or `trustedMediaUrl` for a <video poster>). `imageSinks.test.ts` enforces it.
import React from 'react';
import { localPreviewUrl, trustedMediaUrl } from '../../utils/media';
import MediaUnavailable from './MediaUnavailable';
import { useMediaFailure } from '../../hooks/useMediaFailure';

/** One `srcSet` candidate: an untrusted URL and its descriptor ("200w", "2x"). */
export interface TrustedImageCandidate {
  src: unknown;
  descriptor: string;
}

export interface TrustedImageProps
  extends Omit<React.ImgHTMLAttributes<HTMLImageElement>, 'src' | 'srcSet'> {
  /** The image URL, straight from the API: a relative `/uploads/...` path or an absolute URL. */
  src: unknown;
  /** Responsive candidates. Each is checked on its own; refused ones are dropped. */
  srcSet?: ReadonlyArray<TrustedImageCandidate>;
  /**
   * Also accept a `blob:` URL — the preview of a file the user has just picked
   * (URL.createObjectURL). Set only where `src` can be such a preview.
   */
  localPreview?: boolean;
  /**
   * Rendered instead of the image when there is no URL, it is refused, or the file could not be
   * loaded. Default: nothing when there is no usable URL; when a real URL FAILED to load, the
   * "Image unavailable" state (never the browser's broken-image glyph) — except for a decorative
   * image (empty alt), which then renders nothing.
   */
  fallback?: React.ReactNode;
}

/**
 * `<img>` for a URL that came from the API. Renders `fallback` unless the URL resolves to an
 * origin this application serves media from. All other props go to the <img> unchanged.
 */
const TrustedImage = React.forwardRef<HTMLImageElement, TrustedImageProps>(function TrustedImage(
  { src, srcSet, localPreview = false, fallback = null, ...imgProps },
  ref,
) {
  const url = (localPreview ? localPreviewUrl(src) : undefined) ?? trustedMediaUrl(src);
  if (!url) return <>{fallback}</>;
  return <CheckedImage ref={ref} url={url} srcSet={srcSet} fallback={fallback} imgProps={imgProps} />;
});

interface CheckedImageProps {
  /** A URL the policy has ALREADY accepted (TrustedImage above is the only caller). */
  url: string;
  srcSet?: ReadonlyArray<TrustedImageCandidate>;
  fallback: React.ReactNode;
  imgProps: Omit<React.ImgHTMLAttributes<HTMLImageElement>, 'src' | 'srcSet'>;
}

/**
 * The <img> itself, for a URL that passed the check — and what is shown when the FILE behind that
 * URL does not arrive (a 404 from the media root, a network failure): the caller's fallback, else
 * the "Image unavailable" state. Never the browser's broken-image glyph, never another picture.
 * Not exported: an <img> is only ever reached through TrustedImage's check.
 */
const CheckedImage = React.forwardRef<HTMLImageElement, CheckedImageProps>(function CheckedImage(
  { url, srcSet, fallback, imgProps },
  ref,
) {
  const [failed, markFailed] = useMediaFailure(url);
  if (failed) {
    if (fallback !== null && fallback !== undefined) return <>{fallback}</>;
    if (!imgProps.alt) return null;       // decorative: nothing to announce
    return <MediaUnavailable kind="image" label={imgProps.alt} className={imgProps.className} compact />;
  }

  // Only the structured form is honoured: a raw srcset string (possible from untyped code) is ignored.
  const candidates = (Array.isArray(srcSet) ? srcSet : [])
    .map(({ src: candidate, descriptor }) => {
      const candidateUrl = trustedMediaUrl(candidate);
      // A URL ending in a comma would be split by the srcset parser; a descriptor is a width or density.
      const usable = candidateUrl !== undefined && !candidateUrl.endsWith(',') && /^\d+(\.\d+)?[wx]$/.test(descriptor);
      return usable ? `${candidateUrl} ${descriptor}` : undefined;
    })
    .filter((candidate): candidate is string => candidate !== undefined);

  return (
    <img
      // Defence in depth only: the image host is not told which page the viewer was on. It
      // does NOT hide the viewer's IP address — the origin check above is what does the work.
      referrerPolicy="no-referrer"
      {...imgProps}
      ref={ref}
      src={url}
      onError={(event) => {
        markFailed();
        imgProps.onError?.(event);
      }}
      srcSet={candidates.length > 0 ? candidates.join(', ') : undefined}
    />
  );
});

export default TrustedImage;
