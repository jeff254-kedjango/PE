/**
 * What the scene draws for an InSAR study area — plain data and two callbacks. The hook (useInsarLayers) makes it; the
 * map's chunk (insarDeckLayers.ts) turns it into deck.gl layers. Keeping the two apart keeps the map libraries out of
 * the workspace's first chunk: the twin's scene is asked for, and the tile-stream worker started, without waiting for
 * them (05 P-07; 14 §15).
 */
import type { ShopOnMap } from "../../lib/useShopsOnMap";

/** A shop resolved onto the map: its meta, the bundle row of the building it sits on (so a click reuses the existing
 *  selection glow + panel), and the point to pin at (the footprint's centroid, at roof level). */
export type ShopPin = { shop: ShopOnMap; row: number; position: [number, number, number] };

export interface BlockDatum { polygon: [number, number, number][]; worstVelocity: number; meanRisk: number; maxRisk: number; count: number; confirmed: number }

export interface InsarOverlay {
  /** Buildings, as deck.gl's binary polygon data: per-vertex lon / lat / ground height, rise above it, and colour. */
  count: number;
  startIndices: Int32Array;
  positions: Float32Array;
  elevation: Float32Array;
  fillColor: Uint8Array;
  /** Bumped when the colour buffer / the positions were rewritten in place (the arrays keep their identity). */
  colorVersion: number;
  driftVersion: number;
  buildings: boolean;
  /** null: the layer is switched off. */
  blocks: BlockDatum[] | null;
  watch: { polygon: [number, number, number][] }[] | null;
  /** The reference point (empty when it is switched off or the study area states none). */
  reference: { position: [number, number, number]; note: string }[];
  shops: ShopPin[] | null;
  onSelect: (row: number) => void;
  onShop: (pin: ShopPin) => void;
}
