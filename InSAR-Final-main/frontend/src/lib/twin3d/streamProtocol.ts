/**
 * The tile stream in a worker (05 P-07): the messages between the view's thread and the worker, and the worker's side.
 *
 * Why a worker. Reading a view's tiles is a chain — root tileset, county tileset, subtree tilesets, tiles — and each
 * link is issued by the code that received the one before. On the view's thread that code waits behind the map:
 * creating MapLibre, deck.gl and their WebGL contexts keeps the thread busy for a second or more, so either the map
 * waits for the chain (the map's own set-up — terrain, shaders, first frame — then starts later: measured, the map
 * is the last thing to be ready at every place with few buildings) or the chain waits for the map (connections idle
 * on a link where each one is worth a sixth of the bandwidth). In a worker neither waits: the chain, the downloads,
 * the parsing of a GLB and the conversion of its vertices to lon / lat / height run beside the map's set-up, and the
 * finished arrays are handed over without a copy (transferred).
 *
 * The worker runs the same TileStream (selection, concurrency, cache budget) — this file adds no streaming logic. It
 * owns no session: the request headers are given to it, and a 401 is reported back so that the client ends the
 * session as for every other request (lib/twinApi.ts).
 */
import type { Column } from "./glb";
import type { TileMesh } from "./mesh";
import { TileStream, type StreamCamera, type StreamStats } from "./tileStream";
import { tileOf } from "./wire";

export interface StartMessage {
  type: "start"; rootUrl: string; rootDoc?: unknown; headers: Record<string, string>; flatten: boolean;
  /** Accept of a tile request (wire.ts TILE_ACCEPT), or null: the GLB itself. */
  accept: string | null;
  camera: StreamCamera | null; seq: number;
}
export type ToWorker = StartMessage
  | { type: "update"; camera: StreamCamera; seq: number }
  | { type: "retry"; headers: Record<string, string>; seq: number }
  | { type: "dispose" };

export interface TilePayload { id: string; mesh: TileMesh; columns: Record<string, Column> }
/** What the stream holds and would draw now. `seq` is the last message of the view this state answers: the view
 *  knows a state is older than its camera when the numbers differ. `loaded`: tiles not sent before (their arrays are
 *  transferred); `evicted`: tiles the stream's cache dropped. */
export interface StateMessage {
  type: "state"; seq: number; draw: string[]; stats: StreamStats; settled: boolean; loaded: TilePayload[]; evicted: string[];
}
export type FromWorker = StateMessage | { type: "revoked" };

export interface WorkerScope {
  postMessage(message: FromWorker, transfer?: Transferable[]): void;
  onmessage: ((event: { data: ToWorker }) => void) | null;
}

type Fetch = (url: string, init: { headers: Record<string, string>; signal: AbortSignal }) => Promise<Response>;

function buffersOf(tiles: TilePayload[]): Transferable[] {
  const out = new Set<ArrayBufferLike>();
  for (const t of tiles) {
    for (const a of [t.mesh.positions, t.mesh.shade, t.mesh.startIndices, t.mesh.indices]) out.add(a.buffer);
    for (const c of Object.values(t.columns)) if (ArrayBuffer.isView(c)) out.add(c.buffer);
  }
  return [...out] as Transferable[];
}

/** The worker's side: runs a TileStream for the messages of `scope` and reports its state. */
export function serveStream(scope: WorkerScope, fetchFn: Fetch = (url, init) => fetch(url, init)): void {
  let stream: TileStream | null = null;
  let headers: Record<string, string> = {};
  let accept: string | null = null;
  let seq = 0, last = "", scheduled = false;
  const sent = new Set<string>();

  const flush = () => {
    scheduled = false;
    if (!stream) return;
    const held = stream.cached();
    const live = new Set(held.map((t) => t.id));
    const loaded: TilePayload[] = held.filter((t) => !sent.has(t.id)).map((t) => ({ id: t.id, mesh: t.mesh, columns: t.columns }));
    const evicted = [...sent].filter((id) => !live.has(id));
    const head = { seq, draw: stream.tiles().map((t) => t.id), stats: stream.stats(), settled: stream.settled() };
    const key = JSON.stringify(head);
    if (key === last && loaded.length === 0 && evicted.length === 0) return;
    last = key;
    for (const id of evicted) sent.delete(id);
    for (const t of loaded) sent.add(t.id);
    // the arrays move to the view's thread; the stream keeps a tile's sizes (cache budget, statistics), which is all
    // it reads of a loaded tile
    scope.postMessage({ type: "state", ...head, loaded, evicted }, buffersOf(loaded));
  };
  /** After the stream has dealt with what just arrived (it reacts in the same turn of the event loop). */
  const soon = () => { if (!scheduled) { scheduled = true; setTimeout(flush, 0); } };

  const get = async (url: string, signal: AbortSignal, as?: string | null): Promise<Response> => {
    let res: Response;
    try {
      res = await fetchFn(url, { headers: as ? { Accept: as, ...headers } : headers, signal });
    } catch (err) {
      if ((err as { name?: string } | null)?.name === "AbortError") throw err;
      throw new Error("The 3D content could not be reached");
    }
    if (res.ok) return res;
    if (res.status === 401) scope.postMessage({ type: "revoked" });
    let message = `The 3D content service answered ${res.status}`;
    try { message = ((await res.json()) as { error?: { message?: string } } | null)?.error?.message ?? message; } catch { /* not JSON */ }
    throw new Error(message);
  };

  scope.onmessage = ({ data: m }) => {
    if (m.type === "dispose") { stream?.dispose(); stream = null; sent.clear(); return; }
    seq = m.seq;
    if (m.type === "start") {
      stream?.dispose();
      sent.clear();
      headers = m.headers;
      accept = m.accept;
      stream = new TileStream({
        rootUrl: m.rootUrl, rootDoc: m.rootDoc, flatten: m.flatten, onChange: flush,
        fetchJson: async (url, signal) => { try { return await (await get(url, signal)).json(); } finally { soon(); } },
        fetchBinary: async (url, signal) => { try { return await tileOf(await get(url, signal, accept)); } finally { soon(); } },
      });
      if (m.camera) stream.update(m.camera);
      stream.start().then(soon, soon);                    // a root tileset that cannot be read is the stream's error state
    } else if (m.type === "update") {
      stream?.update(m.camera);
    } else {
      headers = m.headers;
      stream?.retry();
    }
    flush();
  };
}
