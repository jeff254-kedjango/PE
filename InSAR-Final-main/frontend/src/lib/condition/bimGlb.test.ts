/** Decoding of an owner BIM product and the data of its in-panel wireframe drawing. SYNTHETIC inputs only. */
import { describe, expect, it } from "vitest";
import { parseTile } from "../twin3d/glb";
import { BIM_ORIGIN, bimTileset, boxShellGlb, realBimProduct, slabInteriorGlb } from "../../test-utils/conditionFixtures";
import { BimFormatError, parseBimGlb, previewPaths, readBimTileset, wireframe } from "./bimGlb";

describe("BIM GLB decoder (hand-built GLB in the layout of PE/twin/bim/product.py)", () => {
  it("reads the mesh and the element table of a shell file", () => {
    const m = parseBimGlb(boxShellGlb(), "shell");
    expect(m.elementClass).toBe("shell");
    expect(m.positions.length).toBe(24);
    expect(m.indices.length).toBe(36);
    expect(m.count).toBe(1);
    expect(Array.from(m.elementIndex)).toEqual([0]);
    expect(m.ifcType).toEqual(["IFCWALL"]);
    expect(Array.from(m.storeyIndex)).toEqual([0]);
    expect(m.extras.format).toBe("pe-bim-ifc-tileset/1");
  });

  it("the M6 building-tile reader refuses a BIM file (why this decoder exists), and this one refuses other formats", () => {
    // the file the real converter wrote: the M6 reader gets as far as the format and stops there
    expect(() => parseTile(realBimProduct()!.shell)).toThrow(/tile format pe-bim-ifc-tileset\/1 is not pe-m6-lod1-tileset\/4/);
    expect(() => parseBimGlb(boxShellGlb({ format: "pe-m6-lod1-tileset/4" }), "shell")).toThrow(BimFormatError);
  });

  it("refuses a file of the other class, a truncated file, a foreign property table and a non-GLB", () => {
    expect(() => parseBimGlb(slabInteriorGlb(), "shell")).toThrow(/class interior, not shell/);
    expect(() => parseBimGlb(boxShellGlb({ extrasClass: "shell" }).slice(0, 200), "shell")).toThrow(BimFormatError);
    expect(() => parseBimGlb(boxShellGlb({ dropProperty: "storey_index" }), "shell")).toThrow(/not the BIM element table/);
    expect(() => parseBimGlb(new TextEncoder().encode("{\"error\":\"not a model\"}  padding padding").buffer as ArrayBuffer, "shell")).toThrow(/not a glTF/);
  });
});

describe("BIM tileset", () => {
  it("reads the frame, its origin and the files it references", () => {
    const t = readBimTileset(bimTileset());
    expect(t.files).toEqual({ shell: "shell.glb", interior: "interior.glb" });
    expect(t.origin[0]).toBeCloseTo(BIM_ORIGIN.lon, 6);
    expect(t.origin[1]).toBeCloseTo(BIM_ORIGIN.lat, 6);
    expect(t.origin[2]).toBeCloseTo(BIM_ORIGIN.h, 2);
    expect(t.heightReference).toBe("ifc_declared_unverified");
    expect(readBimTileset(bimTileset(["shell.glb"])).files).toEqual({ shell: "shell.glb" });
  });

  it("refuses another format, a tileset without the shell, and content it does not know", () => {
    expect(() => readBimTileset(bimTileset(undefined, { format: "pe-m6-lod1-tileset/4" }))).toThrow(BimFormatError);
    expect(() => readBimTileset(bimTileset(["interior.glb"]))).toThrow(/shell\.glb/);
    expect(() => readBimTileset(bimTileset(["shell.glb", "other.glb"]))).toThrow(/unexpected content/);
    expect(() => readBimTileset(bimTileset(["shell.glb", "../x.glb"]))).toThrow(BimFormatError);
  });
});

describe("wireframe and drawing data", () => {
  const shell = wireframe(parseBimGlb(boxShellGlb(), "shell"));
  const interior = wireframe(parseBimGlb(slabInteriorGlb(), "interior"));

  it("keeps the 12 edges of a box and drops the diagonals of its flat faces", () => {
    expect(shell.edges).toBe(12);
    expect(shell.triangles).toBe(12);
    expect(shell.omitted).toBe(0);
    expect(interior.edges).toBe(4);
    // east / north / up metres: the box spans 0..10, 0..8, 0..6 (glTF z = -north is turned back)
    const s = Array.from(shell.segments);
    const axis = (k: number) => s.filter((_, i) => i % 3 === k);
    expect([Math.min(...axis(0)), Math.max(...axis(0))]).toEqual([0, 10]);
    expect([Math.min(...axis(1)), Math.max(...axis(1))]).toEqual([0, 8]);
    expect([Math.min(...axis(2)), Math.max(...axis(2))]).toEqual([0, 6]);
  });

  it("says how many edges it left out when the model is larger than the drawing", () => {
    const w = wireframe(parseBimGlb(boxShellGlb(), "shell"), 5);
    expect(w.edges).toBe(5);
    expect(w.omitted).toBe(7);
  });

  it("projects both classes into one fitted view; hiding the interior does not rescale the shell", () => {
    const both = previewPaths([shell, interior], { azimuthDeg: 30 });
    expect(both.paths.map((p) => p.elementClass)).toEqual(["shell", "interior"]);
    expect(both.extent).toEqual([10, 8, 6]);
    expect(both.paths[0].d.match(/M/g)).toHaveLength(12);
    expect(both.paths[1].d.match(/M/g)).toHaveLength(4);
    for (const p of both.paths) {
      const nums = p.d.match(/-?\d+(\.\d+)?/g)!.map(Number);
      nums.forEach((v, i) => { expect(v).toBeGreaterThanOrEqual(0); expect(v).toBeLessThanOrEqual(i % 2 === 0 ? both.width : both.height); });
    }
    const shellOnly = previewPaths([shell], { azimuthDeg: 30, fit: [shell, interior] });
    expect(shellOnly.paths).toHaveLength(1);
    expect(shellOnly.paths[0].d).toBe(both.paths[0].d);
    // seen from above (elevation 90°) and unturned, the drawing is the plan: 10 wide, 8 deep
    const plan = previewPaths([shell], { azimuthDeg: 0, elevationDeg: 90, width: 120, height: 100, pad: 10 });
    expect(plan.scale).toBeCloseTo(0.1, 6);
    expect(previewPaths([]).paths).toEqual([]);
  });
});

describe("a product written by the real converter (PE.twin.bim) from its SYNTHETIC IFC fixture", () => {
  it("is read by the tileset reader and the GLB decoder, and its wireframe is drawn", () => {
    const p = realBimProduct();
    if (!p) throw new Error("src/test-utils/fixtures/m12-bim is missing: this test does not skip");
    const tileset = readBimTileset(JSON.parse(new TextDecoder().decode(new Uint8Array(p.tileset))));
    expect(tileset.files.shell).toBe("shell.glb");
    expect(tileset.origin[0]).toBeCloseTo(p.info.anchor.lon, 5);
    expect(tileset.origin[1]).toBeCloseTo(p.info.anchor.lat, 5);
    const shell = parseBimGlb(p.shell, "shell");
    expect(shell.count).toBe(p.info.by_file["shell.glb"].features);
    expect(shell.positions.length / 3).toBe(p.info.by_file["shell.glb"].vertices);
    expect(shell.indices.length / 3).toBe(p.info.by_file["shell.glb"].triangles);
    const wires = [wireframe(shell)];
    if (p.interior) {
      expect(tileset.files.interior).toBe("interior.glb");
      const interior = parseBimGlb(p.interior, "interior");
      expect(interior.count).toBe(p.info.by_file["interior.glb"].features);
      expect(interior.indices.length / 3).toBe(p.info.by_file["interior.glb"].triangles);
      wires.push(wireframe(interior));
    }
    const drawing = previewPaths(wires);
    expect(drawing.paths).toHaveLength(wires.length);
    expect(wires[0].edges).toBeGreaterThan(0);
    // the fixture building is a 10 m × 8 m footprint, two storeys of 3 m, with a roof on top
    expect(drawing.extent[0]).toBeGreaterThan(7);
    expect(drawing.extent[0]).toBeLessThan(14);
    expect(drawing.extent[2]).toBeGreaterThanOrEqual(6);
  });
});
