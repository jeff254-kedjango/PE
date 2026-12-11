// The InSAR hook's state changes on every animation frame while a building is selected. It lives beside the map so
// that those changes re-render the map only: the workspace is told what it needs when THAT changes, not every frame.
import { render } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const hook: { current: Record<string, unknown> } = { current: {} };
vi.mock("./useInsarLayers", () => ({ useInsarLayers: () => hook.current }));

import { createRef, type MutableRefObject } from "react";
import { InsarScene, type InsarInfo } from "./InsarScene";
import type { WorkspaceMapProps } from "./WorkspaceMap";

const seen: { overlay: unknown; renders: number } = { overlay: null, renders: 0 };
const Map = (p: WorkspaceMapProps) => { seen.overlay = p.overlay; seen.renders++; return <div data-testid="map" data-theme={p.theme} />; };
const focus = vi.fn();
const result = (over: Record<string, unknown> = {}) => ({ overlay: { colorVersion: 1 }, getTooltip: () => null, watchOrder: [4, 2], focusBuilding: focus, shops: { count: 0, partial: false }, ...over });
const mapProps = { theme: "natural" } as unknown as Omit<WorkspaceMapProps, "overlay" | "getTooltip">;

describe("the scene with the study area in it", () => {
  beforeEach(() => { hook.current = result(); seen.renders = 0; focus.mockReset(); });

  it("hands the study area to the map, and tells the workspace what it needs — once", () => {
    const onInfo = vi.fn<(i: InsarInfo) => void>();
    const focusRef = createRef() as MutableRefObject<(row: number) => void>;
    const view = render(<InsarScene input={{} as never} onInfo={onInfo} focusRef={focusRef} Map={Map} mapProps={mapProps} />);
    expect(seen.overlay).toEqual({ colorVersion: 1 });
    expect(onInfo).toHaveBeenCalledTimes(1);
    expect(onInfo).toHaveBeenLastCalledWith({ watchOrder: [4, 2], shops: { count: 0, partial: false }, drawn: true });
    focusRef.current(7);
    expect(focus).toHaveBeenCalledWith(7);

    // a frame of the selection's pulse: a new overlay (and new arrays with the same content) — the map gets it, the
    // workspace is not told anything
    for (let frame = 2; frame < 30; frame++) {
      hook.current = result({ overlay: { colorVersion: frame }, watchOrder: [4, 2], shops: { count: 0, partial: false } });
      view.rerender(<InsarScene input={{} as never} onInfo={onInfo} focusRef={focusRef} Map={Map} mapProps={mapProps} />);
    }
    expect(seen.overlay).toEqual({ colorVersion: 29 });
    expect(seen.renders).toBe(29);
    expect(onInfo).toHaveBeenCalledTimes(1);

    // what the workspace shows did change: it is told
    hook.current = result({ shops: { count: 3, partial: true } });
    view.rerender(<InsarScene input={{} as never} onInfo={onInfo} focusRef={focusRef} Map={Map} mapProps={mapProps} />);
    expect(onInfo).toHaveBeenCalledTimes(2);
    hook.current = result({ shops: { count: 3, partial: true }, watchOrder: [2, 4] });
    view.rerender(<InsarScene input={{} as never} onInfo={onInfo} focusRef={focusRef} Map={Map} mapProps={mapProps} />);
    expect(onInfo).toHaveBeenCalledTimes(3);
    hook.current = result({ shops: { count: 3, partial: true }, watchOrder: [2, 4], overlay: null });
    view.rerender(<InsarScene input={{} as never} onInfo={onInfo} focusRef={focusRef} Map={Map} mapProps={mapProps} />);
    expect(onInfo).toHaveBeenLastCalledWith({ watchOrder: [2, 4], shops: { count: 3, partial: true }, drawn: false });
  });
});
