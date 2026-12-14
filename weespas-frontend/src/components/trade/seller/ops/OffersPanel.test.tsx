// OffersPanel: the branch's offers with the state the SERVER gives each, a form that creates one (percent,
// or an amount in integer cents; whole shop / item / variant), ending and renaming — every control offered
// only where the backend's introspection allows it, and no price worked out on this screen.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";

vi.mock("../../../../api/shopOperations", async (importOriginal) => {
  const { mockShopOpsApi } = await import("../../../../test-utils/shopOpsMock");
  return mockShopOpsApi(await importOriginal<typeof import("../../../../api/shopOperations")>());
});
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import * as ops from "../../../../api/shopOperations";
import type { PermissionsMineOut } from "../../../../api/governance";
import { formatWhen } from "../team/teamText";
import { SHOP_OPS_NETWORK_FUNCTIONS } from "../../../../test-utils/shopOpsMock";
import { MANAGER, OWNER, SESSION, SHOP, renderTeam } from "../../../../test-utils/governanceHarness";
import { ITEM, VARIANT, catalogueItem, offer, opsPermissions, opsRefusal, page, variant } from "../../../../test-utils/shopOpsHarness";
import OffersPanel from "./OffersPanel";

const listOffers = vi.mocked(ops.listOffers);
const listCatalogue = vi.mocked(ops.listCatalogue);
const createOffer = vi.mocked(ops.createOffer);
const updateOffer = vi.mocked(ops.updateOffer);
const endOffer = vi.mocked(ops.endOffer);

const WRITES = [createOffer, updateOffer, endOffer];
const READ_ONLY = opsPermissions("manager", { "catalogue.discount.manage": "denied" });
const OFFER = "offer-1";
/** What the form's `datetime-local` text is as an instant (this device's clock — the same conversion the
 *  browser field implies). */
const instant = (local: string) => new Date(local).toISOString();
const ENDS = "2026-12-31T23:59";
const STARTS = "2026-12-24T08:00";

function renderPanel(mine: PermissionsMineOut = opsPermissions("owner"), me: string | null = null) {
  return renderTeam(<OffersPanel session={SESSION} shopId={SHOP} mine={mine} me={me} />);
}

const noOpsCall = () => {
  for (const name of SHOP_OPS_NETWORK_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
};
const noWrite = () => { for (const fn of WRITES) expect(fn).not.toHaveBeenCalled(); };
const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });

const offerForm = () => within(screen.getByRole("form", { name: "New offer" }));
const retimeForm = () => within(screen.getByRole("form", { name: "Rename or re-time the offer" }));
const rowCells = (row: HTMLElement) => [within(row).getByRole("rowheader"), ...within(row).getAllByRole("cell")].slice(0, 5).map((c) => c.textContent);

/** Render, wait for the list and for the catalogue the scope picker is filled from. */
async function ready(mine?: PermissionsMineOut, me: string | null = null) {
  renderPanel(mine, me);
  await screen.findByTestId("offers-table");
  await offerForm().findByRole("option", { name: "T-shirt" });
}

beforeEach(() => {
  vi.resetAllMocks();
  listOffers.mockResolvedValue({ offers: [offer()] });
  listCatalogue.mockResolvedValue(page("items", [
    catalogueItem({ history: null, has_variants: true, variants: [variant(), variant({ id: "var-2", name: "L / Red", is_active: false, stock_qty: 0 })] }),
    catalogueItem({ id: "item-2", title: "Kanga", history: null }),
  ]));
});

describe("OffersPanel — the list", () => {
  it("an Owner: each offer with its terms, scope, window, creator and the state the service gave it", async () => {
    listOffers.mockResolvedValue({ offers: [
      offer(),
      offer({ id: "offer-2", name: "Blue tee 50 off", kind: "amount", percent_off: null, amount_off_cents: 5050, scope: "variant",
        listing_id: ITEM, variant_id: VARIANT, state: "scheduled", created_by: MANAGER }),
      offer({ id: "offer-3", name: "Kanga week", scope: "listing", listing_id: "item-2", state: "expired" }),
      offer({ id: "offer-4", name: "Stopped early", state: "ended", ended_by: OWNER, ended_at: "2026-12-05T10:00:00Z" }),
    ] });
    await ready(undefined, OWNER);
    expect(listOffers.mock.calls).toStrictEqual([[SESSION, SHOP, undefined]]);
    const table = screen.getByRole("table", { name: "Offers of this branch" });
    const rows = within(table).getAllByTestId("offer-row");
    expect(rows.map((r) => r.getAttribute("data-state"))).toEqual(["active", "scheduled", "expired", "ended"]);
    const window = `${formatWhen("2026-12-01T00:00:00Z")} → ${formatWhen("2026-12-31T20:59:59Z")}`;
    expect(rowCells(rows[0])).toEqual(["December 10%10% off", "Whole shop", window, "Active", `${OWNER} (you)`]);
    expect(rowCells(rows[1])).toEqual(["Blue tee 50 offKES 50.50 off", "T-shirt — M / Blue", window, "Scheduled", MANAGER]);
    expect(rowCells(rows[2])).toEqual(["Kanga week10% off", "Kanga", window, "Expired", `${OWNER} (you)`]);
    expect(rowCells(rows[3])).toEqual(["Stopped early10% off", "Whole shop", window, `Endedended ${formatWhen("2026-12-05T10:00:00Z")}`, `${OWNER} (you)`]);

    // Ending and renaming are offered for a scheduled or active offer only.
    for (const name of ["December 10%", "Blue tee 50 off"]) {
      expect(screen.getByRole("button", { name: `Rename / re-time ${name}` })).toBeEnabled();
      expect(screen.getByRole("button", { name: `End now ${name}` })).toBeEnabled();
    }
    expect(within(rows[2]).queryByRole("button")).not.toBeInTheDocument();
    expect(within(rows[3]).queryByRole("button")).not.toBeInTheDocument();
    expect(screen.getByText(/offers never\s+stack/)).toBeInTheDocument();
    noWrite();
  });

  it("an offer on an item the catalogue page does not carry is named by its ids, not guessed", async () => {
    listOffers.mockResolvedValue({ offers: [offer({ scope: "variant", listing_id: "item-77", variant_id: "var-9" })] });
    await ready();
    expect(rowCells(screen.getByTestId("offer-row"))[1]).toBe("Item item-77 — variant var-9");
  });

  it("the state filter asks the service for that state; no offers in it is said", async () => {
    await ready();
    listOffers.mockResolvedValue({ offers: [] });
    const filter = screen.getByRole("combobox", { name: /^State/ });
    expect(within(filter).getAllByRole("option").map((o) => o.textContent)).toEqual(["Any", "Scheduled", "Active", "Expired", "Ended"]);
    type(filter, "ended");
    expect(await screen.findByTestId("offers-empty")).toHaveTextContent("No offers in state “Ended”.");
    expect(listOffers).toHaveBeenLastCalledWith(SESSION, SHOP, "ended");
    expect(screen.queryByTestId("offers-table")).not.toBeInTheDocument();
  });

  it("no offers at all: said, the form still offered", async () => {
    listOffers.mockResolvedValue({ offers: [] });
    renderPanel();
    expect(await screen.findByTestId("offers-empty")).toHaveTextContent(/^No offers\.$/);
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create offer" })).toBeEnabled();
  });
});

describe("OffersPanel — creating an offer", () => {
  it("the form's controls are reachable by name; archived variants are not offered as a scope", async () => {
    await ready();
    const form = offerForm();
    expect(form.getByLabelText("Name")).toHaveValue("");
    expect(form.getByLabelText("Kind")).toHaveValue("percent");
    expect(form.getByLabelText("Percent (1–95)")).toHaveValue(null);
    expect(form.getByLabelText(/^Starts/)).toHaveValue("");
    expect(form.getByLabelText("Ends")).toHaveValue("");
    expect(within(form.getByLabelText("Applies to")).getAllByRole("option").map((o) => o.textContent)).toEqual(
      ["The whole shop", "T-shirt", "T-shirt — M / Blue", "Kanga"],
    );
    // The scope picker is filled from the member catalogue route.
    expect(listCatalogue).toHaveBeenCalledWith(SESSION, SHOP, { status: undefined, limit: 50, cursor: undefined });
  });

  it("a percent offer on the whole shop: {name, kind, percent_off, ends_at} and no scope key", async () => {
    createOffer.mockResolvedValue(offer({ id: "offer-9", name: "Festive 15%", percent_off: 15 }));
    await ready();
    const form = offerForm();
    type(form.getByLabelText("Name"), "Festive 15%");
    type(form.getByLabelText("Percent (1–95)"), "15");
    type(form.getByLabelText("Ends"), ENDS);
    fireEvent.click(form.getByRole("button", { name: "Create offer" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Offer created."));
    expect(createOffer.mock.calls).toStrictEqual([[SESSION, SHOP, {
      name: "Festive 15%", kind: "percent", percent_off: 15, ends_at: instant(ENDS),
    }]]);
    expect(offerForm().getByLabelText("Name")).toHaveValue("");
    expect(offerForm().getByLabelText("Ends")).toHaveValue("");
    expect(screen.queryByTestId("ops-refusal")).not.toBeInTheDocument();
  });

  it("an amount offer on one item, with a start: the amount in integer cents, listing_id, starts_at", async () => {
    createOffer.mockResolvedValue(offer({ id: "offer-9" }));
    await ready();
    const form = offerForm();
    type(form.getByLabelText("Name"), "Kanga 50 off");
    type(form.getByLabelText("Kind"), "amount");
    expect(form.queryByLabelText("Percent (1–95)")).not.toBeInTheDocument();
    type(form.getByLabelText("Amount off (KES)"), "50.50");
    type(form.getByLabelText("Applies to"), "item-2");
    type(form.getByLabelText(/^Starts/), STARTS);
    type(form.getByLabelText("Ends"), ENDS);
    fireEvent.click(form.getByRole("button", { name: "Create offer" }));
    await waitFor(() => expect(createOffer).toHaveBeenCalled());
    expect(createOffer.mock.calls).toStrictEqual([[SESSION, SHOP, {
      name: "Kanga 50 off", kind: "amount", amount_off_cents: 5050, listing_id: "item-2", starts_at: instant(STARTS), ends_at: instant(ENDS),
    }]]);
  });

  it("an offer on one variant: listing_id and variant_id", async () => {
    createOffer.mockResolvedValue(offer({ id: "offer-9" }));
    await ready();
    const form = offerForm();
    type(form.getByLabelText("Name"), "Blue tee 20%");
    type(form.getByLabelText("Percent (1–95)"), "20");
    fireEvent.change(form.getByLabelText("Applies to"), {
      target: { value: (form.getByRole("option", { name: "T-shirt — M / Blue" }) as HTMLOptionElement).value },
    });
    type(form.getByLabelText("Ends"), ENDS);
    fireEvent.click(form.getByRole("button", { name: "Create offer" }));
    await waitFor(() => expect(createOffer).toHaveBeenCalled());
    expect(createOffer.mock.calls).toStrictEqual([[SESSION, SHOP, {
      name: "Blue tee 20%", kind: "percent", percent_off: 20, listing_id: ITEM, variant_id: VARIANT, ends_at: instant(ENDS),
    }]]);
  });

  it("changing the kind empties the value, so a percentage is never sent as an amount", async () => {
    await ready();
    type(offerForm().getByLabelText("Percent (1–95)"), "15");
    type(offerForm().getByLabelText("Kind"), "amount");
    expect(offerForm().getByLabelText("Amount off (KES)")).toHaveValue(null);
  });

  it("without an end nothing is sent", async () => {
    await ready();
    type(offerForm().getByLabelText("Name"), "Festive 15%");
    type(offerForm().getByLabelText("Percent (1–95)"), "15");
    fireEvent.submit(screen.getByTestId("offer-form"));
    expect(await screen.findByText("Give the end (and the start, if any) as a date and time.")).toHaveAttribute("role", "alert");
    noWrite();
  });

  it("the created offer is listed with the state the service returns for it", async () => {
    const created = offer({ id: "offer-9", name: "New year", state: "scheduled", starts_at: "2027-01-01T00:00:00Z", ends_at: "2027-01-07T00:00:00Z" });
    createOffer.mockImplementation(async () => { listOffers.mockResolvedValue({ offers: [created, offer()] }); return created; });
    await ready();
    type(offerForm().getByLabelText("Name"), "New year");
    type(offerForm().getByLabelText("Percent (1–95)"), "10");
    type(offerForm().getByLabelText("Ends"), "2027-01-07T00:00");
    fireEvent.click(offerForm().getByRole("button", { name: "Create offer" }));
    await waitFor(() => expect(screen.getAllByTestId("offer-row").map((r) => r.getAttribute("data-state"))).toEqual(["scheduled", "active"]));
    expect(screen.getAllByTestId("offer-row")[0]).toHaveTextContent("New year");
  });

  it.each([
    [422, "offer-window-invalid", "Not created. The offer must end after it starts, within 366 days."],
    [422, "offer-value-invalid", "Not created. Give exactly the value of the chosen kind: a percentage (1–95) or an amount."],
    [409, "offer-limit", "Not created. This shop already has the most offers the service allows."],
    [404, "item-not-found", "Not created. That item is not in this shop (or is not available)."],
  ])("%i %s: the refusal in the form, no toast, what was typed is kept", async (status, code, text) => {
    createOffer.mockRejectedValue(opsRefusal(status, code));
    await ready();
    type(offerForm().getByLabelText("Name"), "Festive 15%");
    type(offerForm().getByLabelText("Percent (1–95)"), "15");
    type(offerForm().getByLabelText("Ends"), ENDS);
    fireEvent.click(offerForm().getByRole("button", { name: "Create offer" }));
    const alert = await offerForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent(text);
    expect(screen.getAllByTestId("ops-refusal")).toHaveLength(1);
    expect(toast.success).not.toHaveBeenCalled();
    expect(offerForm().getByLabelText("Name")).toHaveValue("Festive 15%");
    expect(screen.getAllByTestId("offer-row")).toHaveLength(1);
  });

  it("403 permission-denied names the permission the backend refused", async () => {
    createOffer.mockRejectedValue(opsRefusal(403, "permission-denied", {}, "catalogue.discount.manage"));
    await ready();
    type(offerForm().getByLabelText("Name"), "Festive 15%");
    type(offerForm().getByLabelText("Percent (1–95)"), "15");
    type(offerForm().getByLabelText("Ends"), ENDS);
    fireEvent.click(offerForm().getByRole("button", { name: "Create offer" }));
    const alert = await offerForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "permission-denied");
    expect(alert).toHaveTextContent("Not created. Your role does not allow this (permission: catalogue.discount.manage).");
    expect(toast.success).not.toHaveBeenCalled();
  });
});

describe("OffersPanel — ending and renaming", () => {
  it("End now: POST …/offers/{id}/end; the state shown afterwards is the service's", async () => {
    const ended = offer({ state: "ended", ended_by: OWNER, ended_at: "2026-12-07T09:31:00Z" });
    endOffer.mockImplementation(async () => { listOffers.mockResolvedValue({ offers: [ended] }); return ended; });
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "End now December 10%" }));
    fireEvent.click(screen.getByTestId("offer-end-confirm"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Offer ended."));
    expect(endOffer.mock.calls).toStrictEqual([[SESSION, SHOP, OFFER]]);
    expect(updateOffer).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByTestId("offer-row")).toHaveAttribute("data-state", "ended"));
    expect(screen.getByTestId("offer-row")).toHaveTextContent(`ended ${formatWhen("2026-12-07T09:31:00Z")}`);
    expect(screen.queryByRole("button", { name: "End now December 10%" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Rename / re-time December 10%" })).not.toBeInTheDocument();
  });

  it("409 offer-ended on End: the refusal, no toast, the row keeps the state the service last gave", async () => {
    endOffer.mockRejectedValue(opsRefusal(409, "offer-ended"));
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "End now December 10%" }));
    fireEvent.click(screen.getByTestId("offer-end-confirm"));
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "offer-ended");
    expect(alert).toHaveTextContent("Nothing was changed. This offer has ended and can no longer be changed.");
    expect(offerForm().queryByTestId("ops-refusal")).not.toBeInTheDocument();
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.getByTestId("offer-row")).toHaveAttribute("data-state", "active");
  });

  it("renaming: PATCH …/offers/{id} with the name; the form closes on success", async () => {
    updateOffer.mockResolvedValue(offer({ name: "Festive 10%" }));
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "Rename / re-time December 10%" }));
    expect(retimeForm().getByLabelText("Name")).toHaveValue("December 10%");
    expect(retimeForm().getByLabelText(/^New end/)).toHaveValue("");
    type(retimeForm().getByLabelText("Name"), "Festive 10%");
    fireEvent.click(retimeForm().getByRole("button", { name: "Save" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Offer saved."));
    expect(updateOffer.mock.calls).toStrictEqual([[SESSION, SHOP, OFFER, { name: "Festive 10%" }]]);
    expect(endOffer).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole("form", { name: "Rename or re-time the offer" })).not.toBeInTheDocument());
  });

  it("a new end is sent as ends_at — never a value or a scope", async () => {
    updateOffer.mockResolvedValue(offer());
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "Rename / re-time December 10%" }));
    type(retimeForm().getByLabelText(/^New end/), "2027-01-15T18:00");
    fireEvent.click(retimeForm().getByRole("button", { name: "Save" }));
    await waitFor(() => expect(updateOffer).toHaveBeenCalled());
    expect(updateOffer.mock.calls).toStrictEqual([[SESSION, SHOP, OFFER, { name: "December 10%", ends_at: instant("2027-01-15T18:00") }]]);
    // The value and the scope of an offer cannot be edited: the form has no field for them.
    expect(screen.queryByRole("form", { name: "Rename or re-time the offer" })?.querySelector("select")).toBeFalsy();
  });

  it("Cancel puts the form away and sends nothing", async () => {
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "Rename / re-time December 10%" }));
    type(retimeForm().getByLabelText("Name"), "Other");
    fireEvent.click(retimeForm().getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("form", { name: "Rename or re-time the offer" })).not.toBeInTheDocument();
    await Promise.resolve();
    noWrite();
  });

  it.each([
    [409, "offer-ended", "Nothing was changed. This offer has ended and can no longer be changed."],
    [422, "offer-window-invalid", "Nothing was changed. The offer must end after it starts, within 366 days."],
    [404, "offer-not-found", "Nothing was changed. That offer is not in this shop."],
  ])("renaming refused (%i %s): the refusal, no toast, the form stays open with what was typed", async (status, code, text) => {
    updateOffer.mockRejectedValue(opsRefusal(status, code));
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "Rename / re-time December 10%" }));
    type(retimeForm().getByLabelText("Name"), "Festive 10%");
    fireEvent.click(retimeForm().getByRole("button", { name: "Save" }));
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent(text);
    expect(toast.success).not.toHaveBeenCalled();
    expect(retimeForm().getByLabelText("Name")).toHaveValue("Festive 10%");
    expect(screen.getByTestId("offer-row")).toHaveTextContent("December 10%");
  });
});

describe("OffersPanel — refused by the introspection", () => {
  it("may not read the storefront: the refusal is the panel and nothing is requested", async () => {
    renderPanel(opsPermissions("manager", { "shop_profile.storefront.read": "denied" }));
    const refused = screen.getByTestId("ops-not-allowed");
    expect(refused).toHaveAttribute("data-permission", "shop_profile.storefront.read");
    expect(refused).toHaveTextContent("your role here (Manager) does not include seeing this branch’s offers. Nothing was requested.");
    expect(screen.queryByTestId("offers-panel")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    await Promise.resolve();
    noOpsCall();
  });

  it("a Staff member (every permission denied): not allowed, nothing requested", async () => {
    renderPanel(opsPermissions("staff"));
    expect(screen.getAllByTestId("ops-not-allowed")).toHaveLength(1);
    expect(screen.getByTestId("ops-not-allowed")).toHaveTextContent("your role here (Staff) does not include");
    expect(screen.queryByTestId("offers-panel")).not.toBeInTheDocument();
    await Promise.resolve();
    noOpsCall();
  });

  it("may read but not manage offers: the list with its states — no form, no End, no rename, and the catalogue is not asked for", async () => {
    listOffers.mockResolvedValue({ offers: [offer(), offer({ id: "offer-2", name: "Later", state: "scheduled" })] });
    renderPanel(READ_ONLY);
    const table = await screen.findByTestId("offers-table");
    const rows = within(table).getAllByTestId("offer-row");
    expect(rows.map((r) => r.getAttribute("data-state"))).toEqual(["active", "scheduled"]);
    expect(rowCells(rows[0]).slice(0, 2)).toEqual(["December 10%10% off", "Whole shop"]);
    expect(within(rows[0]).getAllByRole("cell")).toHaveLength(4); // no actions column

    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Applies to")).not.toBeInTheDocument();
    const refused = screen.getByTestId("ops-not-allowed");
    expect(refused).toHaveAttribute("data-permission", "catalogue.discount.manage");
    expect(refused).toHaveTextContent("your role here (Manager) does not include creating or ending offers. Nothing was requested.");
    await Promise.resolve();
    expect(listCatalogue).not.toHaveBeenCalled();
    noWrite();
  });
});

describe("OffersPanel — loading and load errors", () => {
  it("while the offers are being read: a status line, no table", () => {
    listOffers.mockReturnValue(new Promise(() => undefined));
    renderPanel();
    expect(screen.getByRole("status")).toHaveTextContent("Loading the offers…");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("offers-empty")).not.toBeInTheDocument();
  });

  it.each([
    [503, "unavailable", "Couldn’t load the offers. The service cannot confirm your session right now. Try again in a moment."],
    [404, "not-found", "Couldn’t load the offers. Nothing to show here."],
  ])("the read is refused (%i %s): the refusal, no table and no “no offers” claim", async (status, code, text) => {
    listOffers.mockRejectedValue(opsRefusal(status, code));
    renderPanel();
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent(text);
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("offers-empty")).not.toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(listOffers).toHaveBeenCalledTimes(1);
    noWrite();
  });
});
