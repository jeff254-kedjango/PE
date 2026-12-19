// ShopHeroEditor — the "Storefront hero" of a branch: up to HERO_MEDIA_MAX slides, each an image OR a video,
// shown to customers in this order. Part of the published profile: saved through the SAME route and permission as
// the other profile fields (PATCH …/branch/profile, shop_profile.profile.update) — the whole list is sent, in order.
//
// Files go through the existing Weespas trade-media upload (uploadTradeMedia — the two-token exception: the WEESPAS
// session token, images ≤10 MB, one video ≤250 MB per request) and the /uploads URL it returns becomes the slide.
// Every preview is loaded only through the media policy (TrustedImage / trustedMediaUrl); a slide whose URL the
// policy refuses shows a placeholder here, and the commerce service refuses to store it anyway.
import React, { useRef, useState } from 'react';
import { HERO_MEDIA_MAX, uploadTradeMedia, type HeroMedia } from '../../../../api/commerce';
import { trustedMediaUrl } from '../../../../utils/media';
import TrustedImage from '../../../ui/TrustedImage';
import '../ShopImagePicker.css';

const IMAGE_ACCEPT = 'image/jpeg,image/png,image/webp,image/avif';
const VIDEO_ACCEPT = 'video/mp4,video/webm,video/quicktime';
const ALT_MAX = 140;

interface ShopHeroEditorProps {
  /** The slides as the server holds them (the form follows them while untouched). */
  slides: HeroMedia[];
  onChange: (slides: HeroMedia[]) => void;
  /** Save the list (the parent sends it through the profile-update mutation). */
  onSave: () => void;
  /** True when the list differs from what the server holds. */
  dirty: boolean;
  busy: boolean;
  /** The Weespas session token — the upload pipeline's credential. null ⇒ uploads are not offered. */
  weespasToken: string | null;
  /** The refusal of the last save, if it was this form's. */
  refusal?: React.ReactNode;
}

const ShopHeroEditor: React.FC<ShopHeroEditorProps> = ({ slides, onChange, onSave, dirty, busy, weespasToken, refusal }) => {
  const imageInput = useRef<HTMLInputElement>(null);
  const videoInput = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState<'image' | 'video' | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const full = slides.length >= HERO_MEDIA_MAX;
  const locked = busy || uploading !== null;

  const move = (from: number, to: number) => {
    const next = slides.slice();
    const [moved] = next.splice(from, 1);
    next.splice(to, 0, moved);
    onChange(next);
  };

  const upload = async (kind: 'image' | 'video', file: File | undefined) => {
    if (!file || !weespasToken || full) return;
    setUploading(kind);
    setUploadError(null);
    try {
      const up = await uploadTradeMedia(weespasToken, kind === 'image' ? { images: [file] } : { images: [], video: file });
      const url = kind === 'image' ? up.images[0]?.url : up.video?.url;
      if (!url) throw new Error('no url');
      onChange([...slides, { kind, url, alt: null }]);
    } catch {
      setUploadError(`The ${kind} could not be uploaded. Nothing was added.`);
    } finally {
      setUploading(null);
      if (imageInput.current) imageInput.current.value = '';
      if (videoInput.current) videoInput.current.value = '';
    }
  };

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (dirty) onSave();
  };

  return (
    <form className="ops__form" onSubmit={submit} aria-labelledby="ops-hero-h" data-testid="branch-hero-form">
      <h3 id="ops-hero-h">Storefront hero</h3>
      <p className="team__note">
        Up to {HERO_MEDIA_MAX} slides — photos or short videos — shown to customers at the top of your storefront, in
        this order. Videos play muted.
      </p>
      {slides.length === 0
        ? <p className="team__note" data-testid="hero-empty">No slides yet.</p>
        : (
          <ol className="ops__items" data-testid="hero-slides">
            {slides.map((slide, i) => {
              const label = `Slide ${i + 1}`;
              const src = slide.kind === 'video' ? trustedMediaUrl(slide.url) : undefined;
              return (
                <li key={`${i}-${slide.url}`} className="ops__item" data-testid="hero-slide" data-kind={slide.kind}
                    aria-label={`${label}: ${slide.kind}`}>
                  <div className="shop-image__row">
                    <div className="shop-image__preview shop-image__preview--wide" aria-hidden="true">
                      {slide.kind === 'image'
                        ? <TrustedImage src={slide.url} alt="" fallback={<span className="shop-image__placeholder">▧</span>} />
                        : src
                          ? <video src={src} muted playsInline preload="metadata" data-testid="hero-video-preview"
                                   style={{ width: '100%', height: '100%', objectFit: 'cover' }} />
                          : <span className="shop-image__placeholder">▶</span>}
                    </div>
                    <span className="ops__badge">{slide.kind === 'image' ? 'Image' : 'Video'}</span>
                    <span className="ops__inline">
                      <button type="button" className="seller-btn seller-btn--ghost" disabled={locked || i === 0}
                              aria-label={`Move ${label.toLowerCase()} up`} onClick={() => move(i, i - 1)}>↑</button>
                      <button type="button" className="seller-btn seller-btn--ghost" disabled={locked || i === slides.length - 1}
                              aria-label={`Move ${label.toLowerCase()} down`} onClick={() => move(i, i + 1)}>↓</button>
                      <button type="button" className="seller-btn seller-btn--ghost" disabled={locked}
                              aria-label={`Remove ${label.toLowerCase()}`}
                              onClick={() => onChange(slides.filter((_, j) => j !== i))}>Remove</button>
                    </span>
                  </div>
                  <div className="seller-field">
                    <label htmlFor={`hero-alt-${i}`}>Description <span className="seller-field__hint">(optional, for screen readers)</span></label>
                    <input id={`hero-alt-${i}`} type="text" maxLength={ALT_MAX} value={slide.alt ?? ''} disabled={locked}
                           onChange={(e) => onChange(slides.map((s, j) => (j === i ? { ...s, alt: e.target.value } : s)))} />
                  </div>
                </li>
              );
            })}
          </ol>
        )}

      <input ref={imageInput} type="file" accept={IMAGE_ACCEPT} className="shop-image__input" tabIndex={-1}
             aria-label="Image file for a new slide" data-testid="hero-image-input" disabled={locked || full || !weespasToken}
             onChange={(e) => void upload('image', e.target.files?.[0])} />
      <input ref={videoInput} type="file" accept={VIDEO_ACCEPT} className="shop-image__input" tabIndex={-1}
             aria-label="Video file for a new slide" data-testid="hero-video-input" disabled={locked || full || !weespasToken}
             onChange={(e) => void upload('video', e.target.files?.[0])} />
      <div className="ops__actions">
        <button type="button" className="seller-btn seller-btn--ghost" disabled={locked || full || !weespasToken}
                onClick={() => imageInput.current?.click()}>
          {uploading === 'image' ? 'Uploading image…' : 'Add image'}
        </button>
        <button type="button" className="seller-btn seller-btn--ghost" disabled={locked || full || !weespasToken}
                onClick={() => videoInput.current?.click()}>
          {uploading === 'video' ? 'Uploading video…' : 'Add video'}
        </button>
        <button type="submit" className="seller-btn seller-btn--primary" disabled={locked || !dirty} data-testid="branch-hero-save">
          Save storefront hero
        </button>
      </div>
      {full && <p className="team__note">{HERO_MEDIA_MAX} slides is the most a storefront shows — remove one to add another.</p>}
      {!weespasToken && <p className="team__note">Sign in again to upload new media.</p>}
      {uploadError && <p className="team__note" role="alert" data-testid="hero-upload-error">{uploadError}</p>}
      {refusal}
    </form>
  );
};

export default ShopHeroEditor;
