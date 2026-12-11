/** Leaving the twin's blocks out where a study area draws the same buildings itself. */
import type { TileMesh } from "../twin3d/mesh";
import type { Bbox } from "./cities";

/**
 * The triangles of a tile without the buildings whose centre lies in `box` — or the tile's own index buffer when it
 * has none there. (A study area draws its own footprints: the twin's blocks of the same buildings are left out, so
 * that no building is drawn twice. This is a drawing rule; it resolves nothing and identifies nothing.)
 */
export function indicesOutside(mesh: TileMesh, box: Bbox): Uint32Array {
  if (mesh.bounds[0] > box[2] || mesh.bounds[2] < box[0] || mesh.bounds[1] > box[3] || mesh.bounds[3] < box[1]) return mesh.indices;
  const hidden = new Uint8Array(mesh.count);
  let any = false;
  for (let k = 0; k < mesh.count; k++) {
    const a = mesh.startIndices[k], b = mesh.startIndices[k + 1];
    if (b <= a) continue;
    let lon = 0, lat = 0;
    for (let i = a; i < b; i++) { lon += mesh.positions[i * 3]; lat += mesh.positions[i * 3 + 1]; }
    lon /= b - a; lat /= b - a;
    if (box[0] <= lon && lon <= box[2] && box[1] <= lat && lat <= box[3]) { hidden[k] = 1; any = true; }
  }
  if (!any) return mesh.indices;
  const out = new Uint32Array(mesh.indices.length);
  let n = 0, k = 0;
  for (let q = 0; q + 2 < mesh.indices.length; q += 3) {
    const v = mesh.indices[q];
    while (k < mesh.count - 1 && v >= mesh.startIndices[k + 1]) k++;
    if (v < mesh.startIndices[k]) { k = 0; while (k < mesh.count - 1 && v >= mesh.startIndices[k + 1]) k++; }
    if (hidden[k]) continue;
    out[n++] = v; out[n++] = mesh.indices[q + 1]; out[n++] = mesh.indices[q + 2];
  }
  return out.subarray(0, n);
}
