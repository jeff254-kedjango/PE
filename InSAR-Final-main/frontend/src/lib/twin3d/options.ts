/**
 * How the 3D view fetches and draws — always everything below, except in a bench build.
 *
 * The test / benchmark hooks (window.__twin3dE2E) exist in a development build, and in a production build made with
 * VITE_TWIN_E2E_HOOKS=1 — the "bench build" the performance campaign measures (05 P-07: the bundle as shipped, plus
 * only the hooks). A normal production build has neither, and none of these switches.
 *
 * In a bench build the campaign can switch single measures of 14 §14 off BEFORE the page's scripts run
 * (`window.__twin3dOptions = { worker: false, … }`), so that the path before a change and the path after it are
 * measured by the same build, on the same machine, in the same hour — the only comparison that says anything on a
 * rig whose speed is not constant (14 §12.6).
 */
export const E2E_HOOKS = import.meta.env.DEV || import.meta.env.VITE_TWIN_E2E_HOOKS === "1";

export interface Twin3DOptions {
  /** the tile stream runs in a worker, and the map is set up without waiting for it (streamProtocol.ts) */
  worker: boolean;
  /** tiles are asked for in their wire form (wire.ts) */
  wireForm: boolean;
  /** the root tileset is taken from the scene description instead of being fetched */
  inlineRoot: boolean;
  /** the terrain mesh is fitted to the elevation data (terrainMesh.ts) */
  fitTerrainMesh: boolean;
}

const SHIPPED: Twin3DOptions = { worker: true, wireForm: true, inlineRoot: true, fitTerrainMesh: true };

export function twin3dOptions(): Twin3DOptions {
  if (!E2E_HOOKS || typeof window === "undefined") return SHIPPED;
  const given = (window as unknown as { __twin3dOptions?: Partial<Twin3DOptions> }).__twin3dOptions;
  return given && typeof given === "object" ? { ...SHIPPED, ...given } : SHIPPED;
}
