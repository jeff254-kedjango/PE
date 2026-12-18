/**
 * COMPONENT tests of the "Building condition" panel against a MOCKED twin API (no server, no browser, no real
 * building): what the panel asks for and when, and what it shows for each answer. All payloads are SYNTHETIC.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = { condition: vi.fn(), bim: vi.fn(), bimTile: vi.fn() };
vi.mock("../../lib/twinApi", async (orig) => {
  const actual = await orig<typeof import("../../lib/twinApi")>();
  return { ...actual, twinApi: new Proxy({}, { get: (_t, k: string) => (...a: unknown[]) => (api as Record<string, (...x: unknown[]) => unknown>)[k](...a) }) };
});

import { TwinApiError } from "../../lib/twinApi";
import {
  BIM_LIMITATIONS, DEVELOPMENT_NOTE, DISCLAIMER, WSP, assertion, bimProduct, bimTileset, bimView, boxShellGlb, jsonBytes, missingProvenance,
  ownerView, publicView, recorded, slabInteriorGlb,
} from "../../test-utils/conditionFixtures";
import { ConditionPanel, OWNER_FORBIDDEN_NOTE } from "./ConditionPanel";

const ownerCalls = () => api.condition.mock.calls.filter((c) => c[1] === "owner").length;
const publicCalls = () => api.condition.mock.calls.filter((c) => c[1] === undefined || c[1] === "public").length;
const forbidden = () => new TwinApiError(403, "forbidden", "These records are available to the verified owner of the building only", "req-403");

async function shown(view = publicView()) {
  api.condition.mockImplementation((_w: string, scope?: string) => (scope === "owner" ? Promise.reject(forbidden()) : Promise.resolve(view)));
  render(<ConditionPanel wspId={WSP} />);
  return await screen.findByTestId("condition-panel");
}

describe("Building condition panel — public scope (mocked twin API)", () => {
  beforeEach(() => { api.condition.mockReset(); api.bim.mockReset(); api.bimTile.mockReset(); });

  it("reads the public scope on selection, shows the disclaimer, and says an unrecorded attribute is not good condition", async () => {
    const panel = await shown();
    expect(screen.getByText("Building condition")).toBeInTheDocument();
    expect(panel).toHaveAttribute("data-scope", "public");
    expect(api.condition).toHaveBeenCalledTimes(1);
    expect(api.condition.mock.calls[0][0]).toBe(WSP);
    expect(ownerCalls()).toBe(0);
    expect(api.bim).not.toHaveBeenCalled();
    expect(api.bimTile).not.toHaveBeenCalled();
    expect(screen.getByTestId("condition-disclaimer")).toHaveTextContent(DISCLAIMER);
    expect(screen.queryByTestId("condition-development-data")).toBeNull();
    expect(screen.getByTestId("condition-not-recorded")).toHaveTextContent("Not recorded — not evidence of good condition");
    expect(screen.getByTestId("condition-insar")).toHaveAttribute("data-state", "no_linked_measurement");
    expect(screen.getByTestId("condition-insar-detail")).toHaveTextContent("no InSAR observation is linked to this building");
    expect(screen.getByTestId("condition-insar-rule")).toHaveTextContent("not a safety certification");
    expect(screen.queryByTestId("condition-insar-synthetic")).toBeNull();
    expect(screen.getByTestId("condition-owner-load")).toHaveTextContent("Show my owner records");
  });

  it("shows the Development data chip, with the note, only when the answer is flagged", async () => {
    await shown(publicView({}, true));
    const chip = screen.getByTestId("condition-development-data");
    expect(chip).toHaveTextContent("Development data");
    expect(within(chip).getByTitle(DEVELOPMENT_NOTE)).toBeInTheDocument();
    expect(within(chip).getByText("Development data").className).toMatch(/signal-amber/);
  });

  it("shows a recorded value with unit, source category, evidence state, provenance and limitations; unknown confidence is 'unknown'", async () => {
    const panel = await shown(publicView({ attributes: [recorded(assertion())] }));
    expect(screen.getByTestId("condition-value")).toHaveTextContent("-2.4 mm/yr");
    expect(screen.getByTestId("condition-source")).toHaveTextContent("Remote-sensing measurement");
    expect(screen.getByTestId("condition-evidence")).toHaveTextContent("Measurement — evidence states do not apply");
    expect(screen.getByTestId("condition-confidence")).toHaveTextContent("Confidence: unknown");
    expect(screen.getByTestId("condition-provenance")).toHaveTextContent("insar.sentinel1 · building summary of a PS/SBAS velocity layer");
    expect(screen.getByTestId("condition-provenance").className).not.toMatch(/signal-red/);
    expect(screen.getByTestId("condition-limitation")).toHaveTextContent("σ is the observation's, not a confidence");
    expect(screen.getByTestId("condition-not-verified")).toHaveTextContent("not verified");
    expect(panel.textContent).not.toMatch(/1\.0\b|1\.00|100\s?%/);
    expect(screen.queryByTestId("condition-conflict")).toBeNull();
  });

  it("never turns a null confidence into a number, even when the label is absent or wrong", async () => {
    const panel = await shown(publicView({ attributes: [recorded(assertion({ confidence: null, confidence_label: "1.00" }))] }));
    expect(screen.getByTestId("condition-confidence")).toHaveTextContent("Confidence: unknown");
    expect(panel.textContent).not.toMatch(/1\.0\b|1\.00|100\s?%/);
  });

  it("shows a stated confidence as the API labels it", async () => {
    await shown(publicView({ attributes: [recorded(assertion({ confidence: 0.6, confidence_label: "0.60" }))] }));
    expect(screen.getByTestId("condition-confidence")).toHaveTextContent("Confidence: 0.60");
  });

  it("shows PROVENANCE MISSING in red and the row as not verified — even if the answer claims it is verified", async () => {
    await shown(publicView({ attributes: [recorded(missingProvenance({ verified: true }))] }));
    const prov = screen.getByTestId("condition-provenance");
    expect(prov).toHaveTextContent("PROVENANCE MISSING");
    expect(prov.className).toMatch(/text-signal-red/);
    expect(screen.getByTestId("condition-assertion")).toHaveAttribute("data-verified", "false");
    expect(screen.getByTestId("condition-not-verified")).toBeInTheDocument();
    expect(screen.queryByText("Professionally verified")).toBeNull();
    expect(screen.getByTestId("condition-source")).toHaveTextContent("Source unknown");
  });

  it("marks a conflict and lists every conflicting live value", async () => {
    const current = assertion({ value: -2.4 });
    const others = [assertion({ value: -5.1, recorded_at: "2026-10-01T00:00:00Z" }), missingProvenance({ value: 0.3, recorded_at: "2026-09-01T00:00:00Z" })];
    await shown(publicView({ attributes: [recorded(current, { has_conflict: true, conflicts: others })] }));
    expect(within(screen.getByTestId("condition-conflict")).getByText("Conflict").className).toMatch(/signal-(red|amber)/);
    const values = screen.getAllByTestId("condition-conflict-value");
    expect(values).toHaveLength(2);
    expect(values[0]).toBeVisible();
    expect(values[0]).toHaveTextContent("-5.1 mm/yr");
    expect(values[1]).toHaveTextContent("0.3 mm/yr");
    expect(values[1]).toHaveTextContent("PROVENANCE MISSING");
    expect(screen.getByTestId("condition-conflicts").closest("details")).toBeNull();      // not collapsed away
  });

  it("labels simulated-only InSAR as simulated and not condition evidence", async () => {
    await shown(publicView({ remote_sensing: { insar: { state: "synthetic_only", detail: "only SIMULATED InSAR values are linked to this building: they are not observations of the real world and are not condition evidence",
      measured_observations: 0, simulated_observations: 2, dependency: "M7", rule: "InSAR measures line-of-sight ground or structure motion" } } }));
    const chip = screen.getByTestId("condition-insar-synthetic");
    expect(chip).toHaveTextContent("Simulated · not condition evidence");
    expect(within(chip).getByText("Simulated · not condition evidence").className).toMatch(/signal-amber/);
    expect(screen.getByTestId("condition-insar-detail")).toHaveTextContent("only SIMULATED InSAR values");
  });

  it("says so when the condition cannot be read, and retries", async () => {
    api.condition.mockRejectedValueOnce(new TwinApiError(503, "database_unavailable", "The service is temporarily unavailable", "req-1"));
    api.condition.mockResolvedValue(publicView());
    render(<ConditionPanel wspId={WSP} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("The building condition could not be loaded");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId("condition-disclaimer")).toBeInTheDocument();
    expect(publicCalls()).toBe(2);
    expect(ownerCalls()).toBe(0);
  });
});

describe("Building condition panel — owner scope (mocked twin API)", () => {
  beforeEach(() => { api.condition.mockReset(); api.bim.mockReset(); api.bimTile.mockReset(); });

  const asOwner = (bim: unknown = bimView()) => {
    api.condition.mockImplementation((_w: string, scope?: string) => Promise.resolve(scope === "owner" ? ownerView() : publicView()));
    if (bim instanceof Error) api.bim.mockRejectedValue(bim); else api.bim.mockResolvedValue(bim);
    api.bimTile.mockImplementation((_w: string, name: string) => Promise.resolve(
      name === "tileset.json" ? jsonBytes(bimTileset()) : name === "shell.glb" ? boxShellGlb() : slabInteriorGlb()));
  };

  it("asks for the owner scope only when the button is clicked, then shows every attribute with its history", async () => {
    asOwner();
    render(<ConditionPanel wspId={WSP} />);
    await screen.findByTestId("condition-panel");
    await new Promise((r) => setTimeout(r, 20));
    expect(ownerCalls()).toBe(0);
    expect(api.bim).not.toHaveBeenCalled();

    await userEvent.click(screen.getByTestId("condition-owner-load"));
    await screen.findByTestId("condition-owner-view");
    expect(ownerCalls()).toBe(1);
    expect(api.condition).toHaveBeenLastCalledWith(WSP, "owner");
    expect(screen.getByTestId("condition-panel")).toHaveAttribute("data-scope", "owner");
    expect(screen.getAllByTestId("condition-attribute").map((e) => e.getAttribute("data-attribute")))
      .toEqual(["insar_vertical_velocity", "roof_condition_observed", "year_built"]);
    expect(screen.getByTestId("condition-owner-submissions")).toHaveTextContent("Submissions recorded: 2");
    expect(screen.getByTestId("condition-owner-audited")).toHaveTextContent("Audited read");
    expect(screen.queryByTestId("condition-owner-load")).toBeNull();

    const roof = screen.getAllByTestId("condition-attribute")[1];
    expect(within(roof).getAllByTestId("condition-value")[0]).toHaveTextContent("minor_defects");
    expect(within(roof).getAllByTestId("condition-evidence")[0]).toHaveTextContent("Submitted — not verified");
    expect(within(roof).getAllByTestId("condition-source")[0]).toHaveTextContent("Owner-submitted assertion");
    const history = within(roof).getByTestId("condition-history");
    expect(history.tagName).toBe("DETAILS");
    expect(history).toHaveTextContent("including superseded (2)");
    const entries = within(history).getAllByTestId("condition-history-entry");
    expect(entries).toHaveLength(2);
    expect(entries[1]).toHaveTextContent("no_defects_seen");
    expect(entries[1]).toHaveTextContent("Superseded");
    expect(within(entries[1]).getByTestId("condition-superseded-at")).toHaveTextContent("2026-12-01 09:30 UTC");
    expect(entries[1]).toHaveTextContent("2025-06-10 08:00 UTC");
    // an attribute the owner has not recorded is still listed, as not recorded
    expect(within(screen.getAllByTestId("condition-attribute")[2]).getByTestId("condition-not-recorded")).toBeInTheDocument();
    expect(screen.getByTestId("condition-disclaimer")).toHaveTextContent(DISCLAIMER);
  });

  it("answers a 403 with a neutral note: no error banner, no owner data, no BIM request", async () => {
    await shown();
    await userEvent.click(screen.getByTestId("condition-owner-load"));
    const note = await screen.findByTestId("condition-owner-forbidden");
    expect(note).toHaveTextContent(OWNER_FORBIDDEN_NOTE);
    expect(note).toHaveTextContent("Owners submit and review them in Weespas (property → Building condition & BIM).");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(note.className).not.toMatch(/signal-red/);
    expect(screen.queryByTestId("condition-owner-view")).toBeNull();
    expect(screen.queryByTestId("condition-history")).toBeNull();
    expect(screen.queryByTestId("bim-block")).toBeNull();
    expect(api.bim).not.toHaveBeenCalled();
    expect(screen.getByTestId("condition-panel")).toHaveAttribute("data-scope", "public");
    expect(screen.getAllByTestId("condition-attribute")).toHaveLength(1);
    expect(screen.queryByTestId("condition-owner-load")).toBeNull();           // no way to keep logging denials
    expect(ownerCalls()).toBe(1);
  });

  it("offers a retry when the owner path answers 503", async () => {
    let n = 0;
    api.condition.mockImplementation((_w: string, scope?: string) => scope !== "owner" ? Promise.resolve(publicView())
      : n++ === 0 ? Promise.reject(new TwinApiError(503, "owner_path_unavailable", "The owner path is not configured on this instance", "req-503")) : Promise.resolve(ownerView()));
    api.bim.mockResolvedValue(bimView({ current: null, current_product_uid: null, products: [], tiles: null }));
    render(<ConditionPanel wspId={WSP} />);
    await userEvent.click(await screen.findByTestId("condition-owner-load"));
    const note = await screen.findByTestId("condition-owner-unavailable");
    expect(note).toHaveTextContent("The owner path is not configured on this instance");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByTestId("condition-owner-view")).toBeNull();
    await userEvent.click(screen.getByTestId("condition-owner-retry"));
    await screen.findByTestId("condition-owner-view");
    expect(ownerCalls()).toBe(2);
    expect(await screen.findByTestId("bim-none")).toHaveTextContent("No accepted BIM model is on record");
    expect(screen.queryByTestId("bim-show-model")).toBeNull();
  });

  it("shows the BIM model record after the owner load: facts, provenance, every limitation, and the other submissions with their reasons", async () => {
    asOwner();
    render(<ConditionPanel wspId={WSP} />);
    await userEvent.click(await screen.findByTestId("condition-owner-load"));
    const block = await screen.findByTestId("bim-block");
    expect(api.bim).toHaveBeenCalledTimes(1);
    expect(api.bim).toHaveBeenCalledWith(WSP);
    expect(block).toHaveTextContent("Owner-only · not public");
    expect(screen.queryByTestId("bim-development-data")).toBeNull();
    expect(screen.getByTestId("bim-schema")).toHaveTextContent("IFC4");
    expect(screen.getByTestId("bim-storeys")).toHaveTextContent("2");
    expect(screen.getByTestId("bim-exterior")).toHaveTextContent("6");
    expect(screen.getByTestId("bim-interior")).toHaveTextContent("3");
    expect(screen.getByTestId("bim-converter")).toHaveTextContent("PE twin/bim 1.0.0");
    expect(screen.getByTestId("bim-provenance")).toHaveTextContent("owner.bim_ifc · IFC validated against pe-bim-ifc-profile/1 and converted to 3D Tiles");
    const limits = screen.getAllByTestId("bim-limitation");
    expect(limits.map((l) => l.textContent)).toEqual(BIM_LIMITATIONS);
    const others = screen.getAllByTestId("bim-product");
    expect(others.map((o) => o.getAttribute("data-status"))).toEqual(["rejected", "quarantined"]);
    expect(within(others[0]).getByTestId("bim-product-reason")).toHaveTextContent("The file has no georeferencing");
    expect(within(others[1]).getByTestId("bim-product-reason")).toHaveTextContent("do not match the declared SHA-256");
    expect(api.bimTile).not.toHaveBeenCalled();                                  // no geometry before the click
  });

  it("flags a development BIM product, and shows PROVENANCE MISSING for a product without provenance", async () => {
    asOwner(bimView({ current: bimProduct({ development_data: true, provenance: { state: "PROVENANCE MISSING", present: false } }) }, true));
    render(<ConditionPanel wspId={WSP} />);
    await userEvent.click(await screen.findByTestId("condition-owner-load"));
    expect(await screen.findByTestId("bim-development-data")).toHaveTextContent("Development data");
    expect(screen.getByTestId("bim-provenance")).toHaveTextContent("PROVENANCE MISSING");
    expect(screen.getByTestId("bim-provenance").querySelector("span")!.className).toMatch(/text-signal-red/);
  });

  it("keeps the owner records and says so when the BIM record cannot be read", async () => {
    asOwner(new TwinApiError(503, "bim_unavailable", "BIM ingestion is not configured on this instance (TWIN_BIM_ROOT)"));
    render(<ConditionPanel wspId={WSP} />);
    await userEvent.click(await screen.findByTestId("condition-owner-load"));
    expect(await screen.findByTestId("bim-unavailable")).toHaveTextContent("BIM ingestion is not configured");
    expect(screen.getByTestId("condition-owner-view")).toBeInTheDocument();
    expect(screen.queryByTestId("bim-block")).toBeNull();
  });

  it("fetches the model files only on 'Show BIM model', once, and draws shell and interior as a labelled wireframe", async () => {
    asOwner();
    render(<ConditionPanel wspId={WSP} />);
    await userEvent.click(await screen.findByTestId("condition-owner-load"));
    const show = await screen.findByTestId("bim-show-model");
    expect(show).toHaveTextContent("Show BIM model");
    await new Promise((r) => setTimeout(r, 20));
    expect(api.bimTile).not.toHaveBeenCalled();
    expect(screen.queryByTestId("bim-preview")).toBeNull();

    await userEvent.click(show);
    const preview = await screen.findByTestId("bim-preview");
    expect(api.bimTile.mock.calls.map((c) => c[1])).toEqual(["tileset.json", "shell.glb", "interior.glb"]);
    expect(api.bimTile.mock.calls.every((c) => c[0] === WSP)).toBe(true);
    expect(screen.getByTestId("bim-model-label")).toHaveTextContent("Owner BIM model — owner-only, not surveyed");
    expect(within(preview).queryByText("Development data")).toBeNull();
    expect(screen.getByTestId("bim-preview-shell")).toHaveAttribute("data-edges", "12");
    expect(screen.getByTestId("bim-preview-interior")).toHaveAttribute("data-edges", "4");
    expect(screen.getByTestId("bim-preview-shell").getAttribute("stroke")).not.toBe(screen.getByTestId("bim-preview-interior").getAttribute("stroke"));
    expect(screen.getByTestId("bim-legend-shell")).toHaveTextContent("Exterior shell · 1 element · 12 triangles");
    expect(screen.getByTestId("bim-legend-interior")).toHaveTextContent("Interior · 1 element · 2 triangles");
    expect(screen.getByTestId("bim-preview-note")).toHaveTextContent("10.0 m east–west × 8.0 m north–south × 6.0 m high");
    expect(screen.getByTestId("bim-preview-note")).toHaveTextContent("not checked against a survey");
    expect(screen.getByTestId("bim-preview-note")).toHaveTextContent("It is not drawn on the map");

    const shellPath = screen.getByTestId("bim-preview-shell").getAttribute("d");
    await userEvent.click(screen.getByTestId("bim-interior-toggle"));
    expect(screen.queryByTestId("bim-preview-interior")).toBeNull();
    expect(screen.getByTestId("bim-preview")).toHaveAttribute("data-interior", "hidden");
    expect(screen.getByTestId("bim-preview-shell").getAttribute("d")).toBe(shellPath);
    await userEvent.click(screen.getByTestId("bim-rotate-right"));
    expect(screen.getByTestId("bim-preview")).toHaveAttribute("data-azimuth", "60");
    expect(screen.getByTestId("bim-preview-shell").getAttribute("d")).not.toBe(shellPath);

    // hiding and showing again reads nothing again (every tile fetch is an audited read)
    await userEvent.click(screen.getByTestId("bim-show-model"));
    expect(screen.queryByTestId("bim-preview")).toBeNull();
    await userEvent.click(screen.getByTestId("bim-show-model"));
    expect(await screen.findByTestId("bim-preview")).toBeInTheDocument();
    expect(api.bimTile).toHaveBeenCalledTimes(3);
  });

  it("does not ask for interior.glb when the product has none, and labels a development model", async () => {
    asOwner(bimView({ tiles: { tileset: `/v1/assets/${WSP}/bim/tiles/tileset.json`, files: ["shell.glb", "tileset.json"] } }, true));
    api.bimTile.mockImplementation((_w: string, name: string) => Promise.resolve(name === "tileset.json" ? jsonBytes(bimTileset(["shell.glb"])) : boxShellGlb()));
    render(<ConditionPanel wspId={WSP} />);
    await userEvent.click(await screen.findByTestId("condition-owner-load"));
    await userEvent.click(await screen.findByTestId("bim-show-model"));
    const preview = await screen.findByTestId("bim-preview");
    expect(api.bimTile.mock.calls.map((c) => c[1])).toEqual(["tileset.json", "shell.glb"]);
    expect(within(preview).getByText("Development data")).toBeInTheDocument();
    expect(screen.queryByTestId("bim-interior-toggle")).toBeNull();
    expect(preview).toHaveAttribute("data-interior", "none");
  });

  it("draws nothing from a file it does not understand, and says why", async () => {
    asOwner();
    api.bimTile.mockImplementation((_w: string, name: string) => Promise.resolve(name === "tileset.json" ? jsonBytes(bimTileset()) : boxShellGlb({ format: "pe-m6-lod1-tileset/4" })));
    render(<ConditionPanel wspId={WSP} />);
    await userEvent.click(await screen.findByTestId("condition-owner-load"));
    await userEvent.click(await screen.findByTestId("bim-show-model"));
    expect(await screen.findByTestId("bim-model-error")).toHaveTextContent("tile format pe-m6-lod1-tileset/4 is not pe-bim-ifc-tileset/1");
    expect(screen.queryByTestId("bim-preview")).toBeNull();
  });

  it("starts again from the public scope when another building is selected", async () => {
    asOwner();
    const { rerender } = render(<ConditionPanel wspId={WSP} />);
    await userEvent.click(await screen.findByTestId("condition-owner-load"));
    await screen.findByTestId("condition-owner-view");
    const other = "wsp:building:01JSYNTHET1CC0ND1T10N00002";
    rerender(<ConditionPanel wspId={other} />);
    await waitFor(() => expect(screen.getByTestId("condition-panel")).toHaveAttribute("data-wsp", other));
    expect(screen.getByTestId("condition-panel")).toHaveAttribute("data-scope", "public");
    expect(screen.getByTestId("condition-owner-load")).toBeInTheDocument();
    expect(screen.queryByTestId("bim-block")).toBeNull();
    expect(api.condition.mock.calls.filter((c) => c[0] === other && c[1] === "owner")).toHaveLength(0);
  });
});
