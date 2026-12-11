// The "file could not be loaded" state: a stored media reference whose file is missing must be
// shown as unavailable — not as a browser broken-image glyph, an empty black player, or a
// stand-in picture. (The URLs here are test fixtures; nothing is fetched under jsdom.)
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import TrustedImage from './TrustedImage';
import MediaUnavailable from './MediaUnavailable';
import MediaCarousel from '../trade/MediaCarousel';

/** The one <img> rendered — the test fails here, clearly, if there is none. */
function image(container: HTMLElement): HTMLImageElement {
  const img = container.querySelector('img');
  if (!img) throw new Error('no <img> was rendered');
  return img;
}

describe('TrustedImage when the file cannot be loaded', () => {
  it('shows the image until it fails, then the unavailable state named after the image', () => {
    const { container } = render(<TrustedImage src="/uploads/images/gone.webp" alt="Two-bedroom flat" className="card-img" />);
    const img = image(container);
    fireEvent.error(img);
    expect(container.querySelector('img')).toBeNull();
    const state = screen.getByTestId('media-unavailable');
    expect(state).toHaveAttribute('data-media-state', 'unavailable');
    expect(state).toHaveAccessibleName('Two-bedroom flat — image unavailable');
    expect(state).toHaveClass('card-img');
    expect(state).toHaveTextContent('Image unavailable');
  });

  it("uses the caller's fallback when it has one", () => {
    const { container } = render(<TrustedImage src="/uploads/avatars/gone.jpg" alt="Agent" fallback={<span data-testid="initials">A</span>} />);
    fireEvent.error(image(container));
    expect(screen.getByTestId('initials')).toBeInTheDocument();
    expect(screen.queryByTestId('media-unavailable')).toBeNull();
  });

  it('renders nothing for a decorative image that fails (no announcement for decoration)', () => {
    const { container } = render(<TrustedImage src="/uploads/images/gone.webp" alt="" aria-hidden="true" />);
    fireEvent.error(image(container));
    expect(container).toBeEmptyDOMElement();
  });

  it("still calls the caller's onError", () => {
    const onError = vi.fn();
    const { container } = render(<TrustedImage src="/uploads/images/gone.webp" alt="x" onError={onError} />);
    fireEvent.error(image(container));
    expect(onError).toHaveBeenCalledTimes(1);
  });

  it('a failure belongs to that URL only: a new src is tried again', () => {
    const { container, rerender } = render(<TrustedImage src="/uploads/images/gone.webp" alt="x" />);
    fireEvent.error(image(container));
    expect(container.querySelector('img')).toBeNull();
    rerender(<TrustedImage src="/uploads/images/present.webp" alt="x" />);
    expect(container.querySelector('img')).toHaveAttribute('src', expect.stringContaining('/uploads/images/present.webp'));
  });

  it('never substitutes another picture for the missing one', () => {
    const { container } = render(<TrustedImage src="/uploads/images/gone.webp" alt="x" />);
    fireEvent.error(image(container));
    expect(container.querySelectorAll('img, picture, svg image')).toHaveLength(0);
  });
});

describe('MediaUnavailable', () => {
  it('names the kind of media and what it was', () => {
    render(<MediaUnavailable kind="video" label="Shop tour" />);
    expect(screen.getByRole('img', { name: 'Shop tour — video unavailable' })).toHaveTextContent('Video unavailable');
  });
});

describe('MediaCarousel when a video file cannot be loaded', () => {
  it('replaces the dead player with the unavailable state, and tries the next slide on its own', () => {
    render(<MediaCarousel urls={['/uploads/trade/videos/gone.mp4', '/uploads/trade/videos/other.mp4']} title="Advert" onSelect={vi.fn()} />);
    fireEvent.error(screen.getByTestId('carousel-video'));
    expect(screen.queryByTestId('carousel-video')).toBeNull();
    expect(screen.getByRole('img', { name: 'Advert — video unavailable' })).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText(/next/i));
    expect(screen.getByTestId('carousel-video')).toHaveAttribute('src', expect.stringContaining('other.mp4'));
  });
});
