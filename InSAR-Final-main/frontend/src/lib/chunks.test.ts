import { describe, expect, it } from "vitest";
import { packageOf, vendorChunk } from "./chunks";

const nm = (p: string) => `/home/u/app/node_modules/${p}`;

describe("which file of the build a module goes into (vite.config.ts manualChunks)", () => {
  it("names the package of a module id, scoped or not, on any path separator; the application's own modules have none", () => {
    expect(packageOf(nm("maplibre-gl/dist/maplibre-gl.js"))).toBe("maplibre-gl");
    expect(packageOf(nm("@deck.gl/core/dist/index.js"))).toBe("@deck.gl/core");
    expect(packageOf("C:\\app\\node_modules\\@luma.gl\\webgl\\dist\\index.js")).toBe("@luma.gl/webgl");
    expect(packageOf(nm("a/node_modules/react/index.js"))).toBe("react");            // a nested copy: the innermost package
    expect(packageOf("/home/u/app/src/components/RiskMap.tsx")).toBeNull();
  });

  it("puts each map library into a file of its own, away from the entry", () => {
    expect(vendorChunk(nm("maplibre-gl/dist/maplibre-gl.js"))).toBe("maplibre");
    for (const p of ["@deck.gl/core/dist/index.js", "@deck.gl/layers/dist/index.js", "@deck.gl/mapbox/dist/index.js", "@math.gl/web-mercator/dist/index.js",
                     "@math.gl/polygon/dist/index.js", "@loaders.gl/core/dist/index.js", "mjolnir.js/dist/index.js", "gl-matrix/esm/mat4.js", "earcut/src/earcut.js"]) {
      expect(vendorChunk(nm(p)), p).toBe("deck");
    }
    // luma.gl with what it imports itself: deck -> luma only, never back (no cycle between the two files)
    for (const p of ["@luma.gl/core/dist/index.js", "@luma.gl/webgl/dist/index.js", "@luma.gl/engine/dist/index.js", "@luma.gl/shadertools/dist/index.js",
                     "@probe.gl/log/dist/index.js", "@probe.gl/env/dist/index.js", "@probe.gl/stats/dist/index.js", "@math.gl/core/dist/index.js", "@math.gl/types/dist/index.js"]) {
      expect(vendorChunk(nm(p)), p).toBe("luma");
    }
  });

  it("keeps React and the bundler's shared helpers out of the map libraries' files", () => {
    for (const p of ["react/index.js", "react/jsx-runtime.js", "react-dom/client.js", "scheduler/index.js"]) expect(vendorChunk(nm(p)), p).toBe("react");
    expect(vendorChunk("\0commonjsHelpers.js")).toBe("react");
    expect(vendorChunk("\0vite/preload-helper.js")).toBe("react");
  });

  it("leaves the application's modules and every other package to the bundler", () => {
    expect(vendorChunk("/home/u/app/src/App.tsx")).toBeUndefined();
    expect(vendorChunk("/home/u/app/src/lib/twin3d/stream.worker.ts")).toBeUndefined();
    expect(vendorChunk(nm("pmtiles/dist/index.js"))).toBeUndefined();               // used by the risk map only: goes with it
    expect(vendorChunk("\0some-other-virtual-module")).toBeUndefined();
  });
});
