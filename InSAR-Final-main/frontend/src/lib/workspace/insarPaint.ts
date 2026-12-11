/**
 * How InSAR readings become colours on the map (moved here from the risk map so that the map and its legends share
 * one definition). Display only: nothing here changes a value, a class or a threshold of the InSAR service.
 */

// Color-ramp saturation bounds, tuned to the REAL InSAR value range across all 5
// AOIs (measured from data/demo.duckdb: vertical velocity spans ≈ −9.9..+8.7 mm/yr,
// |east-west drift| ≤ ≈5.4 mm/yr). The old synthetic-era bounds (−25 / ±15) left
// the worst real subsidence at mid-amber and real drift near flat grey — the red /
// colored ends were never reached. These display-only bounds make the on-screen
// spread reflect the data; re-derive if the AOI set changes.
export const VELOCITY_FLOOR_MM_YR = -10; // subsidence ramp: most-red (≈ real min, clips beyond)
export const VELOCITY_CEIL_MM_YR  =  +5; // subsidence ramp: map to green (uplift)
export const EW_VELOCITY_BOUND    = 5;   // drift ramp: ±5 mm/yr saturates (≈ real |drift| max)

// Selection chrome palette. Selection is UI, not data, so it uses the reserved
// chrome colors (white + signal-cyan #22d3ee, the same cyan used by buttons and
// labels) — NEVER the red/amber/green data ramp. A clicked building has its own
// fill recoloured to this glow (white↔cyan pulse, settling to white) directly in
// the per-vertex color buffer — the building itself lights up, no overlay object.
// The reserved white reads clearly even over an already-red (high-risk)
// building: the glow is orthogonal to the data ramp.
export const SELECT_WHITE: [number, number, number] = [255, 255, 255];
export const SELECT_CYAN:  [number, number, number] = [34, 211, 238]; // signal-cyan #22d3ee

// §8.1b pair-radiate "connected" glow. A SECOND transient set, distinct from BOTH the selection
// cyan AND the red/amber/green data ramp AND the amber shop pins — fuchsia is off every one of
// those, so a "we're connected" building can never be misread as a risk level, a selection, or a
// shop marker (the same chrome-is-orthogonal-to-data honesty rule the selection palette follows).
// It breathes on the same (1-cos) curve as selection, then TTL-decays back to the data ramp — no
// "contact ended" bookkeeping, so a closed tab never leaves a stuck glow. dim→bright with the
// pulse amplitude; the buildings glowed are the buyer's OWN (from the POST response) and the shop
// the OTHER party's pin resolves to (from an SSE pulse).
export const CONTACT_DIM:    [number, number, number] = [122, 63, 127];  // #7a3f7f (amp 0)
export const CONTACT_BRIGHT: [number, number, number] = [232, 121, 249]; // #e879f9 fuchsia-400 (amp 1)

// §8.1a shop-pin palette. Deliberately OFF the data ramp (red/amber/green) and off the
// selection cyan, so a shop marker never reads as a risk level or a selection. Amber-tinted
// gold — a neutral "point of interest" that stays legible over the basemap AND over an
// already-coloured (red/green) building. A CONFIRMED shop (its footprint carries a recorded
// structural assessment) gets a brighter ring + a small shield glyph — provenance, NOT a
// safety claim (same honest meaning as the sidebar "Confirmed" shield).
export const SHOP_PIN:           [number, number, number] = [250, 204, 21];  // amber-300 (#facc15)
export const SHOP_PIN_CONFIRMED: [number, number, number] = [253, 224, 71];  // amber-200 (#fde047), brighter

// Click-feedback animation timing. The selected building breathes slowly and
// continuously between white and signal-cyan — one full white→cyan→white cycle
// per period — so a selection stays visibly "live" while inspected. The loop
// only runs while something is selected, and each frame is O(1) (it rewrites
// just the selected building's vertices, not the whole buffer).
export const SELECT_PULSE_PERIOD_MS = 3000;   // one white↔cyan↔white cycle

/** Selection-halo style for a given pulse amplitude (`amp` ∈ [0,1]).
 *  amp drives the attention breath; at amp=0 this is the STEADY halo a
 *  selection settles into — a crisp white inner edge + a soft cyan outer glow.
 *  As amp rises the edges widen, the glow brightens, and the inner edge
 *  crossfades toward cyan, producing the white↔cyan shimmer on click. */
export type HaloStyle = {
  inner: [number, number, number, number];
  outer: [number, number, number, number];
  innerWidth: number;
  outerWidth: number;
};
export function selectHalo(amp: number): HaloStyle {
  const lerp = (a: number, b: number, t: number) => Math.round(a + (b - a) * t);
  return {
    inner: [
      lerp(SELECT_WHITE[0], SELECT_CYAN[0], amp),
      lerp(SELECT_WHITE[1], SELECT_CYAN[1], amp),
      lerp(SELECT_WHITE[2], SELECT_CYAN[2], amp),
      255,
    ],
    outer: [SELECT_CYAN[0], SELECT_CYAN[1], SELECT_CYAN[2], Math.round(130 + 80 * amp)],
    innerWidth: 2 + 4 * amp,
    outerWidth: 5 + 6 * amp,
  };
}

/** §8.1b pair-radiate fill colour for a given pulse amplitude (`amp` ∈ [0,1]): fuchsia
 *  interpolated dim→bright, breathing on the same (1-cos) curve as the selection halo so a
 *  contact glow and a selection glow pulse in phase. Returns rgb only (contact fill is always
 *  fully opaque; alpha is written separately). */
export function contactGlow(amp: number): [number, number, number] {
  const lerp = (a: number, b: number, t: number) => Math.round(a + (b - a) * t);
  return [
    lerp(CONTACT_DIM[0], CONTACT_BRIGHT[0], amp),
    lerp(CONTACT_DIM[1], CONTACT_BRIGHT[1], amp),
    lerp(CONTACT_DIM[2], CONTACT_BRIGHT[2], amp),
  ];
}


/* ===========================================================================
 *  Color ramp
 *  velocity_mm_yr in [-25, +5] → red → amber → green → cyan
 *  Low coherence: desaturated.
 *  Selection no longer touches fill — the clicked building keeps its true color
 *  and is marked by the animated cyan/white halo instead.
 * =========================================================================== */
export function velocityToRGBA(v: number, coh: number): [number, number, number, number] {
  // Unmeasured: NaN must never reach the ramp (it fell through to Math.round(NaN)).
  if (!Number.isFinite(v)) return NO_DATA_RGBA;
  // Clamp + normalize
  let t = (v - VELOCITY_FLOOR_MM_YR) / (VELOCITY_CEIL_MM_YR - VELOCITY_FLOOR_MM_YR);
  if (t < 0) t = 0; else if (t > 1) t = 1;

  // 3-stop ramp:  red (t=0) → amber (t≈0.55) → green (t=1)
  let r: number, g: number, b: number;
  if (t < 0.55) {
    const u = t / 0.55;
    r = 239 + (245 - 239) * u;
    g = 68  + (158 - 68)  * u;
    b = 68  + (11  - 68)  * u;
  } else {
    const u = (t - 0.55) / 0.45;
    r = 245 + (34  - 245) * u;
    g = 158 + (197 - 158) * u;
    b = 11  + (94  - 11)  * u;
  }

  // Desaturate when InSAR coherence is low — "we don't trust this number".
  if (coh < 0.30) {
    const gray = 0.299 * r + 0.587 * g + 0.114 * b;
    const mix = (coh / 0.30); // 0 at low end, 1 at threshold
    r = gray + (r - gray) * mix;
    g = gray + (g - gray) * mix;
    b = gray + (b - gray) * mix;
  }

  return [Math.round(r), Math.round(g), Math.round(b), 220];
}


/* ===========================================================================
 *  Idle risk-rank ramp
 *  rank ∈ [0,1] = composite-risk percentile WITHIN the AOI (1 = worst).
 *      green (rank=0, safest) → amber (rank≈0.5) → red (rank=1, highest risk).
 *  Note the direction is the INTUITIVE one (high risk = red) and therefore
 *  OPPOSITE to velocityToRGBA, whose t is keyed on signed velocity. Same
 *  green/amber/red stops, traversed the other way, plus the shared coherence
 *  desaturation so untrustworthy footprints never shout a confident colour.
 * =========================================================================== */
// "No data": flat, desaturated slate — the same colour driftToRGBA uses for unmeasured
// drift. Deliberately NOT on the green→red ramp, so missing data never reads as safe.
export const NO_DATA_RGBA: [number, number, number, number] = [71, 85, 105, 90];

export function riskRankToRGBA(rank: number, coh: number): [number, number, number, number] {
  if (!Number.isFinite(rank)) return NO_DATA_RGBA;
  let t = rank;
  if (t < 0) t = 0; else if (t > 1) t = 1;

  // Stops: green (t=0) → amber (t≈0.5) → red (t=1).
  let r: number, g: number, b: number;
  if (t < 0.5) {
    const u = t / 0.5;                 // green → amber
    r = 34  + (245 - 34)  * u;
    g = 197 + (158 - 197) * u;
    b = 94  + (11  - 94)  * u;
  } else {
    const u = (t - 0.5) / 0.5;         // amber → red
    r = 245 + (239 - 245) * u;
    g = 158 + (68  - 158) * u;
    b = 11  + (68  - 11)  * u;
  }

  // Desaturate when InSAR coherence is low — "we don't trust this footprint".
  if (coh < 0.30) {
    const gray = 0.299 * r + 0.587 * g + 0.114 * b;
    const mix = coh / 0.30;
    r = gray + (r - gray) * mix;
    g = gray + (g - gray) * mix;
    b = gray + (b - gray) * mix;
  }

  return [Math.round(r), Math.round(g), Math.round(b), 220];
}


/* ===========================================================================
 *  Drift color ramp
 *  ew_velocity_mm_yr in [-EW_VELOCITY_BOUND, +EW_VELOCITY_BOUND]:
 *      strong west = blue, zero = neutral grey, strong east = orange.
 *  Low coherence: desaturated (same as subsidence ramp).
 *  Selection no longer touches fill (see velocityToRGBA).
 * =========================================================================== */
export function driftToRGBA(ew: number, coh: number): [number, number, number, number] {
  // Drift not measured (1-look / ASC-only building: no descending pass to
  // decompose east-west). Paint a flat, desaturated slate — honestly "unknown",
  // not a blue/orange drift reading we don't have. NaN must never reach the ramp
  // math below (it propagates to Math.round(NaN) and paints garbage).
  if (!Number.isFinite(ew)) return NO_DATA_RGBA;   // slate-600 @ low alpha
  // Normalize ew to t in [0, 1] where 0 = -bound (west) and 1 = +bound (east).
  let t = (ew + EW_VELOCITY_BOUND) / (2 * EW_VELOCITY_BOUND);
  if (t < 0) t = 0; else if (t > 1) t = 1;

  // 3-stop diverging ramp: blue (west) → grey (zero) → orange (east).
  // Anchor colors:  #38bdf8 (sky-400) → #64748b (slate-500) → #f97316 (orange-500)
  let r: number, g: number, b: number;
  if (t < 0.5) {
    const u = t / 0.5;
    r =  56 + (100 -  56) * u;
    g = 189 + (116 - 189) * u;
    b = 248 + (139 - 248) * u;
  } else {
    const u = (t - 0.5) / 0.5;
    r = 100 + (249 - 100) * u;
    g = 116 + (115 - 116) * u;
    b = 139 + ( 22 - 139) * u;
  }

  if (coh < 0.30) {
    const gray = 0.299 * r + 0.587 * g + 0.114 * b;
    const mix = coh / 0.30;
    r = gray + (r - gray) * mix;
    g = gray + (g - gray) * mix;
    b = gray + (b - gray) * mix;
  }

  return [Math.round(r), Math.round(g), Math.round(b), 220];
}
