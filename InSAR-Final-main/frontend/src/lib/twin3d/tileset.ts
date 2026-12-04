/**
 * OGC 3D Tiles 1.1 tileset traversal for the building tiles: which tiles to draw for a camera.
 *
 *   - bounding volumes are regions; a tile whose region is outside the view box is skipped with its subtree;
 *   - a tile is refined when its screen-space error (geometricError projected at the camera's distance) exceeds
 *     the budget. REPLACE (format /3): its children take its place, so only the tiles that are shown are fetched —
 *     never their ancestors. ADD (older outputs): the tile's content is drawn and its children as well;
 *   - transforms compose down the tree (a tile stores its frame relative to its parent);
 *   - a tile whose content is another tileset JSON (the root points at one tileset per county) is expanded when it
 *     is first needed.
 */
import { IDENTITY, distanceToRegion, multiply, regionIntersects, regionIntersectsPolygon } from "./geodesy";

export interface TileNode {
  id: string;
  region: number[];
  geometricError: number;
  contentUrl: string | null;      // a GLB tile
  externalUrl: string | null;     // another tileset JSON
  transform: readonly number[];   // absolute: tile frame -> ECEF
  children: TileNode[];
  external: TileNode | null;      // the root of the expanded external tileset
  /** How the tile is refined (3D Tiles; inherited from the parent): REPLACE — its children take its place — or
   *  ADD — its children are drawn as well. */
  refine: "ADD" | "REPLACE";
  /** The tile above (through external tilesets too); null at the root. */
  parent: TileNode | null;
}

export class TilesetError extends Error {
  constructor(message: string) { super(message); this.name = "TilesetError"; }
}

function resolve(base: string, uri: string): string {
  if (!uri || uri.startsWith("/") || uri.includes("://") || uri.split("/").includes("..")) throw new TilesetError(`unsafe content uri ${uri}`);
  return base.replace(/[^/]*$/, "") + uri;
}

/** Build the runtime tree of one tileset JSON fetched from `url`; `parent` is the frame it hangs under. */
export function buildTree(doc: unknown, url: string, parent: readonly number[] = IDENTITY, prefix = "", inherited: "ADD" | "REPLACE" = "REPLACE",
                          above: TileNode | null = null): TileNode {
  const d = doc as { asset?: { version?: string }; root?: unknown };
  if (!d || !d.asset || d.asset.version !== "1.1" || !d.root) throw new TilesetError("not a 3D Tiles 1.1 tileset");
  let seq = 0;
  const make = (t: any, frame: readonly number[], parentRefine: "ADD" | "REPLACE", up: TileNode | null): TileNode => {
    const region = t?.boundingVolume?.region;
    if (!Array.isArray(region) || region.length !== 6 || typeof t.geometricError !== "number") throw new TilesetError("a tile has no region or geometric error");
    const abs = Array.isArray(t.transform) && t.transform.length === 16 ? multiply(frame, t.transform) : frame;
    const uri: string | undefined = t.content?.uri;
    const target = uri ? resolve(url, uri) : null;
    const isJson = !!target && /\.json$/i.test(target);
    const node: TileNode = {
      id: `${prefix}${seq++}:${uri ?? ""}`, region, geometricError: t.geometricError, transform: abs,
      contentUrl: target && !isJson ? target : null, externalUrl: isJson ? target : null, children: [], external: null,
      refine: t.refine === "ADD" || t.refine === "REPLACE" ? t.refine : parentRefine, parent: up,
    };
    node.children = (t.children ?? []).map((c: unknown) => make(c, abs, node.refine, node));
    return node;
  };
  return make(d.root, parent, inherited, above);
}

export interface Camera {
  lon: number; lat: number;                     // camera position, degrees
  /** Camera height in the tiles' height reference, metres. Before the map exists it is not known: give
   *  `aboveGround` instead and the stream estimates the ground from the tiles it knows (tileStream.ts). */
  height: number;
  aboveGround?: number;
  viewportHeight: number;                       // CSS pixels
  fovy: number;                                 // vertical field of view, radians
  box: readonly number[] | null;                // visible ground box [w, s, e, n] in degrees, or null = everything
  /** The ground the camera really sees: a convex polygon of [lon, lat] (the view's four corners on the ground).
   *  Tiles outside it are not drawn even when they are inside `box` — at a pitched camera the box of that
   *  trapezoid is about twice its area. Optional: without it only `box` culls. */
  footprint?: readonly (readonly [number, number])[] | null;
}

export interface Selection { draw: TileNode[]; expand: TileNode[] }

/** Screen-space error in pixels of a tile's geometric error seen from the camera. */
export function screenSpaceError(node: TileNode, cam: Camera): number {
  if (node.geometricError <= 0) return 0;
  const d = distanceToRegion(cam.lon, cam.lat, cam.height, node.region);
  if (d <= 0) return Infinity;
  return (node.geometricError * cam.viewportHeight) / (2 * d * Math.tan(cam.fovy / 2));
}

/** Tiles to draw (nearest first) and external tilesets that must be fetched before the traversal can go on. */
export function selectTiles(root: TileNode, cam: Camera, maxError = 16, maxTiles = 400): Selection {
  const draw: { node: TileNode; d: number }[] = [];
  const expand: TileNode[] = [];
  const visit = (node: TileNode) => {
    if (cam.box && !regionIntersects(node.region, cam.box)) return;
    if (cam.footprint && cam.footprint.length >= 3 && !regionIntersectsPolygon(node.region, cam.footprint)) return;
    if (node.externalUrl) {
      if (node.external) visit(node.external);
      else expand.push(node);
      return;
    }
    const refined = node.children.length > 0 && screenSpaceError(node, cam) > maxError;
    // REPLACE: the children take the tile's place — its own content is neither drawn nor fetched. ADD: both.
    if (node.contentUrl && (!refined || node.refine === "ADD")) draw.push({ node, d: distanceToRegion(cam.lon, cam.lat, cam.height, node.region) });
    if (refined) for (const c of node.children) visit(c);
  };
  visit(root);
  draw.sort((a, b) => a.d - b.d);
  return { draw: draw.slice(0, maxTiles).map((x) => x.node), expand };
}

/** The deepest known tile whose region contains a point: used to estimate the ground height under a camera before
 *  the map (and its terrain) exists. */
export function deepestContaining(root: TileNode, lon: number, lat: number): TileNode | null {
  const inside = (n: TileNode) => regionIntersects(n.region, [lon, lat, lon, lat]);
  if (!inside(root)) return null;
  let node = root;
  for (;;) {
    const next = (node.external ? [node.external] : node.children).find(inside);
    if (!next) return node;
    node = next;
  }
}

