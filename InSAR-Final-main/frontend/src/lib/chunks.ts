/**
 * Which file of the production build a third-party module goes into (vite.config.ts `manualChunks`; 14 §15).
 *
 * The map libraries are the bulk of the client (≈ 85 % of its code) and none of them is needed before a view draws
 * a map. Each is a chunk of its own, loaded with the view that draws: the entry stays the application's shell, so
 * the 3D view asks for its scene description and starts its tile-stream worker while they are still on their way.
 * They are several files rather than one so that they come over parallel connections: on a lossy link (the LC
 * profile: 1 % loss, 100 ms RTT) a single connection carries a fraction of the link's rate.
 *
 * React, used by every view, is a chunk of its own as well, loaded beside the entry. Everything else (the
 * application's own modules, the other packages) is left to the bundler: shared by every view, it stays in the entry;
 * used by one view, it goes with that view.
 */
const GROUPS: ReadonlyArray<readonly [chunk: string, packages: RegExp]> = [
  ["react", /^(react|react-dom|scheduler)$/],
  ["maplibre", /^maplibre-gl$/],
  // luma.gl (deck.gl's WebGL layer) with the packages it imports itself, so that deck → luma is one-way (no cycle
  // between the two files)
  ["luma", /^(@luma\.gl\/.+|@probe\.gl\/.+|@math\.gl\/(core|types))$/],
  ["deck", /^(@deck\.gl\/.+|@math\.gl\/.+|@loaders\.gl\/.+|mjolnir\.js|gl-matrix|earcut)$/],
];

/** The package a module id belongs to (`@scope/name` or `name`), or null for the application's own modules. */
export function packageOf(id: string): string | null {
  const at = id.replace(/\\/g, "/").lastIndexOf("/node_modules/");
  if (at < 0) return null;
  const parts = id.replace(/\\/g, "/").slice(at + "/node_modules/".length).split("/");
  return parts[0].startsWith("@") ? `${parts[0]}/${parts[1]}` : parts[0];
}

/** The bundler's own helpers that every chunk may use (CommonJS interop, the preloading of a dynamic import's
 *  dependencies). Left to the bundler, they are put into the first manual chunk that uses them — and then the entry
 *  imports MapLibre's file for a three-line helper, which is exactly what this split is to prevent. */
const RUNTIME = /^\0(commonjsHelpers\.js|vite\/preload-helper(\.js)?)$/;

/** `manualChunks`: the chunk a module goes into, or undefined to leave it to the bundler. React and the helpers are
 *  a chunk of their own beside the entry (index.html preloads it with the entry: two files in parallel). */
export function vendorChunk(id: string): string | undefined {
  if (RUNTIME.test(id)) return "react";
  const pkg = packageOf(id);
  if (!pkg) return undefined;
  for (const [chunk, packages] of GROUPS) if (packages.test(pkg)) return chunk;
  return undefined;
}
