/**
 * The scene with the InSAR study area in it.
 *
 * The InSAR hook lives HERE, not in the workspace: it has state that changes on every animation frame (the selected
 * building's colour pulse, a contact glow) and on every playback tick. Kept in the workspace, each of those would
 * re-render the whole screen — the layer panel's rows, the cards — sixty times a second. Here they re-render this
 * component and the map, and nothing else. What the rest of the workspace needs from the hook changes rarely and is
 * handed up when it does (`onInfo`); the one function it needs is reached through a ref.
 */
import { useEffect, useRef, type ComponentType, type MutableRefObject } from "react";
import type { WorkspaceMapProps } from "./WorkspaceMap";
import { useInsarLayers, type InsarLayersInput } from "./useInsarLayers";

export interface InsarInfo {
  /** The watch cohort's rows, worst first. */
  watchOrder: number[];
  shops: { count: number; partial: boolean };
  /** The study area is in the scene (its ground heights are known and its layers are made). */
  drawn: boolean;
}
export const NO_INSAR_INFO: InsarInfo = { watchOrder: [], shops: { count: 0, partial: false }, drawn: false };

const sameOrder = (a: number[], b: number[]) => a === b || (a.length === b.length && a.every((v, i) => v === b[i]));

export function InsarScene({ input, onInfo, focusRef, Map, mapProps }: {
  input: InsarLayersInput;
  onInfo: (info: InsarInfo) => void;
  /** Receives the hook's "select this building and go to it". */
  focusRef: MutableRefObject<(row: number) => void>;
  /** The map component (lazily loaded by the workspace: the map libraries are not part of the first chunk). */
  Map: ComponentType<WorkspaceMapProps>;
  mapProps: Omit<WorkspaceMapProps, "overlay" | "getTooltip">;
}) {
  const insar = useInsarLayers(input);
  focusRef.current = insar.focusBuilding;
  const told = useRef<InsarInfo | null>(null);
  useEffect(() => {
    const next: InsarInfo = { watchOrder: insar.watchOrder, shops: insar.shops, drawn: !!insar.overlay };
    const prev = told.current;
    if (prev && prev.drawn === next.drawn && prev.shops.count === next.shops.count && prev.shops.partial === next.shops.partial && sameOrder(prev.watchOrder, next.watchOrder)) return;
    told.current = next;
    onInfo(next);
  });
  return <Map {...mapProps} overlay={insar.overlay} getTooltip={insar.getTooltip} />;
}
