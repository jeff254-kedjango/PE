// BranchPanel: the branch as the member route returns it, the three forms offered only where the backend's
// introspection allows them, each save sending ONLY the changed fields, and a refusal shown in its own form.
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, screen, fireEvent, waitFor, within } from "@testing-library/react";

vi.mock("../../../../api/shopOperations", async (importOriginal) => {
  const { mockShopOpsApi } = await import("../../../../test-utils/shopOpsMock");
  return mockShopOpsApi(await importOriginal<typeof import("../../../../api/shopOperations")>());
});
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import * as ops from "../../../../api/shopOperations";
import type { PermissionsMineOut } from "../../../../api/governance";
import { CATEGORY_SLUGS, categoryLabel } from "../../../../utils/categories";
import { SHOP_OPS_NETWORK_FUNCTIONS } from "../../../../test-utils/shopOpsMock";
import { SESSION, SHOP, renderTeam } from "../../../../test-utils/governanceHarness";
import { branch, openingStatus, opsPermissions, opsRefusal } from "../../../../test-utils/shopOpsHarness";
import BranchPanel from "./BranchPanel";

const getBranch = vi.mocked(ops.getBranch);
const updateProfile = vi.mocked(ops.updateBranchProfile);
const updateLocation = vi.mocked(ops.updateBranchLocation);
const updateSettings = vi.mocked(ops.updateShopSettings);

const WRITES = [updateProfile, updateLocation, updateSettings];

function renderPanel(mine: PermissionsMineOut = opsPermissions("owner")) {
  return renderTeam(<BranchPanel session={SESSION} shopId={SHOP} mine={mine} />);
}

const noOpsCall = () => {
  for (const name of SHOP_OPS_NETWORK_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
};
const noWrite = () => { for (const fn of WRITES) expect(fn).not.toHaveBeenCalled(); };
const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });

const profileForm = () => within(screen.getByRole("form", { name: "Profile" }));
const locationForm = () => within(screen.getByRole("form", { name: "Where to find the shop" }));
const settingsForm = () => within(screen.getByRole("form", { name: "Settings" }));

beforeEach(() => {
  vi.resetAllMocks();
  getBranch.mockResolvedValue(branch());
});

afterEach(() => {
  vi.useRealTimers();
});

describe("BranchPanel — what a permitted member sees", () => {
  it("an Owner: the branch as returned by the member route, every control reachable by its name", async () => {
    renderPanel();
    expect(await screen.findByRole("heading", { name: "Branch" })).toBeInTheDocument();
    expect(getBranch.mock.calls).toStrictEqual([[SESSION, SHOP]]);

    expect(screen.getByLabelText("Shop name")).toHaveValue("Mama Mboga Kiambu");
    expect(screen.getByLabelText(/^Public contact/)).toHaveValue("0700 000000");
    expect(screen.getByLabelText("Shop category")).toHaveValue("");
    expect(screen.getByLabelText(/^About/)).toHaveValue("Fresh every morning");
    expect(screen.getByText("/shop/@mama-mboga")).toBeInTheDocument();

    expect(screen.getByLabelText("Floor")).toHaveValue("1");
    expect(screen.getByLabelText("Unit")).toHaveValue("B4");
    expect(screen.getByLabelText("Shop number")).toHaveValue("");
    expect(screen.getByLabelText("Entrance")).toHaveValue("North gate");
    expect(screen.getByLabelText("Directions inside the building")).toHaveValue("");
    expect(screen.getByTestId("branch-building")).toHaveTextContent(
      "Map point: mapped. Building: wsp:building:1 (linked). The point and the building are not changed here.",
    );

    expect(screen.getByLabelText(/^Timezone/)).toHaveValue("Africa/Nairobi");
    expect(screen.getByLabelText(/^Preparation time/)).toHaveValue(20);
    expect(screen.getByRole("checkbox", { name: "Collection offered" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Delivery offered" })).not.toBeChecked();

    for (const name of ["Save profile", "Save location details", "Save settings"]) {
      expect(screen.getByRole("button", { name })).toBeEnabled();
    }
    for (const field of screen.getAllByRole("textbox")) expect(field).toBeEnabled();
    expect(screen.queryByTestId("ops-refusal")).not.toBeInTheDocument();
    noWrite();
  });

  it("a Manager is offered the same forms", async () => {
    renderPanel(opsPermissions("manager"));
    expect(await screen.findByRole("button", { name: "Save profile" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Save location details" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Save settings" })).toBeEnabled();
  });

  it("an unclaimed handle, no linked building and no preparation time are said as that", async () => {
    const b = branch();
    getBranch.mockResolvedValue(branch({
      profile: { ...b.profile, handle: null },
      location: { ...b.location, location_status: "unmapped", wsp_id: null, building_identity_status: null },
      settings: { ...b.settings, preparation_minutes: null },
    }));
    renderPanel();
    expect(await screen.findByText(/Shareable address: not claimed/)).toBeInTheDocument();
    expect(screen.getByTestId("branch-building")).toHaveTextContent("Map point: unmapped. Building: none linked.");
    expect(screen.getByLabelText(/^Preparation time/)).toHaveValue(null);
  });

  it("a category the console's list does not know is still shown as the service returned it", async () => {
    getBranch.mockResolvedValue(branch({ profile: { ...branch().profile, category: "space-elevators" } }));
    renderPanel();
    expect(await screen.findByLabelText("Shop category")).toHaveValue("space-elevators");
    expect(screen.getByRole("option", { name: "space-elevators" })).toBeInTheDocument();
  });
});

describe("BranchPanel — open now / next change is the backend's status", () => {
  it("open: “Open now”, closing at the shop-local time the server sent", async () => {
    renderPanel();
    const status = await screen.findByTestId("open-status");
    expect(status).toHaveAttribute("data-state", "open");
    expect(status).toHaveTextContent("Open now · closes 2026-12-07 18:00 (Africa/Nairobi)");
    expect(status).toHaveTextContent("As reported by the service at");
  });

  it("closed: “Closed now”, opening at the shop-local time the server sent", async () => {
    getBranch.mockResolvedValue(branch({
      status: openingStatus({ state: "closed", open_now: false, next_change_at: "2026-12-08T05:00:00Z", next_change_local: "2026-12-08T08:00:00+03:00" }),
    }));
    renderPanel();
    const status = await screen.findByTestId("open-status");
    expect(status).toHaveAttribute("data-state", "closed");
    expect(status).toHaveTextContent("Closed now · opens 2026-12-08 08:00 (Africa/Nairobi)");
  });

  it("closed with no change in the search window: said, not invented", async () => {
    getBranch.mockResolvedValue(branch({
      status: openingStatus({ state: "closed", open_now: false, next_change_at: null, next_change_local: null }),
    }));
    renderPanel();
    const status = await screen.findByTestId("open-status");
    expect(status).toHaveTextContent("Closed now · no change in the next 14 days");
    expect(screen.queryByTestId("open-status-next")).not.toBeInTheDocument();
  });

  it("unknown (hours never set): “Opening hours not set” — never “Closed”", async () => {
    getBranch.mockResolvedValue(branch({
      hours: { weekly: [], exceptions: [] },
      status: openingStatus({ state: "unknown", open_now: null as unknown as boolean, next_change_at: null, next_change_local: null }),
    }));
    renderPanel();
    const status = await screen.findByTestId("open-status");
    expect(status).toHaveAttribute("data-state", "unknown");
    expect(status).toHaveTextContent("Opening hours not set");
    expect(status).not.toHaveTextContent(/closed/i);
    expect(status).not.toHaveTextContent(/open now/i);
    expect(status).not.toHaveTextContent("no change in the next 14 days");
    expect(screen.queryByTestId("open-status-next")).not.toBeInTheDocument();
  });
});

describe("BranchPanel — saving sends only what changed", () => {
  it("clearing the contact sends {contact: null} and nothing else; the form returns to what the server holds", async () => {
    const cleared = branch({ profile: { ...branch().profile, contact: null } });
    updateProfile.mockImplementation(async () => { getBranch.mockResolvedValue(cleared); return cleared; });
    renderPanel();
    type(await screen.findByLabelText(/^Public contact/), "");
    fireEvent.click(screen.getByRole("button", { name: "Save profile" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Profile saved."));
    expect(updateProfile.mock.calls).toStrictEqual([[SESSION, SHOP, { contact: null }]]);
    expect(updateLocation).not.toHaveBeenCalled();
    expect(updateSettings).not.toHaveBeenCalled();
    await waitFor(() => expect(getBranch).toHaveBeenCalledTimes(2));
    expect(screen.getByLabelText(/^Public contact/)).toHaveValue("");
    expect(screen.queryByTestId("ops-refusal")).not.toBeInTheDocument();
  });

  it("a new name, description and category are sent as typed; untouched fields are left out", async () => {
    updateProfile.mockResolvedValue(branch());
    renderPanel();
    type(await screen.findByLabelText("Shop name"), "Mama Mboga Westlands");
    type(screen.getByLabelText(/^About/), "Greens and fruit");
    const slug = CATEGORY_SLUGS[0];
    expect(screen.getByRole("option", { name: categoryLabel(slug) })).toBeInTheDocument();
    type(screen.getByLabelText("Shop category"), slug);
    fireEvent.click(screen.getByRole("button", { name: "Save profile" }));
    await waitFor(() => expect(updateProfile).toHaveBeenCalled());
    expect(updateProfile.mock.calls).toStrictEqual([
      [SESSION, SHOP, { description: "Greens and fruit", category: slug, name: "Mama Mboga Westlands" }],
    ]);
  });

  it("“Not set” for a category that was set clears it with null", async () => {
    getBranch.mockResolvedValue(branch({ profile: { ...branch().profile, category: CATEGORY_SLUGS[0] } }));
    updateProfile.mockResolvedValue(branch());
    renderPanel();
    type(await screen.findByLabelText("Shop category"), "");
    fireEvent.click(screen.getByRole("button", { name: "Save profile" }));
    await waitFor(() => expect(updateProfile).toHaveBeenCalled());
    expect(updateProfile.mock.calls).toStrictEqual([[SESSION, SHOP, { category: null }]]);
  });

  it("saving with nothing changed sends nothing", async () => {
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Save profile" }));
    fireEvent.click(screen.getByRole("button", { name: "Save location details" }));
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
    // A value typed and then put back is not a change either.
    type(screen.getByLabelText("Unit"), "B5");
    type(screen.getByLabelText("Unit"), "B4");
    fireEvent.click(screen.getByRole("button", { name: "Save location details" }));
    await Promise.resolve();
    noWrite();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("location details: the changed fields only, a cleared one as null — never the point or the building", async () => {
    updateLocation.mockResolvedValue(branch());
    renderPanel();
    type(await screen.findByLabelText("Unit"), "B5");
    type(screen.getByLabelText("Entrance"), "");
    type(screen.getByLabelText("Directions inside the building"), "Past the lifts, second door");
    fireEvent.click(screen.getByRole("button", { name: "Save location details" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Location details saved."));
    expect(updateLocation.mock.calls).toStrictEqual([
      [SESSION, SHOP, { unit: "B5", entrance: null, wayfinding: "Past the lifts, second door" }],
    ]);
    expect(updateProfile).not.toHaveBeenCalled();
    expect(updateSettings).not.toHaveBeenCalled();
  });

  it("settings: the contract's body with the changed keys only", async () => {
    updateSettings.mockResolvedValue(branch());
    renderPanel();
    type(await screen.findByLabelText(/^Timezone/), "Africa/Kampala");
    type(screen.getByLabelText(/^Preparation time/), "45");
    fireEvent.click(screen.getByRole("checkbox", { name: "Delivery offered" }));
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Settings saved."));
    expect(updateSettings.mock.calls).toStrictEqual([
      [SESSION, SHOP, { timezone: "Africa/Kampala", delivery_offered: true, preparation_minutes: 45 }],
    ]);
  });

  it("an emptied preparation time is sent as null (not stated), not as 0", async () => {
    updateSettings.mockResolvedValue(branch());
    renderPanel();
    type(await screen.findByLabelText(/^Preparation time/), "");
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(updateSettings).toHaveBeenCalled());
    expect(updateSettings.mock.calls).toStrictEqual([[SESSION, SHOP, { preparation_minutes: null }]]);
  });
});

describe("BranchPanel — a write the introspection offered can still be refused", () => {
  it("409 fulfilment-method-required: shown in the settings form, no success toast, what was chosen is kept", async () => {
    updateSettings.mockRejectedValue(opsRefusal(409, "fulfilment-method-required"));
    renderPanel();
    fireEvent.click(await screen.findByRole("checkbox", { name: "Collection offered" }));
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
    const alert = await settingsForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "fulfilment-method-required");
    expect(alert).toHaveTextContent("Not saved. At least one of collection and delivery must stay offered.");
    expect(updateSettings.mock.calls).toStrictEqual([[SESSION, SHOP, { collection_offered: false }]]);
    expect(toast.success).not.toHaveBeenCalled();
    expect(profileForm().queryByTestId("ops-refusal")).not.toBeInTheDocument();
    expect(locationForm().queryByTestId("ops-refusal")).not.toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Collection offered" })).not.toBeChecked();
  });

  it("422 timezone-invalid", async () => {
    updateSettings.mockRejectedValue(opsRefusal(422, "timezone-invalid"));
    renderPanel();
    type(await screen.findByLabelText(/^Timezone/), "Nairobi/Kiambu");
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
    const alert = await settingsForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "timezone-invalid");
    expect(alert).toHaveTextContent("Not saved. That is not a timezone name the service knows (for example Africa/Nairobi).");
    expect(updateSettings.mock.calls).toStrictEqual([[SESSION, SHOP, { timezone: "Nairobi/Kiambu" }]]);
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.getByLabelText(/^Timezone/)).toHaveValue("Nairobi/Kiambu");
  });

  it("409 shop-location-duplicate: shown in the location form", async () => {
    updateLocation.mockRejectedValue(opsRefusal(409, "shop-location-duplicate"));
    renderPanel();
    type(await screen.findByLabelText("Unit"), "B5");
    fireEvent.click(screen.getByRole("button", { name: "Save location details" }));
    const alert = await locationForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "shop-location-duplicate");
    expect(alert).toHaveTextContent("Not saved. Another shop of this business already has that floor / unit in the same building.");
    expect(toast.success).not.toHaveBeenCalled();
    expect(settingsForm().queryByTestId("ops-refusal")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Unit")).toHaveValue("B5");
  });

  it("403 permission-denied names the permission the backend refused", async () => {
    updateProfile.mockRejectedValue(opsRefusal(403, "permission-denied", {}, "shop_profile.profile.update"));
    renderPanel();
    type(await screen.findByLabelText("Shop name"), "Renamed");
    fireEvent.click(screen.getByRole("button", { name: "Save profile" }));
    const alert = await profileForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "permission-denied");
    expect(alert).toHaveTextContent("Not saved. Your role does not allow this (permission: shop_profile.profile.update).");
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("422 validation with the fields the service named", async () => {
    updateProfile.mockRejectedValue(new ops.ShopOpsError(422, "validation", null, null, {}, [{ field: "body.contact", message: "too long" }]));
    renderPanel();
    type(await screen.findByLabelText(/^Public contact/), "x".repeat(40));
    fireEvent.click(screen.getByRole("button", { name: "Save profile" }));
    const alert = await profileForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "validation");
    expect(alert).toHaveTextContent("Not saved. The service did not accept what was sent: contact — too long.");
  });
});

describe("BranchPanel — refused by the introspection", () => {
  it("may not read the storefront: the refusal is the panel and nothing is requested", async () => {
    renderPanel(opsPermissions("manager", { "shop_profile.storefront.read": "denied" }));
    const refused = screen.getByTestId("ops-not-allowed");
    expect(refused).toHaveAttribute("data-permission", "shop_profile.storefront.read");
    expect(refused).toHaveTextContent("your role here (Manager) does not include seeing this branch’s profile and settings. Nothing was requested.");
    expect(screen.queryByTestId("branch-panel")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    await Promise.resolve();
    noOpsCall();
  });

  it("a Staff member (every permission denied): not allowed, nothing requested", async () => {
    renderPanel(opsPermissions("staff"));
    expect(screen.getByTestId("ops-not-allowed")).toHaveTextContent("your role here (Staff) does not include");
    expect(screen.queryByTestId("branch-panel")).not.toBeInTheDocument();
    await Promise.resolve();
    noOpsCall();
  });

  it.each(["approval_required", undefined] as const)("a read permission that is %s is not “allowed”: nothing requested", async (outcome) => {
    const mine = opsPermissions("manager");
    if (outcome) mine.permissions["shop_profile.storefront.read"] = outcome;
    else delete mine.permissions["shop_profile.storefront.read"];
    renderPanel(mine);
    expect(screen.getByTestId("ops-not-allowed")).toHaveAttribute("data-permission", "shop_profile.storefront.read");
    await Promise.resolve();
    noOpsCall();
  });

  it("may read but change nothing: the values are shown, every field is disabled and no save is offered", async () => {
    renderPanel(opsPermissions("manager", {
      "shop_profile.profile.update": "denied", "shop_profile.location.update": "denied", "shop_profile.settings.manage": "denied",
    }));
    expect(await screen.findByLabelText("Shop name")).toHaveValue("Mama Mboga Kiambu");
    expect(screen.getByLabelText("Unit")).toHaveValue("B4");
    expect(screen.getByLabelText(/^Timezone/)).toHaveValue("Africa/Nairobi");
    expect(screen.getByTestId("open-status")).toHaveTextContent("Open now");
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    for (const role of ["textbox", "spinbutton", "combobox", "checkbox"]) {
      for (const field of screen.getAllByRole(role)) expect(field, role).toBeDisabled();
    }
    expect(screen.getByTestId("branch-profile-readonly")).toHaveTextContent("Your role here does not include changing the profile.");
    expect(screen.getByText("Your role here does not include changing the location details.")).toBeInTheDocument();
    expect(screen.getByText("Your role here does not include changing the settings.")).toBeInTheDocument();
    expect(screen.queryByTestId("ops-not-allowed")).not.toBeInTheDocument();
    // Submitting a form that offers no save changes nothing either.
    fireEvent.submit(screen.getByTestId("branch-settings-form"));
    await Promise.resolve();
    noWrite();
  });

  it("each form follows its own permission", async () => {
    renderPanel(opsPermissions("manager", { "shop_profile.settings.manage": "denied" }));
    expect(await screen.findByRole("button", { name: "Save profile" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Save location details" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Save settings" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Shop name")).toBeEnabled();
    expect(screen.getByLabelText("Floor")).toBeEnabled();
    expect(screen.getByLabelText(/^Timezone/)).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Collection offered" })).toBeDisabled();
  });
});

describe("BranchPanel — loading and load errors", () => {
  it("while the branch is being read: a status line and nothing else", () => {
    getBranch.mockReturnValue(new Promise(() => undefined));
    renderPanel();
    expect(screen.getByRole("status")).toHaveTextContent("Loading the branch…");
    expect(screen.queryByTestId("branch-panel")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it.each([
    [503, "unavailable", "Couldn’t load the branch. The service cannot confirm your session right now. Try again in a moment."],
    [404, "not-found", "Couldn’t load the branch. Nothing to show here."],
    [403, "permission-denied", "Couldn’t load the branch. Your role does not allow this."],
  ])("the read is refused (%i %s): the refusal, no form", async (status, code, text) => {
    getBranch.mockRejectedValue(opsRefusal(status, code));
    renderPanel();
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent(text);
    expect(screen.queryByTestId("branch-panel")).not.toBeInTheDocument();
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(getBranch).toHaveBeenCalledTimes(1); // a refusal is an answer: not asked again
    noWrite();
  });

  it("the service cannot be reached (a plain Error): asked once more, then said plainly", async () => {
    vi.useFakeTimers();
    getBranch.mockRejectedValue(new Error("network down"));
    renderPanel();
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    const alert = screen.getByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "");
    expect(alert).toHaveTextContent("Couldn’t load the branch. Couldn’t reach the service. Check your connection and try again.");
    expect(screen.queryByTestId("branch-panel")).not.toBeInTheDocument();
    expect(getBranch).toHaveBeenCalledTimes(2);
  });
});
