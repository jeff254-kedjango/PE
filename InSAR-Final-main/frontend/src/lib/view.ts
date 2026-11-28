/**
 * Which surface of the twin client is shown: the risk map (the default) or the identity-review workbench.
 *
 * The client has no router and needs none for two views. The view lives in the URL (`?view=identity`, with the
 * optional deep-link targets `proposal` and `wsp`) so that a view can be linked to and survives a reload of the
 * address bar's state, and it is switched IN PLACE with history.pushState: the Weespas token is held in memory
 * only (lib/telemetry.ts), so a full page navigation between the two views would lose the session.
 */
import { useSyncExternalStore } from "react";

export type View = "map" | "identity";
export interface ViewState { view: View; proposal: string | null; wsp: string | null }

const WSP_ID = /^wsp:[a-z_]+:[0-9A-HJKMNP-TV-Z]{26}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/** A permanent identifier, or null: nothing else is ever used to select a building in the identity view. */
export function asWspId(value: string | null | undefined): string | null {
  return value && WSP_ID.test(value) ? value : null;
}

function read(): ViewState {
  if (typeof window === "undefined") return { view: "map", proposal: null, wsp: null };
  const p = new URLSearchParams(window.location.search);
  const proposal = p.get("proposal");
  return {
    view: p.get("view") === "identity" ? "identity" : "map",
    proposal: proposal && UUID.test(proposal) ? proposal : null,
    wsp: asWspId(p.get("wsp")),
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
export function navigate(next: { view?: View; proposal?: string | null; wsp?: string | null }, replace = false): void {
  const p = new URLSearchParams(window.location.search);
  if (next.view !== undefined) {
    if (next.view === "identity") p.set("view", "identity");
    else { p.delete("view"); p.delete("proposal"); p.delete("wsp"); }
  }
  for (const key of ["proposal", "wsp"] as const) {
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
