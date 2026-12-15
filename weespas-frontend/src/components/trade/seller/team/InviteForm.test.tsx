// InviteForm: the local checks mirror the backend's (they never replace it), the body sent, and every refusal in plain words.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor } from "@testing-library/react";

vi.mock("../../../../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../../../../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../../../../api/governance")>());
});

const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import { createInvitation } from "../../../../api/governance";
import { BUSINESS, SESSION, SHOP, invitation, refusal, renderTeam } from "../../../../test-utils/governanceHarness";
import InviteForm from "./InviteForm";

const mockCreate = vi.mocked(createInvitation);
const SHOPS = [{ shop_id: SHOP, name: "Mama Mboga Kiambu" }];
const PROFILES = [
  { key: "cashier", title: "Cashier", permissions: [] },
  { key: "stock_assistant", title: "Stock assistant", permissions: [] },
];

function renderForm(profiles: typeof PROFILES | null = PROFILES, provisional = false) {
  return renderTeam(
    <InviteForm session={SESSION} businessId={BUSINESS} shops={SHOPS} profiles={profiles ?? undefined} provisional={provisional} />,
  );
}
const type = (label: RegExp | string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const submit = () => fireEvent.click(screen.getByTestId("invite-submit"));
const fillStaff = () => {
  type("Weespas user ID", "user-9");
  type("Duty profile", "cashier");
};

beforeEach(() => {
  vi.resetAllMocks();
  mockCreate.mockResolvedValue(invitation());
});

describe("InviteForm — what is sent", () => {
  it("Staff: the invitee, the role and the duty profile — nothing else unless filled in", async () => {
    renderForm();
    type("Weespas user ID", "  user-9  ");
    type("Duty profile", "stock_assistant");
    submit();
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1));
    expect(mockCreate).toHaveBeenCalledWith(SESSION, BUSINESS, {
      invitee_user_uuid: "user-9", role: "staff", duty_profile: "stock_assistant",
    });
  });

  it("Manager: no duty-profile field, and none is sent — even if one was chosen while Staff was selected", async () => {
    renderForm();
    fillStaff();
    fireEvent.click(screen.getByRole("radio", { name: /Manager/ }));
    expect(screen.queryByLabelText("Duty profile")).not.toBeInTheDocument();
    expect(screen.getByTestId("invite-manager-note")).toHaveTextContent(
      "If the service answers that the scope you choose already has a Manager, remove that Manager first, then invite the new one.",
    );
    submit();
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1));
    expect(mockCreate).toHaveBeenCalledWith(SESSION, BUSINESS, { invitee_user_uuid: "user-9", role: "manager" });
  });

  it("states no Manager-count or replacement rule as policy (OD-30 details are undecided)", () => {
    renderForm();
    fireEvent.click(screen.getByRole("radio", { name: /Manager/ }));
    // The radio names the role and nothing else: no "one per business / one per shop" rule.
    expect(screen.getByRole("radio", { name: /Manager/ }).closest("label")).toHaveTextContent(/^\s*Manager\s*$/);
    expect(screen.getByTestId("invite-form")).not.toHaveTextContent(/one per (business|shop)/i);
    // Without the backend's provisional-policy label nothing is said about a pending decision.
    expect(screen.queryByTestId("invite-manager-provisional")).not.toBeInTheDocument();
  });

  it("while the backend names the provisional policy, the Manager rule is labelled as awaiting the Owner’s decision", () => {
    renderForm(PROFILES, true);
    fireEvent.click(screen.getByRole("radio", { name: /Manager/ }));
    expect(screen.getByTestId("invite-manager-provisional")).toHaveTextContent(
      "have not been decided yet (awaiting the Project Owner’s decision)",
    );
  });

  it("a shop scope, a lifetime and an end date are sent when given (the end date as ISO-8601 UTC)", async () => {
    renderForm();
    fillStaff();
    type("Scope", SHOP);
    type(/Invitation valid for/, "24");
    type(/Role ends on/, "2099-01-31T10:00");
    submit();
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1));
    expect(mockCreate.mock.calls[0][2]).toEqual({
      invitee_user_uuid: "user-9", role: "staff", duty_profile: "cashier", shop_id: SHOP, expires_in_hours: 24,
      membership_ends_at: new Date("2099-01-31T10:00").toISOString(),
    });
  });

  it("offers the duty profiles and shops the backend returned, and waits for the profiles", () => {
    const { unmount } = renderForm();
    const options = Array.from(screen.getByLabelText("Duty profile").querySelectorAll("option")).map((o) => o.textContent);
    expect(options).toEqual(["Choose a duty profile…", "Cashier", "Stock assistant"]);
    const scopes = Array.from(screen.getByLabelText("Scope").querySelectorAll("option")).map((o) => o.textContent);
    expect(scopes).toEqual(["Whole business", "Shop: Mama Mboga Kiambu"]);
    unmount();
    renderForm(null); // the catalogue has not answered yet
    expect(screen.getByLabelText("Duty profile")).toBeDisabled();
  });

  it("on success: says so and clears the person, keeping the form for the next invitation", async () => {
    renderForm();
    fillStaff();
    submit();
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    expect(screen.getByLabelText("Weespas user ID")).toHaveValue("");
    expect(screen.queryByTestId("team-refusal")).not.toBeInTheDocument();
  });
});

describe("InviteForm — local checks mirror the backend’s", () => {
  it("no invitee: says so, sends nothing", () => {
    renderForm();
    type("Duty profile", "cashier");
    submit();
    expect(screen.getByText("Enter the Weespas user ID of the person you are inviting.")).toBeInTheDocument();
    expect(screen.getByLabelText("Weespas user ID")).toHaveAttribute("aria-invalid", "true");
    expect(mockCreate).not.toHaveBeenCalled();
  });

  it("Staff without a duty profile (the backend’s duty-profile-required): says so, sends nothing", () => {
    renderForm();
    type("Weespas user ID", "user-9");
    submit();
    expect(screen.getByText("A Staff member needs a duty profile. Choose one.")).toBeInTheDocument();
    expect(mockCreate).not.toHaveBeenCalled();
  });

  it.each(["0", "-3", "1.5"])("a lifetime of %s hours (the schema wants a whole number ≥ 1): says so, sends nothing", (hours) => {
    renderForm();
    fillStaff();
    type(/Invitation valid for/, hours);
    submit();
    expect(screen.getByText("Enter a whole number of hours, 1 or more.")).toBeInTheDocument();
    expect(mockCreate).not.toHaveBeenCalled();
  });

  it("an end date in the past: says so, sends nothing", () => {
    renderForm();
    fillStaff();
    type(/Role ends on/, "2001-01-01T10:00");
    submit();
    expect(screen.getByText("The end date must be in the future.")).toBeInTheDocument();
    expect(mockCreate).not.toHaveBeenCalled();
  });

  it("does NOT decide the upper bound of the lifetime: it is sent, and the backend’s expiry-invalid is shown", async () => {
    mockCreate.mockRejectedValue(refusal(422, "expiry-invalid"));
    renderForm();
    fillStaff();
    type(/Invitation valid for/, "9999");
    submit();
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1));
    expect(mockCreate.mock.calls[0][2]).toMatchObject({ expires_in_hours: 9999 });
    expect(await screen.findByTestId("team-refusal")).toHaveTextContent(/1 to 720 hours/);
  });

  it("does NOT decide the end date against the invitation’s expiry: the backend’s membership-end-invalid is shown", async () => {
    mockCreate.mockRejectedValue(refusal(422, "membership-end-invalid"));
    renderForm();
    fillStaff();
    type(/Role ends on/, "2099-01-31T10:00");
    submit();
    expect(await screen.findByTestId("team-refusal")).toHaveTextContent(/later than the moment the invitation expires/);
  });
});

describe("InviteForm — every backend refusal, in plain words", () => {
  it.each([
    [409, "manager-exists", "This business already has a Manager. Remove the current Manager first, then invite the new one"],
    [409, "invitation-pending", "already has a pending invitation here"],
    [409, "membership-exists", "already has a role here"],
    [422, "duty-profile-required", "A Staff member needs a duty profile"],
    [422, "duty-profile-not-allowed", "A Manager has no duty profile"],
    [422, "invitee-invalid", "not a valid Weespas user ID"],
    [422, "invitee-is-owner", "cannot invite yourself or the business Owner"],
    [422, "shop-not-in-business", "does not belong to this business"],
    [422, "role-invalid", "Manager or Staff"],
    [422, "validation", "did not accept what was sent"],
    [403, "permission-denied", "Your role does not allow this"],
    [403, "grant-beyond-authority", "beyond your own authority"],
    [404, "not-found", "no role in it"],
    [503, "unavailable", "cannot confirm your session"],
  ])("%i %s", async (status, code, text) => {
    mockCreate.mockRejectedValue(refusal(status, code));
    renderForm();
    fillStaff();
    submit();
    const alert = await screen.findByTestId("team-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("Not invited.");
    expect(alert).toHaveTextContent(text);
    expect(toast.success).not.toHaveBeenCalled();
    // What was typed is kept so it can be corrected.
    expect(screen.getByLabelText("Weespas user ID")).toHaveValue("user-9");
  });

  it("manager-exists for a shop-scoped invitation names the shop scope", async () => {
    mockCreate.mockRejectedValue(refusal(409, "manager-exists"));
    renderForm();
    type("Weespas user ID", "user-9");
    fireEvent.click(screen.getByRole("radio", { name: /Manager/ }));
    type("Scope", SHOP);
    submit();
    expect(await screen.findByTestId("team-refusal")).toHaveTextContent(
      "This shop already has a Manager. Remove the current Manager first, then invite the new one",
    );
  });
});

// OD-30 (decided by the Project Owner, 2026-12-08): a Manager invites Staff within the scope of its Manager role.
// What the form OFFERS follows the backend's introspection; the backend refuses anything else, whatever is sent.
describe("InviteForm — a Manager (OD-30)", () => {
  function renderManagerForm(wholeBusiness: boolean) {
    return renderTeam(
      <InviteForm session={SESSION} businessId={BUSINESS} shops={SHOPS} profiles={PROFILES}
        canAppointManager={false} wholeBusiness={wholeBusiness} />,
    );
  }

  it("offers no Manager role: a Manager is appointed by the Owner only", () => {
    renderManagerForm(true);
    expect(screen.queryByRole("radio", { name: /Manager/ })).not.toBeInTheDocument();
    expect(screen.getByTestId("invite-staff-only")).toHaveTextContent(
      "A Manager is appointed and removed by the business Owner only.",
    );
    expect(screen.getByLabelText("Duty profile")).toBeInTheDocument();
  });

  it("a shop-scoped Manager is offered its shop only — no whole-business scope — and the shop is what is sent", async () => {
    renderManagerForm(false);
    const scope = screen.getByLabelText("Scope") as HTMLSelectElement;
    expect(Array.from(scope.options).map((o) => o.textContent)).toEqual(["Shop: Mama Mboga Kiambu"]);
    fillStaff();
    submit();
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1));
    expect(mockCreate).toHaveBeenCalledWith(SESSION, BUSINESS, {
      invitee_user_uuid: "user-9", role: "staff", duty_profile: "cashier", shop_id: SHOP,
    });
  });

  it("a business-wide Manager may choose the whole business or a shop; the role sent is always staff", async () => {
    renderManagerForm(true);
    const scope = screen.getByLabelText("Scope") as HTMLSelectElement;
    expect(Array.from(scope.options).map((o) => o.textContent)).toEqual(["Whole business", "Shop: Mama Mboga Kiambu"]);
    fillStaff();
    submit();
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1));
    expect(mockCreate).toHaveBeenCalledWith(SESSION, BUSINESS, {
      invitee_user_uuid: "user-9", role: "staff", duty_profile: "cashier",
    });
  });

  it.each([
    [403, "outside-scope", /outside the shop or business your Manager role covers/],
    [403, "grant-beyond-authority", /beyond your own authority/],
    [403, "permission-denied", /Your role does not allow this/],
  ])("shows the backend’s refusal (%i %s) even though the form was offered", async (status, code, text) => {
    mockCreate.mockRejectedValue(refusal(status, code));
    renderManagerForm(false);
    fillStaff();
    submit();
    const alert = await screen.findByTestId("team-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("Not invited.");
    expect(alert).toHaveTextContent(text);
    expect(toast.success).not.toHaveBeenCalled();
  });
});
