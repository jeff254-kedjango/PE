import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import RadarLoader, { RadarLoaderBlock } from './RadarLoader';

describe('RadarLoader', () => {
  it('announces loading: role=status, polite, busy, with the label as (visually hidden) text', () => {
    render(<RadarLoader label="Loading page" />);
    const status = screen.getByRole('status');
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(status).toHaveAttribute('aria-busy', 'true');
    expect(status).toHaveTextContent('Loading page');
    expect(screen.getByText('Loading page')).toHaveClass('radar-loader__sr');
  });

  it('falls back to the label "Loading"', () => {
    render(<RadarLoader />);
    expect(screen.getByRole('status').textContent).toBe('Loading');
  });

  it('renders the label visibly with showLabel', () => {
    render(<RadarLoader label="Loading map…" showLabel />);
    const label = screen.getByText('Loading map…');
    expect(label).toHaveClass('radar-loader__label');
    expect(label).not.toHaveClass('radar-loader__sr');
  });

  it('decorative: aria-hidden, no role, no text', () => {
    const { container } = render(<RadarLoader decorative label="Never rendered" />);
    const root = container.firstElementChild as HTMLElement;
    expect(screen.queryByRole('status')).toBeNull();
    expect(root).toHaveAttribute('aria-hidden', 'true');
    expect(root).not.toHaveAttribute('role');
    expect(root).not.toHaveAttribute('aria-live');
    expect(root.textContent).toBe('');
  });

  it('adds nothing to the text or role of an element that already announces', () => {
    render(
      <p role="status">
        <RadarLoader size="sm" decorative inline />
        Loading the stock…
      </p>,
    );
    expect(screen.getByRole('status').textContent).toBe('Loading the stock…');
    expect(screen.getByText('Loading the stock…')).toHaveAttribute('role', 'status');
  });

  it('applies size, tone, layout and custom classes', () => {
    const { container, rerender } = render(<RadarLoader decorative />);
    expect(container.firstElementChild).toHaveClass('radar-loader', 'radar-loader--md', 'radar-loader--onDark', 'radar-loader--block');

    rerender(<RadarLoader decorative size="xs" tone="current" inline className="extra" />);
    expect(container.firstElementChild).toHaveClass('radar-loader--xs', 'radar-loader--current', 'radar-loader--inline', 'extra');
    expect(container.firstElementChild).not.toHaveClass('radar-loader--block');
    expect(container.querySelector('svg')).toHaveAttribute('width', '16');
  });

  it.each([
    ['xs', 16],
    ['sm', 20],
    ['md', 40],
    ['lg', 72],
    ['xl', 120],
  ] as const)('size %s draws at %ipx', (size, px) => {
    const { container } = render(<RadarLoader decorative size={size} />);
    const svg = container.querySelector('svg');
    expect(svg).toHaveAttribute('width', String(px));
    expect(svg).toHaveAttribute('height', String(px));
    expect(svg).toHaveAttribute('aria-hidden', 'true');
    expect(svg).toHaveAttribute('focusable', 'false');
  });

  it('drops blips, inner rings and crosshair at xs/sm but keeps the sweep', () => {
    const { container, rerender } = render(<RadarLoader decorative size="sm" />);
    expect(container.querySelectorAll('.radar-loader__blip')).toHaveLength(0);
    expect(container.querySelectorAll('.radar-loader__ring')).toHaveLength(1);
    expect(container.querySelector('.radar-loader__crosshair')).toBeNull();
    expect(container.querySelector('.radar-loader__sweep')).not.toBeNull();

    rerender(<RadarLoader decorative size="lg" />);
    expect(container.querySelectorAll('.radar-loader__blip')).toHaveLength(3);
    expect(container.querySelectorAll('.radar-loader__ring')).toHaveLength(3);
    expect(container.querySelector('.radar-loader__crosshair')).not.toBeNull();
  });

  it('gives each instance its own gradient ids, and references them', () => {
    const { container } = render(
      <>
        <RadarLoader decorative />
        <RadarLoader decorative />
      </>,
    );
    const ids = Array.from(container.querySelectorAll('linearGradient, radialGradient')).map((g) => g.id);
    expect(ids).toHaveLength(4);
    expect(new Set(ids).size).toBe(4);
    ids.forEach((id) => expect(id).toMatch(/^[A-Za-z][\w-]*$/));

    const wedges = container.querySelectorAll('.radar-loader__wedge');
    expect(wedges[0].getAttribute('fill')).toBe(`url(#${ids[0]})`);
    expect(wedges[1].getAttribute('fill')).toBe(`url(#${ids[2]})`);
  });
});

describe('RadarLoaderBlock', () => {
  it('centres one announcing loader, with a hidden label by default', () => {
    const { container } = render(<RadarLoaderBlock minHeight="page" label="Loading page" />);
    expect(container.firstElementChild).toHaveClass('radar-loader-block', 'radar-loader-block--page');
    expect(screen.getByRole('status')).toHaveTextContent('Loading page');
    expect(screen.getByText('Loading page')).toHaveClass('radar-loader__sr');
    expect(container.querySelector('.radar-loader')).toHaveClass('radar-loader--lg');
  });

  it('defaults to a section-height block with a medium loader, and can show its label', () => {
    const { container } = render(<RadarLoaderBlock label="Loading preferences" showLabel />);
    expect(container.firstElementChild).toHaveClass('radar-loader-block--section');
    expect(container.querySelector('.radar-loader')).toHaveClass('radar-loader--md');
    expect(screen.getByText('Loading preferences')).toHaveClass('radar-loader__label');
  });
});
