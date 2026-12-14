// HoursPanel: the hours in force exactly as the member route returns them (intervals, the server's
// `overnight` flag, the server's open / closed / unknown status), an editor that only collects times and
// sends them, and date exceptions — all offered only where the backend's introspection allows.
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
import { SHOP_OPS_NETWORK_FUNCTIONS } from "../../../../test-utils/shopOpsMock";
import { SESSION, SHOP, renderTeam } from "../../../../test-utils/governanceHarness";
import { branch, openingStatus, opsPermissions, opsRefusal } from "../../../../test-utils/shopOpsHarness";
import HoursPanel from "./HoursPanel";

const getBranch = vi.mocked(ops.getBranch);
const replaceWeekly = vi.mocked(ops.replaceWeeklyHours);
const putException = vi.mocked(ops.putHoursException);
const deleteException = vi.mocked(ops.deleteHoursException);

const WRITES = [replaceWeekly, putException, deleteException];
const READ_ONLY = opsPermissions("manager", { "shop_profile.hours.manage": "denied" });
const UNKNOWN = openingStatus({ state: "unknown", open_now: null as unknown as boolean, next_change_at: null, next_change_local: null });

function renderPanel(mine: PermissionsMineOut = opsPermissions("owner")) {
  return renderTeam(<HoursPanel session={SESSION} shopId={SHOP} mine={mine} />);
}

const noOpsCall = () => {
  for (const name of SHOP_OPS_NETWORK_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
};
const noWrite = () => { for (const fn of WRITES) expect(fn).not.toHaveBeenCalled(); };
const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });

/** The "hours in force" cell of one weekday (0 = Monday), as shown. */
const inForce = (weekday: number) => {
  const row = screen.getAllByTestId("hours-day").find((r) => r.getAttribute("data-weekday") === String(weekday));
  if (!row) throw new Error(`no row for weekday ${weekday}`);
  return within(row).getByRole("cell");
};
const weeklyForm = () => within(screen.getByRole("form", { name: "Change the weekly hours" }));
const exceptionForm = () => within(screen.getByRole("form", { name: "Add or replace an exception" }));

beforeEach(() => {
  vi.resetAllMocks();
  getBranch.mockResolvedValue(branch());
});

describe("HoursPanel — what a permitted member sees", () => {
  it("the weekly hours in force as returned, the overnight flag from the server, the timezone", async () => {
    renderPanel();
    expect(await screen.findByRole("heading", { name: "Opening hours" })).toBeInTheDocument();
    expect(getBranch.mock.calls).toStrictEqual([[SESSION, SHOP]]);
    expect(screen.getByText("Times are in the shop’s timezone (Africa/Nairobi).")).toBeInTheDocument();

    const table = screen.getByRole("table", { name: "The weekly hours in force, as the service holds them" });
    expect(within(table).getAllByRole("rowheader").map((h) => h.textContent)).toEqual(
      ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    );
    expect(inForce(0)).toHaveTextContent(/^08:00–18:00$/);
    expect(inForce(0)).not.toHaveTextContent("overnight");
    expect(inForce(4)).toHaveTextContent(/^20:00–02:00 \(overnight, ends the next day\)$/);
    for (const d of [1, 2, 3, 5, 6]) expect(inForce(d)).toHaveTextContent(/^No hours$/);
    expect(screen.queryByTestId("hours-empty")).not.toBeInTheDocument();
  });

  it("“overnight” is the server's flag, not worked out from the times", async () => {
    // The service says this interval does NOT run overnight although it closes before it opens, and that
    // one does although it closes after: the screen repeats the service.
    getBranch.mockResolvedValue(branch({
      hours: {
        weekly: [
          { weekday: 2, opens: "22:00", closes: "06:00", overnight: false },
          { weekday: 3, opens: "09:00", closes: "17:00", overnight: true },
        ],
        exceptions: [],
      },
    }));
    renderPanel();
    await screen.findByTestId("hours-weekly");
    expect(inForce(2)).toHaveTextContent(/^22:00–06:00$/);
    expect(inForce(3)).toHaveTextContent(/^09:00–17:00 \(overnight, ends the next day\)$/);
  });

  it("several intervals of one day are listed in the order returned", async () => {
    getBranch.mockResolvedValue(branch({
      hours: {
        weekly: [
          { weekday: 5, opens: "08:00", closes: "12:00", overnight: false },
          { weekday: 5, opens: "14:00", closes: "18:00", overnight: false },
        ],
        exceptions: [],
      },
    }));
    renderPanel();
    await screen.findByTestId("hours-weekly");
    expect(inForce(5)).toHaveTextContent(/^08:00–12:00, 14:00–18:00$/);
  });

  it("the exceptions as returned: closed days and special hours, with their notes", async () => {
    getBranch.mockResolvedValue(branch({
      hours: {
        weekly: branch().hours.weekly,
        exceptions: [
          { date: "2026-12-25", closed: true, opens: null, closes: null, note: "Christmas" },
          { date: "2026-12-31", closed: false, opens: "10:00", closes: "14:00", note: null },
        ],
      },
    }));
    renderPanel();
    const table = await screen.findByRole("table", { name: "Dates on which the weekly hours are replaced" });
    const rows = within(table).getAllByTestId("exception-row");
    expect(rows.map((r) => r.getAttribute("data-date"))).toEqual(["2026-12-25", "2026-12-31"]);
    expect(within(rows[0]).getAllByRole("cell").slice(0, 2).map((c) => c.textContent)).toEqual(["Closed", "Christmas"]);
    expect(within(rows[1]).getAllByRole("cell").slice(0, 2).map((c) => c.textContent)).toEqual(["10:00–14:00", "—"]);
    expect(screen.queryByTestId("exceptions-empty")).not.toBeInTheDocument();
  });

  it("the editor starts from the saved intervals and every control has an accessible name", async () => {
    renderPanel();
    expect(await screen.findByLabelText("Monday interval 1 opens")).toHaveValue("08:00");
    expect(screen.getByLabelText("Monday interval 1 closes")).toHaveValue("18:00");
    expect(screen.getByLabelText("Friday interval 1 opens")).toHaveValue("20:00");
    expect(screen.getByLabelText("Friday interval 1 closes")).toHaveValue("02:00");
    expect(screen.queryByLabelText("Tuesday interval 1 opens")).not.toBeInTheDocument();
    for (const day of ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]) {
      expect(screen.getByRole("group", { name: day })).toBeInTheDocument();
      expect(screen.getByRole("button", { name: `Add hours on ${day}` })).toBeEnabled();
    }
    expect(screen.getByRole("button", { name: "Remove Monday interval 1" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Remove Friday interval 1" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Save weekly hours" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Remove the exception on 2026-12-25" })).toBeEnabled();
    expect(screen.getByLabelText("Date")).toHaveValue("");
    expect(screen.getByRole("checkbox", { name: "Closed all day" })).toBeChecked();
    expect(screen.getByLabelText(/^Note/)).toHaveValue("");
    expect(screen.getByRole("button", { name: "Save exception" })).toBeEnabled();
  });

  it("a Manager is offered the same editor", async () => {
    renderPanel(opsPermissions("manager"));
    expect(await screen.findByRole("button", { name: "Save weekly hours" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Save exception" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Remove the exception on 2026-12-25" })).toBeEnabled();
  });
});

describe("HoursPanel — open now / next change is the backend's status", () => {
  it("open: “Open now” and the closing time the server sent", async () => {
    renderPanel();
    const status = await screen.findByTestId("open-status");
    expect(status).toHaveAttribute("data-state", "open");
    expect(status).toHaveTextContent("Open now · closes 2026-12-07 18:00 (Africa/Nairobi)");
  });

  it("closed: “Closed now” and the opening time the server sent — even where the listed hours would cover “now”", async () => {
    getBranch.mockResolvedValue(branch({
      hours: { weekly: [0, 1, 2, 3, 4, 5, 6].map((weekday) => ({ weekday, opens: "00:00", closes: "00:00", overnight: true })), exceptions: [] },
      status: openingStatus({ state: "closed", open_now: false, next_change_at: "2026-12-08T05:00:00Z", next_change_local: "2026-12-08T08:00:00+03:00" }),
    }));
    renderPanel();
    const status = await screen.findByTestId("open-status");
    expect(status).toHaveAttribute("data-state", "closed");
    expect(status).toHaveTextContent("Closed now · opens 2026-12-08 08:00 (Africa/Nairobi)");
    expect(status).not.toHaveTextContent("Open now");
  });

  it("the next change is the shop-local text the server sent, not converted by this device", async () => {
    getBranch.mockResolvedValue(branch({
      settings: { ...branch().settings, timezone: "America/New_York" },
      status: openingStatus({ next_change_at: "2026-12-07T22:00:00Z", next_change_local: "2026-12-07T17:00:00-05:00", timezone: "America/New_York" }),
    }));
    renderPanel();
    expect(await screen.findByTestId("open-status-next")).toHaveTextContent("closes 2026-12-07 17:00 (America/New_York)");
  });

  it("unknown: “Opening hours not set” — never “Closed”", async () => {
    getBranch.mockResolvedValue(branch({ hours: { weekly: [], exceptions: [] }, status: UNKNOWN }));
    renderPanel();
    const status = await screen.findByTestId("open-status");
    expect(status).toHaveAttribute("data-state", "unknown");
    expect(status).toHaveTextContent("Opening hours not set");
    expect(status).not.toHaveTextContent(/closed/i);
    expect(status).not.toHaveTextContent(/open now/i);
    expect(screen.queryByTestId("open-status-next")).not.toBeInTheDocument();
    // Nowhere on the panel is the unconfigured shop called closed.
    expect(screen.getByTestId("hours-panel")).not.toHaveTextContent(/Closed now/);
  });
});

describe("HoursPanel — empty", () => {
  it("no weekly hours and no exceptions: both said, every day without hours, the editor still offered", async () => {
    getBranch.mockResolvedValue(branch({ hours: { weekly: [], exceptions: [] }, status: UNKNOWN }));
    renderPanel();
    expect(await screen.findByTestId("hours-empty")).toHaveTextContent("No weekly hours are set for this branch yet.");
    expect(screen.getByTestId("exceptions-empty")).toHaveTextContent("No exceptions from today onwards.");
    for (const d of [0, 1, 2, 3, 4, 5, 6]) expect(inForce(d)).toHaveTextContent(/^No hours$/);
    expect(screen.queryByTestId("exceptions-table")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Remove/ })).not.toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^Add hours on/ })).toHaveLength(7);
    expect(screen.getByRole("button", { name: "Save weekly hours" })).toBeEnabled();
  });

  it("weekly hours but no exception", async () => {
    getBranch.mockResolvedValue(branch({ hours: { weekly: branch().hours.weekly, exceptions: [] } }));
    renderPanel();
    expect(await screen.findByTestId("exceptions-empty")).toBeInTheDocument();
    expect(screen.queryByTestId("hours-empty")).not.toBeInTheDocument();
  });
});

describe("HoursPanel — saving the weekly hours", () => {
  it("sends the edited intervals — weekday, opens, closes and nothing else (no overnight flag)", async () => {
    replaceWeekly.mockResolvedValue(branch());
    renderPanel();
    type(await screen.findByLabelText("Monday interval 1 closes"), "17:30");
    fireEvent.click(screen.getByRole("button", { name: "Add hours on Tuesday" }));
    type(screen.getByLabelText("Tuesday interval 1 opens"), "09:15");
    type(screen.getByLabelText("Tuesday interval 1 closes"), "13:00");
    fireEvent.click(screen.getByRole("button", { name: "Save weekly hours" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Weekly hours saved."));
    expect(replaceWeekly.mock.calls).toStrictEqual([[SESSION, SHOP, [
      { weekday: 0, opens: "08:00", closes: "17:30" },
      { weekday: 4, opens: "20:00", closes: "02:00" },
      { weekday: 1, opens: "09:15", closes: "13:00" },
    ]]]);
    expect(putException).not.toHaveBeenCalled();
    expect(deleteException).not.toHaveBeenCalled();
    expect(screen.queryByTestId("ops-refusal")).not.toBeInTheDocument();
  });

  it("a closing time before the opening time is sent as typed; “overnight” appears only once the server says so", async () => {
    const answered = branch({
      hours: { weekly: [{ weekday: 0, opens: "22:00", closes: "04:00", overnight: true }], exceptions: [] },
    });
    replaceWeekly.mockImplementation(async () => { getBranch.mockResolvedValue(answered); return answered; });
    renderPanel();
    type(await screen.findByLabelText("Monday interval 1 opens"), "22:00");
    type(screen.getByLabelText("Monday interval 1 closes"), "04:00");
    fireEvent.click(screen.getByRole("button", { name: "Remove Friday interval 1" }));
    // Typed, not saved: the hours in force are still the server's.
    expect(inForce(0)).toHaveTextContent(/^08:00–18:00$/);
    expect(inForce(4)).toHaveTextContent("20:00–02:00");
    fireEvent.click(screen.getByRole("button", { name: "Save weekly hours" }));
    await waitFor(() => expect(inForce(0)).toHaveTextContent(/^22:00–04:00 \(overnight, ends the next day\)$/));
    expect(replaceWeekly.mock.calls).toStrictEqual([[SESSION, SHOP, [{ weekday: 0, opens: "22:00", closes: "04:00" }]]]);
    expect(inForce(4)).toHaveTextContent(/^No hours$/);
    expect(screen.queryByLabelText("Friday interval 1 opens")).not.toBeInTheDocument();
  });

  it("removing every interval sends an empty schedule", async () => {
    replaceWeekly.mockResolvedValue(branch());
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Remove Monday interval 1" }));
    fireEvent.click(screen.getByRole("button", { name: "Remove Friday interval 1" }));
    fireEvent.click(screen.getByRole("button", { name: "Save weekly hours" }));
    await waitFor(() => expect(replaceWeekly).toHaveBeenCalled());
    expect(replaceWeekly.mock.calls).toStrictEqual([[SESSION, SHOP, []]]);
  });

  it("a day takes at most three intervals: the fourth is not offered", async () => {
    renderPanel();
    const add = () => screen.queryByRole("button", { name: "Add hours on Wednesday" });
    await screen.findByRole("button", { name: "Add hours on Wednesday" });
    for (let i = 0; i < 3; i += 1) {
      const button = add();
      if (!button) throw new Error("Add hours on Wednesday not offered");
      fireEvent.click(button);
    }
    expect(screen.getByLabelText("Wednesday interval 3 opens")).toHaveValue("08:00");
    expect(add()).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add hours on Thursday" })).toBeInTheDocument();
    noWrite();
  });

  it("422 hours-overlap: the refusal in the weekly form, no success toast, the typed times kept, the hours in force unchanged", async () => {
    replaceWeekly.mockRejectedValue(opsRefusal(422, "hours-overlap"));
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Add hours on Monday" }));
    type(screen.getByLabelText("Monday interval 2 opens"), "12:00");
    type(screen.getByLabelText("Monday interval 2 closes"), "20:00");
    fireEvent.click(screen.getByRole("button", { name: "Save weekly hours" }));
    const alert = await weeklyForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "hours-overlap");
    expect(alert).toHaveTextContent("Not saved. Two intervals that start on the same day overlap.");
    expect(replaceWeekly.mock.calls).toStrictEqual([[SESSION, SHOP, [
      { weekday: 0, opens: "08:00", closes: "18:00" },
      { weekday: 4, opens: "20:00", closes: "02:00" },
      { weekday: 0, opens: "12:00", closes: "20:00" },
    ]]]);
    expect(toast.success).not.toHaveBeenCalled();
    expect(exceptionForm().queryByTestId("ops-refusal")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Monday interval 2 opens")).toHaveValue("12:00");
    expect(inForce(0)).toHaveTextContent(/^08:00–18:00$/);
  });

  it("403 permission-denied names the permission the backend refused", async () => {
    replaceWeekly.mockRejectedValue(opsRefusal(403, "permission-denied", {}, "shop_profile.hours.manage"));
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Save weekly hours" }));
    const alert = await weeklyForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "permission-denied");
    expect(alert).toHaveTextContent("Not saved. Your role does not allow this (permission: shop_profile.hours.manage).");
    expect(toast.success).not.toHaveBeenCalled();
  });
});

describe("HoursPanel — date exceptions", () => {
  it("a closed day: PUT …/exceptions/2026-12-26 {closed: true, note}; the form is emptied afterwards", async () => {
    putException.mockResolvedValue(branch());
    renderPanel();
    type(await screen.findByLabelText("Date"), "2026-12-26");
    type(screen.getByLabelText(/^Note/), "  Boxing Day  ");
    expect(screen.queryByLabelText("Opens")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Save exception" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Exception saved."));
    expect(putException.mock.calls).toStrictEqual([[SESSION, SHOP, "2026-12-26", { closed: true, note: "Boxing Day" }]]);
    expect(replaceWeekly).not.toHaveBeenCalled();
    expect(deleteException).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Date")).toHaveValue("");
    expect(screen.getByLabelText(/^Note/)).toHaveValue("");
  });

  it("a closed day without a note sends note: null", async () => {
    putException.mockResolvedValue(branch());
    renderPanel();
    type(await screen.findByLabelText("Date"), "2026-12-26");
    fireEvent.click(screen.getByRole("button", { name: "Save exception" }));
    await waitFor(() => expect(putException).toHaveBeenCalled());
    expect(putException.mock.calls).toStrictEqual([[SESSION, SHOP, "2026-12-26", { closed: true, note: null }]]);
  });

  it("special hours: {closed: false, opens, closes, note}", async () => {
    putException.mockResolvedValue(branch());
    renderPanel();
    type(await screen.findByLabelText("Date"), "2026-12-31");
    fireEvent.click(screen.getByRole("checkbox", { name: "Closed all day" }));
    type(screen.getByLabelText("Opens"), "10:00");
    type(screen.getByLabelText("Closes"), "14:00");
    fireEvent.click(screen.getByRole("button", { name: "Save exception" }));
    await waitFor(() => expect(putException).toHaveBeenCalled());
    expect(putException.mock.calls).toStrictEqual([
      [SESSION, SHOP, "2026-12-31", { closed: false, opens: "10:00", closes: "14:00", note: null }],
    ]);
  });

  it("without a date nothing is sent", async () => {
    renderPanel();
    await screen.findByTestId("exception-form");
    fireEvent.submit(screen.getByTestId("exception-form"));
    await Promise.resolve();
    noWrite();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("the saved exception is listed once the server returns it", async () => {
    const answered = branch({
      hours: {
        weekly: branch().hours.weekly,
        exceptions: [...branch().hours.exceptions, { date: "2026-12-26", closed: true, opens: null, closes: null, note: "Boxing Day" }],
      },
    });
    putException.mockImplementation(async () => { getBranch.mockResolvedValue(answered); return answered; });
    renderPanel();
    type(await screen.findByLabelText("Date"), "2026-12-26");
    type(screen.getByLabelText(/^Note/), "Boxing Day");
    expect(screen.getAllByTestId("exception-row")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Save exception" }));
    await waitFor(() => expect(screen.getAllByTestId("exception-row").map((r) => r.getAttribute("data-date"))).toEqual(["2026-12-25", "2026-12-26"]));
    expect(screen.getByRole("button", { name: "Remove the exception on 2026-12-26" })).toBeInTheDocument();
  });

  it("422 exception-interval-required: refusal in the exception form, what was typed is kept, no toast", async () => {
    putException.mockRejectedValue(opsRefusal(422, "exception-interval-required"));
    renderPanel();
    type(await screen.findByLabelText("Date"), "2026-12-31");
    fireEvent.click(screen.getByRole("checkbox", { name: "Closed all day" }));
    type(screen.getByLabelText("Opens"), "10:00");
    fireEvent.click(screen.getByRole("button", { name: "Save exception" }));
    const alert = await exceptionForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "exception-interval-required");
    expect(alert).toHaveTextContent("Not saved. An exception that is not “closed” needs both an opening and a closing time.");
    expect(toast.success).not.toHaveBeenCalled();
    expect(weeklyForm().queryByTestId("ops-refusal")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Date")).toHaveValue("2026-12-31");
    expect(screen.getByLabelText("Opens")).toHaveValue("10:00");
  });

  it("removing an exception: DELETE …/exceptions/{date}; the row goes once the server no longer returns it", async () => {
    deleteException.mockImplementation(async () => {
      getBranch.mockResolvedValue(branch({ hours: { weekly: branch().hours.weekly, exceptions: [] } }));
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Remove the exception on 2026-12-25" }));
    fireEvent.click(screen.getByTestId("exception-remove-confirm"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Exception removed."));
    expect(deleteException.mock.calls).toStrictEqual([[SESSION, SHOP, "2026-12-25"]]);
    expect(putException).not.toHaveBeenCalled();
    expect(replaceWeekly).not.toHaveBeenCalled();
    expect(await screen.findByTestId("exceptions-empty")).toBeInTheDocument();
    expect(screen.queryByTestId("exception-row")).not.toBeInTheDocument();
  });

  it("404 exception-not-found on removal: the refusal, no toast", async () => {
    deleteException.mockRejectedValue(opsRefusal(404, "exception-not-found"));
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Remove the exception on 2026-12-25" }));
    fireEvent.click(screen.getByTestId("exception-remove-confirm"));
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "exception-not-found");
    expect(alert).toHaveTextContent("Not saved. There is no exception on that date.");
    expect(toast.success).not.toHaveBeenCalled();
  });
});

describe("HoursPanel — refused by the introspection", () => {
  it("may not read the storefront: the refusal is the panel and nothing is requested", async () => {
    renderPanel(opsPermissions("manager", { "shop_profile.storefront.read": "denied" }));
    const refused = screen.getByTestId("ops-not-allowed");
    expect(refused).toHaveAttribute("data-permission", "shop_profile.storefront.read");
    expect(refused).toHaveTextContent("your role here (Manager) does not include seeing this branch’s opening hours. Nothing was requested.");
    expect(screen.queryByTestId("hours-panel")).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    await Promise.resolve();
    noOpsCall();
  });

  it("a Staff member (every permission denied): not allowed, nothing requested", async () => {
    renderPanel(opsPermissions("staff"));
    expect(screen.getByTestId("ops-not-allowed")).toHaveTextContent("your role here (Staff) does not include");
    expect(screen.queryByTestId("hours-panel")).not.toBeInTheDocument();
    await Promise.resolve();
    noOpsCall();
  });

  it("may read but not manage the hours: the hours, status and exceptions are shown — no editor, no save, no remove", async () => {
    renderPanel(READ_ONLY);
    expect(await screen.findByTestId("hours-weekly")).toBeInTheDocument();
    expect(inForce(0)).toHaveTextContent("08:00–18:00");
    expect(inForce(4)).toHaveTextContent("20:00–02:00 (overnight, ends the next day)");
    expect(screen.getByTestId("open-status")).toHaveTextContent("Open now · closes 2026-12-07 18:00 (Africa/Nairobi)");
    const row = screen.getByTestId("exception-row");
    expect(row).toHaveTextContent("2026-12-25");
    expect(row).toHaveTextContent("Christmas");
    expect(within(row).getAllByRole("cell")).toHaveLength(2); // no actions column
    expect(screen.getByTestId("hours-readonly")).toHaveTextContent("Your role here does not include changing the opening hours.");

    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Monday interval 1 opens")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Date")).not.toBeInTheDocument();
    expect(screen.queryByTestId("ops-not-allowed")).not.toBeInTheDocument();
    expect(getBranch).toHaveBeenCalledTimes(1);
    noWrite();
  });

  it("read-only and nothing set: the empty states, still no control", async () => {
    getBranch.mockResolvedValue(branch({ hours: { weekly: [], exceptions: [] }, status: UNKNOWN }));
    renderPanel(READ_ONLY);
    expect(await screen.findByTestId("hours-empty")).toBeInTheDocument();
    expect(screen.getByTestId("exceptions-empty")).toBeInTheDocument();
    expect(screen.getByTestId("open-status")).toHaveTextContent("Opening hours not set");
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});

describe("HoursPanel — loading and load errors", () => {
  it("while the hours are being read: a status line and nothing else", () => {
    getBranch.mockReturnValue(new Promise(() => undefined));
    renderPanel();
    expect(screen.getByRole("status")).toHaveTextContent("Loading the opening hours…");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it.each([
    [503, "unavailable", "Couldn’t load the opening hours. The service cannot confirm your session right now. Try again in a moment."],
    [404, "not-found", "Couldn’t load the opening hours. Nothing to show here."],
  ])("the read is refused (%i %s): the refusal, no table, no editor", async (status, code, text) => {
    getBranch.mockRejectedValue(opsRefusal(status, code));
    renderPanel();
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent(text);
    expect(screen.queryByTestId("hours-panel")).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByTestId("open-status")).not.toBeInTheDocument();
    expect(getBranch).toHaveBeenCalledTimes(1);
    noWrite();
  });
});
