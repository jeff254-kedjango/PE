import { describe, expect, it } from "vitest";
import { TilesetError, buildTree, deepestContaining, screenSpaceError, selectTiles, type Camera } from "./tileset";
import { TILE_INFO, countyTileset, countyWithSubtree, rootTileset } from "../../test-utils/twin3dFixtures";

const camera = (over: Partial<Camera> = {}): Camera => ({ lon: 36.81, lat: -1.3, height: 2600, viewportHeight: 768, fovy: 0.6435, box: null, ...over });

describe("3D Tiles traversal", () => {
  it("builds the tree with URLs resolved against the tileset and transforms composed down the tree", () => {
    const root = buildTree(countyTileset(), "/twin-api/v1/3d/tiles/nairobi/tileset.json");
    expect(root.contentUrl).toBe("/twin-api/v1/3d/tiles/nairobi/tiles/r.glb");
    expect(root.transform).toEqual(TILE_INFO.transform);
    expect(root.children).toHaveLength(4);
    const c2 = root.children[2];
    expect(c2.contentUrl).toBe("/twin-api/v1/3d/tiles/nairobi/tiles/r2.glb");
    // the child stores its frame relative to its parent: 200 m along the parent's east axis
    const t = TILE_INFO.transform;
    expect(c2.transform[12]).toBeCloseTo(t[12] + 200 * t[0], 6);
    expect(c2.transform[13]).toBeCloseTo(t[13] + 200 * t[1], 6);
    expect(c2.transform.slice(0, 12)).toEqual(t.slice(0, 12));
    expect(new Set([root.id, ...root.children.map((c) => c.id)]).size).toBe(5);
  });

  it("refuses what is not a 3D Tiles 1.1 tileset, and content addresses that leave the tileset", () => {
    expect(() => buildTree({ asset: { version: "1.0" }, root: {} }, "/t.json")).toThrow(TilesetError);
    expect(() => buildTree({}, "/t.json")).toThrow(TilesetError);
    const bad = (uri: string) => { const d = countyTileset(); d.root.content.uri = uri; return d; };
    for (const uri of ["../secret.glb", "/etc/passwd", "https://elsewhere.example/r.glb", "tiles/../../x.glb"]) {
      expect(() => buildTree(bad(uri), "/twin-api/v1/3d/tiles/nairobi/tileset.json"), uri).toThrow(TilesetError);
    }
    const noRegion = countyTileset() as { root: { boundingVolume: unknown } };
    noRegion.root.boundingVolume = { box: [] };
    expect(() => buildTree(noRegion, "/t.json")).toThrow(TilesetError);
  });

  it("refines additively: far away only the parent is drawn, close up the parent AND its children", () => {
    const root = buildTree(countyTileset(), "/t/nairobi/tileset.json");
    const far = selectTiles(root, camera({ height: 60000 }));
    expect(far.draw.map((n) => n.contentUrl)).toEqual(["/t/nairobi/tiles/r.glb"]);
    const near = selectTiles(root, camera({ height: 2600 }));
    expect(near.draw.map((n) => n.contentUrl).sort()).toEqual(["r", "r0", "r1", "r2", "r3"].map((p) => `/t/nairobi/tiles/${p}.glb`));
    expect(near.draw[0].contentUrl).toBe("/t/nairobi/tiles/r.glb");              // nearest first (the camera is inside the root)
    // the error budget decides: a huge budget never refines, a tiny one always does
    expect(selectTiles(root, camera({ height: 2600 }), 1e9).draw).toHaveLength(1);
    expect(selectTiles(root, camera({ height: 60000 }), 0.001).draw).toHaveLength(5);
    expect(selectTiles(root, camera({ height: 2600 }), 16, 2).draw).toHaveLength(2);
  });

  // format /3: a tile's children take its place. Close up, the parent is neither drawn nor asked for.
  it("refines by replacement: far away only the parent is drawn, close up ONLY its children", () => {
    const root = buildTree(countyTileset(TILE_INFO.transform, "REPLACE"), "/t/nairobi/tileset.json");
    expect(root.refine).toBe("REPLACE");
    expect(root.children.every((c) => c.refine === "REPLACE")).toBe(true);        // inherited down the tree
    expect(selectTiles(root, camera({ height: 60000 })).draw.map((n) => n.contentUrl)).toEqual(["/t/nairobi/tiles/r.glb"]);
    const near = selectTiles(root, camera({ height: 2600 }));
    expect(near.draw.map((n) => n.contentUrl).sort()).toEqual(["r0", "r1", "r2", "r3"].map((p) => `/t/nairobi/tiles/${p}.glb`));
    // part of the tile in view: only the children in view, never the parent
    expect(selectTiles(root, camera({ box: [36.8, -1.31, 36.805, -1.305] })).draw.map((n) => n.contentUrl)).toEqual(["/t/nairobi/tiles/r0.glb"]);
    // a tileset that states no refinement at all is read as REPLACE below a REPLACE parent, and ADD stays ADD
    const silent = countyTileset(TILE_INFO.transform, "REPLACE") as any;
    delete silent.root.refine;
    expect(buildTree(silent, "/t.json", undefined, "", "ADD").refine).toBe("ADD");
    expect(buildTree(silent, "/t.json").refine).toBe("REPLACE");
  });

  it("continues into a subtree tileset stored beside the county tileset, in the parent's frame", () => {
    const { county, subtree } = countyWithSubtree();
    const root = buildTree(county, "/t/nairobi/tileset.json");
    const stub = root.children[0];
    expect(stub.externalUrl).toBe("/t/nairobi/subtree-r0.json");
    expect(stub.contentUrl).toBeNull();
    const cam = camera({ lon: 36.8025, lat: -1.3075, height: 1800, box: [36.8, -1.31, 36.8049, -1.3051] });
    const first = selectTiles(root, cam);
    expect(first.expand).toEqual([stub]);                                         // asked for only because it is in view
    expect(first.draw).toEqual([]);
    expect(selectTiles(root, camera({ box: [36.811, -1.299, 36.819, -1.291] })).expand).toEqual([]);
    stub.external = buildTree(subtree, stub.externalUrl as string, root.transform, stub.id + "/", stub.refine);
    const second = selectTiles(root, cam);
    expect(second.expand).toEqual([]);
    expect(second.draw.map((n) => n.contentUrl)).toEqual(["/t/nairobi/tiles/r00.glb"]);      // tile addresses resolve beside the subtree file
    expect(stub.external.transform[12]).toBeCloseTo(root.transform[12], 6);       // child transform 100 * 0 = the parent's frame
    // the ground under a point: the deepest tile known there, through the subtree file
    expect(deepestContaining(root, 36.8025, -1.3075)?.contentUrl).toBe("/t/nairobi/tiles/r00.glb");
    expect(deepestContaining(root, 36.815, -1.295)?.contentUrl).toBe("/t/nairobi/tiles/r3.glb");
    expect(deepestContaining(root, 10, 10)).toBeNull();
  });

  it("skips tiles outside the visible box together with their subtree", () => {
    const root = buildTree(countyTileset(), "/t/nairobi/tileset.json");
    const west = selectTiles(root, camera({ box: [36.8, -1.31, 36.805, -1.305] }));
    expect(west.draw.map((n) => n.contentUrl).sort()).toEqual(["/t/nairobi/tiles/r.glb", "/t/nairobi/tiles/r0.glb"]);
    expect(selectTiles(root, camera({ box: [10, 10, 11, 11] })).draw).toEqual([]);
  });

  it("skips tiles the camera does not see even though they lie in the box around its view", () => {
    const root = buildTree(countyTileset(), "/t/nairobi/tileset.json");
    const box = [36.8, -1.31, 36.82, -1.29];
    // a thin wedge along the south edge: of the four children only the two southern ones (r0, r1) are seen
    const wedge: [number, number][] = [[36.8, -1.31], [36.82, -1.31], [36.82, -1.3005], [36.8, -1.3085]];
    expect(selectTiles(root, camera({ box })).draw).toHaveLength(5);
    expect(selectTiles(root, camera({ box, footprint: wedge })).draw.map((n) => n.contentUrl).sort())
      .toEqual(["/t/nairobi/tiles/r.glb", "/t/nairobi/tiles/r0.glb", "/t/nairobi/tiles/r1.glb"]);
    expect(selectTiles(root, camera({ box, footprint: null })).draw).toHaveLength(5);          // no footprint: the box alone
  });

  it("computes the screen-space error from the geometric error and the distance", () => {
    const root = buildTree(countyTileset(), "/t/nairobi/tileset.json");
    const cam = camera({ height: 11700 });                                        // 10 km above the region's top
    expect(screenSpaceError(root, cam)).toBeCloseTo((150 * 768) / (2 * 10000 * Math.tan(0.6435 / 2)), 6);
    expect(screenSpaceError(root, camera({ height: 1600 }))).toBe(Infinity);      // inside the region
    expect(screenSpaceError(root.children[0], cam)).toBe(0);                      // a leaf has nothing to refine
  });

  it("asks for an external tileset when it is needed and continues into it once it is there", () => {
    const root = buildTree(rootTileset(), "/t/tileset.json");
    const county = root.children[0];
    expect(county.externalUrl).toBe("/t/nairobi/tileset.json");
    expect(county.contentUrl).toBeNull();
    const first = selectTiles(root, camera());
    expect(first.draw).toEqual([]);
    expect(first.expand).toEqual([county]);
    county.external = buildTree(countyTileset(), county.externalUrl as string, county.transform, county.id + "/");
    const second = selectTiles(root, camera());
    expect(second.expand).toEqual([]);
    expect(second.draw).toHaveLength(5);
    expect(selectTiles(root, camera({ box: [10, 10, 11, 11] })).expand).toEqual([]);   // not in view: not fetched
    // from very far away not even the root is refined: nothing is drawn and nothing is fetched
    const distant = buildTree(rootTileset(), "/t/tileset.json");
    expect(selectTiles(distant, camera({ height: 200000 }))).toEqual({ draw: [], expand: [] });
  });
});
