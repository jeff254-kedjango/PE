/**
 * Which surface of the client is shown: the city workspace (the default — the one geospatial screen: the 3D city with
 * the InSAR study areas and every other layer on it), or the identity-review workbench (`?view=identity`).
 *
 * `?view=3d` is the address the 3D city model had when it was a view of its own; it still opens the workspace, so
 * that existing links (and `ref`, the selected building; `at`, the place to open on) keep working. "map" and "3d"
 * are therefore two names of the same screen.
 *
 * The client has no router and needs none for two surfaces. The view lives in the URL (`?view=identity`, with the
 * optional deep-link targets `proposal` and `wsp`) so that a view can be linked to and survives a reload of the
 * address bar's state, and it is switched IN PLACE with history.pushState: the Weespas token is held in memory
 * only (lib/telemetry.ts), so a full page navigation between the two would lose the session.
 */
import { useSyncExternalStore } from "react";

export type View = "map" | "identity" | "3d";
/** `ref` is the twin building selected in the workspace: a permanent wsp_id, or an M4 candidate reference (which is not an
 *  identity and is never accepted as `wsp`). */
export interface ViewState { view: View; proposal: string | null; wsp: string | null; ref: string | null }

const WSP_ID = /^wsp:[a-z_]+:[0-9A-HJKMNP-TV-Z]{26}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const CANDIDATE_ID = /^m4cand:[0-9a-f]{12}:[0-9a-f]{20}$/;

/** A permanent identifier, or null: nothing else is ever used to select a building in the identity view. */
export function asWspId(value: string | null | undefined): string | null {
  return value && WSP_ID.test(value) ? value : null;
}

/** A building reference of the 3D view: a permanent identifier or a candidate reference; anything else is null. */
export function asBuildingRef(value: string | null | undefined): string | null {
  return value && (WSP_ID.test(value) || CANDIDATE_ID.test(value)) ? value : null;
}

/** Where the 3D view starts: `at=lon,lat[,zoom]` in the URL (a link to a place), or null. Read once, when the scene
 *  is created; out-of-range or malformed values are ignored. */
export function initialCamera(search: string = typeof window === "undefined" ? "" : window.location.search): { center: [number, number]; zoom: number | null } | null {
  const raw = new URLSearchParams(search).get("at");
  if (!raw || !/^-?\d+(\.\d+)?,-?\d+(\.\d+)?(,\d+(\.\d+)?)?$/.test(raw)) return null;
  const [lon, lat, zoom] = raw.split(",").map(Number);
  if (!(lon >= -180 && lon <= 180 && lat >= -85 && lat <= 85)) return null;
  return { center: [lon, lat], zoom: zoom !== undefined && zoom >= 9 && zoom <= 19 ? zoom : null };
}

/** The view a query string opens: `?view=identity`, `?view=3d`, anything else "map" (the workspace, like `3d`). */
export function viewOf(search: string): View {
  const view = new URLSearchParams(search).get("view");
  return view === "identity" ? "identity" : view === "3d" ? "3d" : "map";
}

function read(): ViewState {
  if (typeof window === "undefined") return { view: "map", proposal: null, wsp: null, ref: null };
  const p = new URLSearchParams(window.location.search);
  const proposal = p.get("proposal");
  return {
    view: viewOf(window.location.search),
    proposal: proposal && UUID.test(proposal) ? proposal : null,
    wsp: asWspId(p.get("wsp")),
    ref: asBuildingRef(p.get("ref")),
  };
}

let state: ViewState = read();
const listeners = new Set<() => void>();

function emit() {
  state = read();
  for (const fn of listeners) fn();
}

if (typeof window !== "undefined") window.addEventListener("popstate", emit);

/** Change the view and / or its deep-link targets. `null` removes a parameter; `undefined` keeps it. */
export function navigate(next: { view?: View; proposal?: string | null; wsp?: string | null; ref?: string | null }, replace = false): void {
  const p = new URLSearchParams(window.location.search);
  if (next.view !== undefined) {
    if (next.view === "identity") { p.set("view", "identity"); p.delete("ref"); p.delete("at"); }
    else if (next.view === "3d") { p.set("view", "3d"); p.delete("proposal"); p.delete("wsp"); }
    else { p.delete("view"); p.delete("proposal"); p.delete("wsp"); p.delete("ref"); p.delete("at"); }
  }
  for (const key of ["proposal", "wsp", "ref"] as const) {
    const v = next[key];
    if (v === null) p.delete(key);
    else if (v !== undefined) p.set(key, v);
  }
  const qs = p.toString();
  const url = window.location.pathname + (qs ? `?${qs}` : "") + window.location.hash;
  if (replace) window.history.replaceState({}, "", url);
  else window.history.pushState({}, "", url);
  emit();
}

export function useView(): ViewState {
  return useSyncExternalStore(
    (fn) => { listeners.add(fn); return () => { listeners.delete(fn); }; },
    () => state,
    () => state,
  );
}
