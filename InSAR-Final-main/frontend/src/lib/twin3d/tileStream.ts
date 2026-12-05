/**
 * Streaming of the building tiles: keeps the tiles the camera needs loaded, a bounded number of requests in flight
 * (02 §7.2: 6-8 concurrent tile requests), and the memory of what was loaded within a budget.
 *
 * It owns no network code and no rendering: `fetchJson` / `fetchBinary` are injected (the twin API client adds the
 * session and its 401 handling), and `onChange` tells the view that the set of drawable tiles changed.
 */
import { buildTileMesh, type TileMesh } from "./mesh";
import { parseTile, type Column } from "./glb";
import { buildTree, deepestContaining, selectTiles, type Camera, type TileNode } from "./tileset";

/** A tile as the view draws and picks it. */
export interface DrawableTile { id: string; mesh: TileMesh; columns: Record<string, Column> }
export interface LoadedTile extends DrawableTile { node: TileNode; used: number }
export type StreamCamera = Camera & { focus?: readonly [number, number] };

/**
 * What the view needs of a tile stream. Two things provide it: TileStream itself (network, parsing and selection on
 * the calling thread), and RemoteTileStream (remoteStream.ts), which mirrors a TileStream that runs in a worker.
 */
export interface TileSource {
  /** Resolves when the view may set up the map without delaying the first view's tile requests (see TileStream.primed). */
  readonly primed: Promise<void>;
  setOnChange(fn: () => void): void;
  update(camera: StreamCamera): void;
  tiles(): DrawableTile[];
  tile(id: string): DrawableTile | undefined;
  cached(): DrawableTile[];
  retry(): void;
  settled(): boolean;
  stats(): StreamStats;
  dispose(): void;
}

export interface StreamOptions {
  rootUrl: string;
  /** The root tileset itself, when it is already known (the scene description carries it): it is then not fetched. */
  rootDoc?: unknown;
  fetchJson: (url: string, signal: AbortSignal) => Promise<unknown>;
  fetchBinary: (url: string, signal: AbortSignal) => Promise<ArrayBuffer>;
  onChange?: () => void;
  maxError?: number;          // screen-space error budget, pixels
  concurrency?: number;
  cacheBytes?: number;
  maxTiles?: number;
  flatten?: boolean;          // no terrain to stand on: draw every building from height 0
}

export interface StreamStats {
  ready: boolean; wanted: number; drawn: number; loading: number; queued: number; failed: number;
  cached: number; cachedBytes: number; buildings: number; requests: number; error: string | null;
}

export class TileStream implements TileSource {
  private root: TileNode | null = null;
  private readonly cache = new Map<string, LoadedTile>();
  private readonly inFlight = new Map<string, AbortController>();
  private readonly failures = new Map<string, string>();
  private readonly expanding = new Set<string>();
  private primedDone: () => void = () => {};
  /** Resolves once the tiles of the camera's view have been ASKED FOR: the tilesets on the way to them are read and
   *  their requests are out (or there is nothing to ask for, or the root tileset could not be read). The view waits
   *  for this — briefly — before it sets up the map: creating the map and its WebGL contexts keeps the main thread
   *  busy for a second or more, and a tileset that arrives meanwhile cannot issue the next request of the chain. */
  readonly primed: Promise<void> = new Promise((done) => { this.primedDone = done; });
  private queue: TileNode[] = [];
  private wanted: TileNode[] = [];
  private camera: StreamCamera | null = null;
  private onChange: () => void;
  private tick = 0;
  private requests = 0;
  private fatal: string | null = null;
  private disposed = false;
  private signature: string | null = null;
  private readonly maxError: number;
  private readonly concurrency: number;
  private readonly cacheBytes: number;
  private readonly maxTiles: number;

  constructor(private readonly opts: StreamOptions) {
    this.onChange = opts.onChange ?? (() => {});
    this.maxError = opts.maxError ?? 16;
    this.concurrency = opts.concurrency ?? 6;
    this.cacheBytes = opts.cacheBytes ?? 384 * 1024 * 1024;
    this.maxTiles = opts.maxTiles ?? 400;
  }

  /** Fetch the root tileset. Rejects when it cannot be read: there is then nothing to stream. */
  async start(): Promise<void> {
    const ac = new AbortController();
    try {
      this.root = buildTree(this.opts.rootDoc ?? await this.opts.fetchJson(this.opts.rootUrl, ac.signal), this.opts.rootUrl);
    } catch (err) {
      this.fatal = err instanceof Error ? err.message : "The building tileset could not be read";
      this.primedDone();
      throw err;
    }
    if (this.camera) this.update(this.camera);
  }

  /** Who is told that the set of drawable tiles changed. The stream may be started before its view exists (the
   *  tiles of the first view are fetched while the map is still being set up); the view subscribes when it mounts. */
  setOnChange(fn: () => void): void { this.onChange = fn; }

  update(given: StreamCamera): void {
    this.camera = given;
    if (!this.root || this.disposed) return;
    this.tick++;
    // a camera known only by its height above the ground (no map, no terrain yet): the ground is taken from the
    // deepest tile known under the centre of the view — it gets better as tilesets arrive, and the map's own camera
    // replaces it as soon as there is one
    let camera: Camera = given;
    if (given.aboveGround !== undefined) {
      const under = deepestContaining(this.root, given.focus?.[0] ?? given.lon, given.focus?.[1] ?? given.lat);
      camera = { ...given, height: (under ? (under.region[4] + under.region[5]) / 2 : 0) + given.aboveGround };
    }
    const { draw, expand } = selectTiles(this.root, camera, this.maxError, this.maxTiles);
    this.wanted = draw;
    const want = new Set(draw.map((n) => n.id));
    for (const [id, ac] of this.inFlight) if (!want.has(id)) { ac.abort(); this.inFlight.delete(id); }
    for (const node of expand) void this.expand(node);
    for (const node of draw) { const t = this.cache.get(node.id); if (t) t.used = this.tick; }
    this.queue = draw.filter((n) => !this.cache.has(n.id) && !this.inFlight.has(n.id) && !this.failures.has(n.id));
    this.pump();
    if (expand.length === 0) this.primedDone();                 // every tileset of the view is read: its tiles are asked for
    for (const t of this.standIns()) { t.used = this.tick; want.add(t.id); }      // what is on screen is not evicted
    this.evict(want);
    // tell the view only when what it should draw changed: a camera that moves within the same set of tiles (every
    // frame of an orbit) costs the view nothing
    const signature = draw.map((n) => n.id).sort().join("|");
    if (signature !== this.signature) { this.signature = signature; this.onChange(); }
  }

  private async expand(node: TileNode): Promise<void> {
    if (!node.externalUrl || node.external || this.expanding.has(node.id)) return;
    this.expanding.add(node.id);
    const ac = new AbortController();
    try {
      this.requests++;
      node.external = buildTree(await this.opts.fetchJson(node.externalUrl, ac.signal), node.externalUrl, node.transform, node.id + "/", node.refine, node);
      this.failures.delete(node.id);
    } catch (err) {
      this.failures.set(node.id, err instanceof Error ? err.message : "tileset unavailable");
    } finally {
      this.expanding.delete(node.id);
    }
    if (!this.disposed && this.camera) this.update(this.camera);
  }

  private pump(): void {
    while (this.inFlight.size < this.concurrency && this.queue.length) {
      const node = this.queue.shift() as TileNode;
      const ac = new AbortController();
      this.inFlight.set(node.id, ac);
      this.requests++;
      void this.load(node, ac);
    }
  }

  private async load(node: TileNode, ac: AbortController): Promise<void> {
    try {
      const data = await this.opts.fetchBinary(node.contentUrl as string, ac.signal);
      if (ac.signal.aborted || this.disposed) return;
      const tile = parseTile(data);
      const mesh = buildTileMesh(tile, node.transform, this.opts.flatten ?? false);
      this.cache.set(node.id, { id: node.id, node, mesh, columns: tile.columns, used: this.tick });
    } catch (err) {
      if (ac.signal.aborted || this.disposed) return;
      this.failures.set(node.id, err instanceof Error ? err.message : "tile unavailable");
    } finally {
      if (this.inFlight.get(node.id) === ac) this.inFlight.delete(node.id);
    }
    if (this.disposed) return;
    this.pump();
    this.onChange();
  }

  private evict(keep: Set<string>): void {
    let bytes = 0;
    for (const t of this.cache.values()) bytes += t.mesh.bytes;
    if (bytes <= this.cacheBytes) return;
    const old = [...this.cache.values()].filter((t) => !keep.has(t.id)).sort((a, b) => a.used - b.used);
    for (const t of old) {
      if (bytes <= this.cacheBytes) break;
      this.cache.delete(t.id);
      bytes -= t.mesh.bytes;
    }
  }

  /** For every wanted tile that has not arrived: the nearest tile above it that is already loaded. With REPLACE
   *  refinement a tile's children take its place — until they are there, the tile itself stays on screen (zooming
   *  in must not blank what was drawn). Never fetched for this purpose: only what the cache already holds. */
  private standIns(): LoadedTile[] {
    const out = new Map<string, LoadedTile>();
    for (const node of this.wanted) {
      if (this.cache.has(node.id)) continue;
      for (let p = node.parent; p; p = p.parent) {
        const t = p.contentUrl ? this.cache.get(p.id) : undefined;
        if (t) { out.set(t.id, t); break; }
      }
    }
    return [...out.values()];
  }

  /** What to draw now: the loaded tiles of the current selection, nearest first, then the stand-ins of those still
   *  on their way (see standIns). */
  tiles(): LoadedTile[] {
    const out: LoadedTile[] = [];
    for (const node of this.wanted) { const t = this.cache.get(node.id); if (t) out.push(t); }
    const have = new Set(out.map((t) => t.id));
    for (const t of this.standIns()) if (!have.has(t.id)) out.push(t);
    return out;
  }

  tile(id: string): LoadedTile | undefined { return this.cache.get(id); }

  /** Every tile held in memory, drawn or not (the view keeps their GPU buffers so that a tile that comes back into
   *  the selection — every turn of an orbit — is shown again without being uploaded again). */
  cached(): LoadedTile[] { return [...this.cache.values()]; }

  /** Forget failures so that the next update asks again (the "Try again" of the view). */
  retry(): void {
    this.failures.clear();
    this.fatal = null;
    this.signature = null;
    if (this.camera) this.update(this.camera);
  }

  /** Everything the camera needs has either loaded or failed: nothing is on its way. */
  settled(): boolean {
    return !!this.root && this.inFlight.size === 0 && this.queue.length === 0 && this.expanding.size === 0;
  }

  stats(): StreamStats {
    let cachedBytes = 0;
    for (const t of this.cache.values()) cachedBytes += t.mesh.bytes;
    const drawn = this.tiles();
    const failedWanted = this.wanted.filter((n) => this.failures.has(n.id)).length
      + [...this.failures.keys()].filter((id) => !this.wanted.some((n) => n.id === id)).length;
    return { ready: !!this.root, wanted: this.wanted.length, drawn: drawn.length, loading: this.inFlight.size + this.expanding.size,
             queued: this.queue.length, failed: failedWanted, cached: this.cache.size, cachedBytes,
             buildings: drawn.reduce((s, t) => s + t.mesh.count, 0), requests: this.requests,
             error: this.fatal ?? (this.failures.size ? [...this.failures.values()][0] : null) };
  }

  dispose(): void {
    this.disposed = true;
    for (const ac of this.inFlight.values()) ac.abort();
    this.inFlight.clear();
    this.cache.clear();
    this.queue = [];
  }
}
