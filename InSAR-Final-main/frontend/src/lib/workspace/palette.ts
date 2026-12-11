/**
 * Colours of the city map, in one place: the map style (mapStyle.ts) and the legends (layers.ts) read the same
 * values, so a legend swatch can never drift from what is drawn.
 *
 * Families:
 *   water        one sky-blue / cyan family; the KIND of water feature is told apart by form (fill, solid line, thin
 *                line, dashed line, hatched fill, point), not by hue
 *   vegetation   greens; tree cover is the darkest, managed green space lighter, scrub and farmland yellower
 *   roads        light ribbons with a darker casing; hierarchy by width and warmth
 *   data         the InSAR ramps (insarPaint.ts) are NOT here: map furniture never uses red / amber / green-as-safe
 */
export type Theme = "natural" | "dark";

export interface Palette {
  land: string; residential: string; developed: string; institutional: string; sand: string;
  greenSpace: string; treeCover: string; treeCoverEdge: string; scrub: string; farmland: string; protectedEdge: string;
  water: string; waterEdge: string; river: string; stream: string; canal: string; wetland: string; wetlandEdge: string; waterPoint: string;
  roadCasing: string; roadMinor: string; roadMajor: string; roadHighway: string; roadHighwayCasing: string; path: string; rail: string;
  footprint: string; footprintEdge: string; boundary: string;
  label: string; labelHalo: string; waterLabel: string;
  hillShadow: string; hillHighlight: string; hillAccent: string;
  tree: string; treeEdge: string;
}

export const PALETTE: Record<Theme, Palette> = {
  natural: {
    land: "#ece7dc", residential: "#e7e1d4", developed: "#e1dbd2", institutional: "#ebe3cf", sand: "#f1e6c2",
    greenSpace: "#cfe4b2", treeCover: "#9fca86", treeCoverEdge: "#7fb169", scrub: "#d6dfb0", farmland: "#e9e3bf", protectedEdge: "#5f9a55",
    water: "#8ed2f3", waterEdge: "#5fb7e3", river: "#3fa9e0", stream: "#5cbcec", canal: "#2b97d1", wetland: "#bfe5ea", wetlandEdge: "#4fb3c9", waterPoint: "#0891b2",
    roadCasing: "#b8b0a0", roadMinor: "#ffffff", roadMajor: "#fde9a6", roadHighway: "#f8bf73", roadHighwayCasing: "#c58a3c", path: "#a39a88", rail: "#8b8b8b",
    footprint: "#d9d2c6", footprintEdge: "#b9b0a1", boundary: "#9a8fa8",
    label: "#39404a", labelHalo: "rgba(255,255,255,0.85)", waterLabel: "#1f6f9c",
    hillShadow: "#4b3f31", hillHighlight: "#ffffff", hillAccent: "#6a5a45",
    tree: "#3f8f4a", treeEdge: "#ffffff",
  },
  dark: {
    land: "#10161d", residential: "#131a23", developed: "#161d27", institutional: "#171d24", sand: "#22201a",
    greenSpace: "#173021", treeCover: "#1d4a2c", treeCoverEdge: "#2a6a3d", scrub: "#1e2f1f", farmland: "#20261a", protectedEdge: "#3f8f4a",
    water: "#0f4a6c", waterEdge: "#1b6f9c", river: "#38bdf8", stream: "#38bdf8", canal: "#22a5e0", wetland: "#12343c", wetlandEdge: "#2aa3b8", waterPoint: "#22d3ee",
    roadCasing: "#070a0f", roadMinor: "#3d4a5a", roadMajor: "#5a6b80", roadHighway: "#9a875a", roadHighwayCasing: "#070a0f", path: "#35404d", rail: "#566170",
    footprint: "#1d2633", footprintEdge: "#2c3847", boundary: "#3a4756",
    label: "#c3d0e0", labelHalo: "rgba(7,10,15,0.9)", waterLabel: "#7dd3fc",
    hillShadow: "#03060a", hillHighlight: "#3d4d61", hillAccent: "#18222e",
    tree: "#4ade80", treeEdge: "#0b0f14",
  },
};

/** Elevation tint (hypsometric): metres of the terrain's own vertical datum -> colour. One ramp for both themes.
 *  The stops are closest where the three cities are (the coast at 0–150 m; the plateau and the rift at 1,400–2,700 m),
 *  so that the relief WITHIN a city reads as colour, not only the difference between cities. It stays in soft greens
 *  up to the plateau and turns khaki and brown on the high ground: a height scale, NOT land cover — the colours say
 *  nothing about vegetation, and the legend says so. */
export const ELEVATION_STOPS: readonly (readonly [metres: number, colour: string])[] = [
  [-20, "#3f8f6b"], [20, "#63aa6b"], [80, "#8fc47a"], [200, "#b4d789"], [700, "#d2e39f"], [1300, "#dde8b6"],
  [1500, "#cfe0a6"], [1650, "#bcd495"], [1800, "#b6c98c"], [1950, "#c3c48a"], [2150, "#ccb786"], [2400, "#bd9e78"],
  [2800, "#a48977"], [3300, "#b8ada7"], [3800, "#f1edea"],
];

/** The two colours a twin building is drawn in, and its selection colour (RGB 0–255). */
export const BUILDING_RGB: Record<Theme, { unknown: [number, number, number]; stated: [number, number, number] }> = {
  natural: { unknown: [226, 221, 212], stated: [216, 176, 122] },
  dark: { unknown: [120, 134, 150], stated: [214, 170, 96] },
};
export const SELECTED_RGB: [number, number, number] = [34, 211, 238];

export const rgbCss = (c: readonly [number, number, number]) => `rgb(${c[0]},${c[1]},${c[2]})`;
