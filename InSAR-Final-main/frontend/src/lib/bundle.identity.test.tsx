// M7 hardening (2026-12-05): a building without a measured pixel has NO tier (backend DANGER_NO_DATA = 255) and is
// never labelled, exported or shown as STABLE; the risk-map bundle carries the canonical building identity (wsp_id)
// — linked, unresolved, or shared by several InSAR records that stay separate. Hand-built SYNTHETIC bundles only.
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import {
  Bundle, BundleHeader, DangerLevel, buildingTooltipText, bundleToCsv, dangerTierLabel, hasNoTier, identityLine,
  recordsSharingIdentity, wspIdOf,
} from "./bundle";
import { ClassificationBadge } from "../components/ThreatSidebar";

const W1 = "wsp:building:01M8HR6FWM27TH6T93MWHCHKDC";
const W2 = "wsp:building:01M8HR6FWM27TH6T93MWHCHKDD";

function bundle(over: Partial<Record<keyof Bundle, unknown>> = {}, identity: BundleHeader["identity"] | undefined = {
  wsp_ids: [W1, W2], linked: 3, unresolved: 1, shared: 1, lifecycle_checked: false, note: null }): Bundle {
  const header = { n_buildings: 4, n_months: 1, data_provenance: "insar", aoi: { code: "huruma" }, identity,
    dataset: { generation_id: "gen-x", layers: {}, processing_mode: "single_look", quality: null } } as unknown as BundleHeader;
  return { header, buildingId: Int32Array.from([10, 11, 12, 13]), insarMeasured: Uint8Array.from([1, 0, 0, 0]),
    dangerLevel: Uint8Array.from([DangerLevel.LOW, DangerLevel.NO_DATA, DangerLevel.STABLE, DangerLevel.HIGH]),
    structuralFlagState: Uint8Array.from([0, 0, 0, 2]),
    compositeRisk: Float32Array.from([0.2, NaN, NaN, 0.85]), velocityMmYr: Float32Array.from([-3.2, NaN, NaN, NaN]),
    velocityHorizontalEw: Float32Array.from([NaN, NaN, NaN, NaN]), coherence: Float32Array.from([0.8, NaN, NaN, NaN]),
    velocitySigmaMmYr: Float32Array.from([0.6, NaN, NaN, NaN]), trendR2: Float32Array.from([0.9, NaN, NaN, NaN]),
    insarPixelShare: Uint16Array.from([1, 1, 1, 1]), wspIndex: Int32Array.from([0, 0, -1, 1]), ...over } as unknown as Bundle;
}

describe("no tier is never STABLE", () => {
  it("labels the backend's NO_DATA and a legacy STABLE on an unmeasured building as NO_DATA", () => {
    const b = bundle();
    expect([0, 1, 2, 3].map((i) => dangerTierLabel(b, i))).toEqual(["LOW", "NO_DATA", "NO_DATA", "HIGH"]);
    expect([0, 1, 2, 3].map((i) => hasNoTier(b, i))).toEqual([false, true, true, false]);
    expect(buildingTooltipText(b, 1)).toContain("tier: NO DATA (not stable)");
    // an unknown code is never printed as a number or as a tier
    expect(dangerTierLabel(bundle({ dangerLevel: Uint8Array.from([7, 0, 0, 0]) }), 0)).toBe("NO_DATA");
  });

  it("renders the NO_DATA tier as 'No data', never the green stable badge", () => {
    const { container } = render(<ClassificationBadge dangerLevel={DangerLevel.NO_DATA} failureMode={0} vEwEnd={NaN}
      accel={NaN} vSigma={NaN} sigmaMax={1} unmeasured={true} />);
    expect(screen.getByText("No data · ground movement not measured")).toBeInTheDocument();
    expect(container).not.toHaveTextContent(/ground stable/i);
    expect(container.querySelector(".text-green-300")).toBeNull();
  });
});

describe("the canonical building identity travels with the risk map", () => {
  it("resolves wsp_id per building, says unresolved otherwise, and keeps shared identities apart", () => {
    const b = bundle();
    expect([0, 1, 2, 3].map((i) => wspIdOf(b, i))).toEqual([W1, W1, null, W2]);
    expect(recordsSharingIdentity(b, 0)).toBe(2);
    expect(recordsSharingIdentity(b, 2)).toBe(0);
    expect(identityLine(b, 0)).toBe(`identity: ${W1} (as linked for this dataset; current status not checked)`
      + " · 2 InSAR records share this identity (shown separately, not merged)");
    expect(identityLine(b, 2)).toBe("identity: unresolved — no permanent building identity linked");
    expect(buildingTooltipText(b, 3)).toContain(`identity: ${W2} (as linked`);
    expect(buildingTooltipText(b, 0).split("\n")[0]).toBe("building #10");       // the native id stays visible
  });

  it("exports wsp_id and its state in the CSV", () => {
    const lines = bundleToCsv(bundle(), "huruma").split("\n");
    expect(lines[2].endsWith(",wsp_id,identity_state")).toBe(true);
    const rows = lines.filter((l) => /^\d/.test(l)).map((l) => l.split(","));
    expect(rows.map((r) => r.slice(-2))).toEqual([[W1, "as_linked"], [W1, "as_linked"], ["", "unresolved"], [W2, "as_linked"]]);
    expect(rows.map((r) => r[2])).toEqual(["LOW", "NO_DATA", "NO_DATA", "HIGH"]);
  });

  it("treats a bundle of an older backend (no identity) as unresolved everywhere", () => {
    const b = bundle({ wspIndex: undefined }, undefined);
    expect([0, 1, 2, 3].map((i) => wspIdOf(b, i))).toEqual([null, null, null, null]);
    expect(identityLine(b, 0)).toContain("unresolved");
  });
});
