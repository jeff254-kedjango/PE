/**
 * The view's side of a tile stream that runs in a worker (streamProtocol.ts): it mirrors what the stream holds and
 * would draw, and gives the view the same answers a TileStream on its own thread gives (TileSource).
 *
 * Two things keep the mirror honest. A state is only "settled" when it answers the view's LATEST camera — between a
 * camera change and the worker's answer the view is told that tiles may still be on their way, exactly as a stream
 * on its own thread would say in that moment (05 P-07's "usable" must never be marked on a stale state). And a
 * worker that cannot be started or dies is replaced by a stream on the view's thread: the worker is a faster way to
 * the same scene, never a condition for it.
 */
import type { FromWorker, StartMessage, ToWorker } from "./streamProtocol";
import type { DrawableTile, StreamCamera, StreamStats, TileSource } from "./tileStream";

export interface WorkerLike {
  postMessage(message: ToWorker): void;
  terminate(): void;
  onmessage: ((event: { data: FromWorker }) => void) | null;
  onerror: ((event: unknown) => void) | null;
}

const STARTING: StreamStats = { ready: false, wanted: 0, drawn: 0, loading: 0, queued: 0, failed: 0, cached: 0, cachedBytes: 0,
                                buildings: 0, requests: 0, error: null };

export interface RemoteOptions {
  /** The session was refused (401): ends it for the whole client. */
  onRevoked: () => void;
  /** A stream on the view's own thread, for when the worker fails. */
  fallback: () => TileSource;
  /** The request headers of the session, read again for a retry. */
  headers: () => Record<string, string>;
}

export class RemoteTileStream implements TileSource {
  /** The map need not wait: the first view's requests do not depend on this thread. */
  readonly primed: Promise<void> = Promise.resolve();
  private readonly held = new Map<string, DrawableTile>();
  private draw: string[] = [];
  private signature = "";
  private state: StreamStats = STARTING;
  private workerSettled = false;
  private sentSeq = 1;
  private ackSeq = 0;
  private askedWhileBusy = false;
  private camera: StreamCamera | null;
  private onChange: () => void = () => {};
  private local: TileSource | null = null;
  private disposed = false;

  constructor(private worker: WorkerLike | null, start: Omit<StartMessage, "type" | "seq" | "headers">, private readonly opts: RemoteOptions) {
    this.camera = start.camera;
    const w = worker as WorkerLike;
    w.onmessage = ({ data }) => this.receive(data);
    w.onerror = () => this.fallBack();
    try {
      w.postMessage({ type: "start", ...start, headers: opts.headers(), seq: this.sentSeq });
    } catch {
      this.fallBack();
    }
  }

  private receive(m: FromWorker): void {
    if (this.disposed || this.local) return;
    if (m.type === "revoked") { this.opts.onRevoked(); return; }
    // (the SET of tiles to draw, as the stream itself compares it: their nearest-first order changes with every
    // step of a moving camera and changes nothing the view draws)
    const signature = [...m.draw].sort().join("|");
    const changed = m.loaded.length > 0 || m.evicted.length > 0 || m.settled !== this.workerSettled
      || signature !== this.signature || JSON.stringify(m.stats) !== JSON.stringify(this.state);
    this.signature = signature;
    for (const id of m.evicted) this.held.delete(id);
    for (const t of m.loaded) this.held.set(t.id, t);
    this.draw = m.draw; this.state = m.stats; this.workerSettled = m.settled; this.ackSeq = m.seq;
    // told when what it would draw or report changed — and when a state it was told is "not settled" only because the
    // answer to its camera was still on its way has now arrived (a camera that moves within the same tiles, every
    // frame of an orbit, is otherwise not told anything)
    const caughtUp = this.askedWhileBusy && this.settled();
    if (caughtUp) this.askedWhileBusy = false;
    if (changed || caughtUp) this.onChange();
  }

  /** The worker could not be started or failed: the same stream, on this thread, from the camera the view has now. */
  private fallBack(): void {
    if (this.disposed || this.local) return;
    try { this.worker?.terminate(); } catch { /* already gone */ }
    this.worker = null;
    this.held.clear();
    this.local = this.opts.fallback();
    this.local.setOnChange(() => this.onChange());
    if (this.camera) this.local.update(this.camera);
    this.onChange();
  }

  private post(message: ToWorker): void {
    try { this.worker?.postMessage(message); } catch { this.fallBack(); }
  }

  setOnChange(fn: () => void): void { this.onChange = fn; }

  update(camera: StreamCamera): void {
    this.camera = camera;
    if (this.local) { this.local.update(camera); return; }
    if (this.disposed) return;
    this.post({ type: "update", camera, seq: ++this.sentSeq });
  }

  tiles(): DrawableTile[] {
    if (this.local) return this.local.tiles();
    const out: DrawableTile[] = [];
    for (const id of this.draw) { const t = this.held.get(id); if (t) out.push(t); }
    return out;
  }

  tile(id: string): DrawableTile | undefined { return this.local ? this.local.tile(id) : this.held.get(id); }

  cached(): DrawableTile[] { return this.local ? this.local.cached() : [...this.held.values()]; }

  retry(): void {
    if (this.local) { this.local.retry(); return; }
    if (this.disposed) return;
    this.post({ type: "retry", headers: this.opts.headers(), seq: ++this.sentSeq });
  }

  settled(): boolean {
    if (this.local) return this.local.settled();
    const settled = this.workerSettled && this.ackSeq === this.sentSeq;
    if (!settled) this.askedWhileBusy = true;
    return settled;
  }

  stats(): StreamStats { return this.local ? this.local.stats() : this.state; }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.local?.dispose();
    if (this.worker) {
      try { this.worker.postMessage({ type: "dispose" }); } catch { /* gone */ }
      try { this.worker.terminate(); } catch { /* gone */ }
    }
    this.worker = null;
    this.held.clear();
    this.draw = [];
  }
}
