import { beforeEach, describe, expect, it } from "vitest";
import { asBuildingRef, asWspId, initialCamera, navigate } from "./view";

const WSP = "wsp:building:01M8HR6FWM27TH6T93MWHCHKDC";
const CAND = "m4cand:0123456789ab:0123456789abcdef0123";

describe("the 3D view in the URL", () => {
  beforeEach(() => window.history.replaceState({}, "", "/"));

  it("accepts a permanent identifier or a candidate reference as a 3D selection — and a candidate never as wsp", () => {
    expect(asBuildingRef(WSP)).toBe(WSP);
    expect(asBuildingRef(CAND)).toBe(CAND);
    expect(asWspId(CAND)).toBeNull();
    for (const bad of [null, undefined, "", "17", "wsp:building:short", "m4cand:xyz", "javascript:alert(1)"]) expect(asBuildingRef(bad)).toBeNull();
  });

  it("reads a starting place from the URL and ignores anything that is not one", () => {
    expect(initialCamera("?view=3d&at=36.8219,-1.2864,15.78")).toEqual({ center: [36.8219, -1.2864], zoom: 15.78 });
    expect(initialCamera("?view=3d&at=39.6682,-4.0547")).toEqual({ center: [39.6682, -4.0547], zoom: null });
    expect(initialCamera("?at=36.8,-1.3,3")).toEqual({ center: [36.8, -1.3], zoom: null });        // zoom out of range
    for (const bad of ["", "?at=", "?at=36.8", "?at=x,y", "?at=181,0", "?at=0,86", "?at=36.8,-1.3,15,9", "?at=36.8;-1.3", "?at=1e3,0"]) {
      expect(initialCamera(bad), bad).toBeNull();
    }
    window.history.replaceState({}, "", "/?view=3d&at=36.8,-1.3,16");
    navigate({ view: "identity" });
    expect(window.location.search).toBe("?view=identity");                         // a 3D place does not leak into 2D
  });

  it("switches between the three views in place and drops what belongs to the view it leaves", () => {
    window.history.replaceState({}, "", "/?utm=x");
    navigate({ view: "3d" });
    expect(window.location.search).toBe("?utm=x&view=3d");
    navigate({ ref: CAND }, true);
    expect(window.location.search).toBe(`?utm=x&view=3d&ref=${encodeURIComponent(CAND)}`);
    navigate({ view: "identity", wsp: WSP });                                     // 3D -> the 2D identity record
    expect(window.location.search).toBe(`?utm=x&view=identity&wsp=${encodeURIComponent(WSP)}`);
    navigate({ view: "3d" });                                                     // and back: the 2D targets do not leak into 3D
    expect(window.location.search).toBe("?utm=x&view=3d");
    navigate({ ref: WSP });
    navigate({ ref: null });
    expect(window.location.search).toBe("?utm=x&view=3d");
    navigate({ ref: WSP });
    navigate({ view: "map" });
    expect(window.location.search).toBe("?utm=x");
  });
});
