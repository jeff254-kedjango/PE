import { beforeEach, describe, expect, it } from "vitest";
import { asWspId, navigate, viewOf } from "./view";

describe("view state in the URL", () => {
  beforeEach(() => window.history.replaceState({}, "", "/"));

  it("accepts only a permanent identifier as a building selection", () => {
    expect(asWspId("wsp:building:01M8HR6FWM27TH6T93MWHCHKDC")).toBe("wsp:building:01M8HR6FWM27TH6T93MWHCHKDC");
    for (const bad of [null, undefined, "", "17", "building-17", "m4cand:0123456789ab:0123456789abcdef0123", "wsp:building:short",
      "wsp:building:01M8HR6FWM27TH6T93MWHCHKDI", "wsp:Building:01M8HR6FWM27TH6T93MWHCHKDC"]) {
      expect(asWspId(bad)).toBeNull();
    }
  });

  it("switches the view in place and keeps unrelated parameters", () => {
    window.history.replaceState({}, "", "/?utm=x");
    navigate({ view: "identity", wsp: "wsp:building:01M8HR6FWM27TH6T93MWHCHKDC" });
    expect(window.location.search).toBe("?utm=x&view=identity&wsp=wsp%3Abuilding%3A01M8HR6FWM27TH6T93MWHCHKDC");
    navigate({ proposal: "11111111-2222-4333-8444-555555555555", wsp: null });
    expect(window.location.search).toBe("?utm=x&view=identity&proposal=11111111-2222-4333-8444-555555555555");
    navigate({ view: "map" });
    expect(window.location.search).toBe("?utm=x");
  });

  it("reads which view a query string opens; anything unknown is the risk map", () => {
    expect(viewOf("?view=3d&at=36.8,-1.3,16")).toBe("3d");
    expect(viewOf("?view=identity&wsp=x")).toBe("identity");
    for (const other of ["", "?", "?utm=x", "?view=", "?view=3D", "?view=map", "?view=../3d"]) expect(viewOf(other), other).toBe("map");
  });
});
