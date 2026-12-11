import React, { useId } from 'react';
import './RadarLoader.css';

/**
 * The same component as weespas-frontend/src/components/ui/RadarLoader.tsx (markup, classes and stylesheet are kept
 * identical so that Weespas and the InSAR workspace share one loading identity). The two front ends are separate
 * packages with no shared library, so the file is carried in both; the only difference is the default tone — this
 * client is dark, so it defaults to `onDark`, with the accent taken from --color-accent (index.css: signal cyan).
 *
 * RadarLoader — the one Weespas loading indicator: a small radar display (concentric rings, a
 * rotating scanning sweep, softly glowing "detections").
 *
 * Two modes:
 *   - announcing (default): the root is `role="status"` and carries the label text (visible with
 *     `showLabel`, otherwise visually hidden);
 *   - `decorative`: the whole thing is `aria-hidden`, with no role and no text. Use it inside an
 *     element that already announces (a `role="status"` line, a busy button with its own text).
 *
 * Motion is CSS only (RadarLoader.css): a 2.4s linear sweep rotation and opacity-only blips. The
 * un-animated SVG is a complete radar emblem, so reduced motion / no CSS / print still read.
 */

type RadarLoaderSize = 'xs' | 'sm' | 'md' | 'lg' | 'xl';
type RadarLoaderTone = 'brand' | 'onDark' | 'onAccent' | 'current';

interface RadarLoaderProps {
  /** xs 16px · sm 20px · md 40px · lg 72px · xl 120px. xs/sm are for inline use and drop detail. */
  size?: RadarLoaderSize;
  /** The loading announcement, e.g. "Loading page". Defaults to "Loading". */
  label?: string;
  /** Show the label next to the radar instead of visually hiding it. */
  showLabel?: boolean;
  /** Purely visual: aria-hidden, no role, no text in the DOM. */
  decorative?: boolean;
  /** brand: light surfaces · onDark: dark surfaces · onAccent / current: follows `currentColor`. */
  tone?: RadarLoaderTone;
  /** Inline-flex, aligned to the middle of the surrounding text (inside text / buttons). */
  inline?: boolean;
  className?: string;
}

const PIXELS: Record<RadarLoaderSize, number> = { xs: 16, sm: 20, md: 40, lg: 72, xl: 120 };

/** Fixed "detections": centre x/y in the 100×100 view box (60°, 200° and 300° round the dial). */
const BLIPS = [
  { x: 72.5, y: 37 },
  { x: 39.7, y: 78.2 },
  { x: 34.4, y: 41 },
];

const RadarLoader: React.FC<RadarLoaderProps> = ({
  size = 'md',
  label = 'Loading',
  showLabel = false,
  decorative = false,
  tone = 'onDark',
  inline = false,
  className,
}) => {
  // useId yields ":r0:"-style values; strip the colons so the ids are safe inside url(#…).
  const uid = useId().replace(/:/g, '');
  const sweepId = `radar-sweep-${uid}`;
  const glowId = `radar-glow-${uid}`;
  const detailed = size !== 'xs' && size !== 'sm';
  const px = PIXELS[size];

  const rootClass = [
    'radar-loader',
    `radar-loader--${size}`,
    `radar-loader--${tone}`,
    inline ? 'radar-loader--inline' : 'radar-loader--block',
    className,
  ]
    .filter(Boolean)
    .join(' ');

  const svg = (
    <svg
      className="radar-loader__svg"
      viewBox="0 0 100 100"
      width={px}
      height={px}
      fill="none"
      aria-hidden="true"
      focusable="false"
    >
      <defs>
        <linearGradient id={sweepId} gradientUnits="userSpaceOnUse" x1="9" y1="30" x2="50" y2="30">
          <stop className="radar-loader__stop-sweep" offset="0" stopColor="currentColor" stopOpacity="0" />
          <stop className="radar-loader__stop-sweep" offset="1" stopColor="currentColor" stopOpacity="0.85" />
        </linearGradient>
        <radialGradient id={glowId}>
          <stop className="radar-loader__stop-glow" offset="0" stopColor="currentColor" stopOpacity="0.9" />
          <stop className="radar-loader__stop-glow" offset="1" stopColor="currentColor" stopOpacity="0" />
        </radialGradient>
      </defs>

      <circle className="radar-loader__dish" cx="50" cy="50" r="45" fill="currentColor" fillOpacity="0.06" />
      <circle
        className="radar-loader__ring radar-loader__ring--bezel"
        cx="50"
        cy="50"
        r="45"
        stroke="currentColor"
        strokeWidth="1.5"
        vectorEffect="non-scaling-stroke"
      />
      {detailed && (
        <>
          <circle
            className="radar-loader__ring"
            cx="50"
            cy="50"
            r="30"
            stroke="currentColor"
            strokeOpacity="0.28"
            strokeWidth="1"
            vectorEffect="non-scaling-stroke"
          />
          <circle
            className="radar-loader__ring"
            cx="50"
            cy="50"
            r="15"
            stroke="currentColor"
            strokeOpacity="0.28"
            strokeWidth="1"
            vectorEffect="non-scaling-stroke"
          />
          <path
            className="radar-loader__crosshair"
            d="M50 5V95M5 50H95"
            stroke="currentColor"
            strokeOpacity="0.16"
            strokeWidth="1"
            vectorEffect="non-scaling-stroke"
          />
        </>
      )}

      <g className="radar-loader__sweep">
        {/* A 70° sector trailing the leading edge (which points straight up at rest). */}
        <path className="radar-loader__wedge" d="M50 50L50 6A44 44 0 0 0 8.65 34.95Z" fill={`url(#${sweepId})`} />
        <path
          className="radar-loader__beam"
          d="M50 50V6"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
          vectorEffect="non-scaling-stroke"
        />
      </g>

      {detailed &&
        BLIPS.map((blip, i) => (
          <g key={i} className={`radar-loader__blip radar-loader__blip--${i + 1}`}>
            <circle cx={blip.x} cy={blip.y} r="8" fill={`url(#${glowId})`} />
            <circle className="radar-loader__blip-core" cx={blip.x} cy={blip.y} r="2.2" fill="currentColor" />
          </g>
        ))}

      <circle className="radar-loader__hub" cx="50" cy="50" r={detailed ? 3 : 7} fill="currentColor" />
    </svg>
  );

  if (decorative) {
    return (
      <span className={rootClass} aria-hidden="true">
        {svg}
      </span>
    );
  }

  return (
    <span className={rootClass} role="status" aria-live="polite" aria-busy="true">
      {svg}
      <span className={showLabel ? 'radar-loader__label' : 'radar-loader__sr'}>{label}</span>
    </span>
  );
};

interface RadarLoaderBlockProps {
  /** page: 60vh (route fallbacks) · section: 160px · none: no reserved height. */
  minHeight?: 'page' | 'section' | 'none';
  label?: string;
  showLabel?: boolean;
  /** Defaults to lg for a page, md otherwise. */
  size?: RadarLoaderSize;
  tone?: RadarLoaderTone;
  className?: string;
}

/** A centred block holding one announcing RadarLoader — for route and section fallbacks. */
export const RadarLoaderBlock: React.FC<RadarLoaderBlockProps> = ({
  minHeight = 'section',
  label,
  showLabel = false,
  size,
  tone,
  className,
}) => (
  <div className={['radar-loader-block', `radar-loader-block--${minHeight}`, className].filter(Boolean).join(' ')}>
    <RadarLoader size={size ?? (minHeight === 'page' ? 'lg' : 'md')} tone={tone} label={label} showLabel={showLabel} />
  </div>
);

export default RadarLoader;
