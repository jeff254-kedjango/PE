// ShopMoneyPanel (the "Money" tab) and DelegationsPanel: the policy in force, the Owner's read-only records and
// receipts with pagination and delivery state, and delegations — all drawn from the service's answers.
// (The API is mocked at the client boundary: these are component tests, not browser or integration evidence.)
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";

vi.mock("../../../../api/finance", async (importOriginal) => {
  const { mockFinanceApi } = await import("../../../../test-utils/financeHarness");
  return mockFinanceApi(await importOriginal<typeof import("../../../../api/finance")>());
});
vi.mock("../../../../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../../../../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../../../../api/governance")>());
});
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import * as fin from "../../../../api/finance";
import * as gov from "../../../../api/governance";
import { BUSINESS, MANAGER, OWNER, SESSION, SHOP, STAFF, member, renderTeam } from "../../../../test-utils/governanceHarness";
import { opsPermissions, opsRefusal } from "../../../../test-utils/shopOpsHarness";
import {
  APPROVED, DEFAULT_DENY, delegation, financialAuthority, record, settlement, shopReceipt,
} from "../../../../test-utils/financeHarness";
import ShopMoneyPanel from "./ShopMoneyPanel";

const mockAuthority = vi.mocked(fin.getFinancialAuthority);
const mockRecords = vi.mocked(fin.listFinancialRecords);
const mockReceipts = vi.mocked(fin.listShopReceipts);
const mockDelegations = vi.mocked(fin.listDelegations);
const mockDelegation = vi.mocked(fin.getDelegation);
const mockGrant = vi.mocked(fin.grantDelegation);
const mockRevoke = vi.mocked(fin.revokeDelegation);
const mockMembers = vi.mocked(gov.listMembers);

const CASH = "payments.cash.record";
const REFUND = "payments.refund.issue";
const GRANT = "staff.delegation.grant";
const READ = "staff.delegation.read";
const REVOKE = "staff.delegation.revoke";

const mineOf = (role: "owner" | "manager" | "staff") => opsPermissions(role, {
  "records.statement.read": role === "owner" ? "allowed" : "denied",
  "records.receipt.read": role === "owner" ? "allowed" : "denied",
  "staff.member.read": role === "staff" ? "denied" : "allowed",
});
const renderTab = (role: "owner" | "manager" | "staff") => renderTeam(
  <ShopMoneyPanel session={SESSION} shopId={SHOP} mine={mineOf(role)} me={role === "owner" ? OWNER : role === "manager" ? MANAGER : STAFF} />,
);
const staffMember = (uuid = STAFF) => member({ membership_id: `m-${uuid}`, user_uuid: uuid, role: "staff", duty_profile: "cashier", shop_id: SHOP });

beforeEach(() => {
  vi.resetAllMocks();
  mockRecords.mockResolvedValue({ items: [], next_cursor: null });
  mockReceipts.mockResolvedValue({ items: [], next_cursor: null });
  mockDelegations.mockResolvedValue({ items: [] });
  mockMembers.mockResolvedValue({ business_id: BUSINESS, members: [staffMember()] });
});

describe("ShopMoneyPanel — default deny", () => {
  it("a Manager under default deny: the reason is stated first; nothing is hidden, nothing is requested that is not allowed", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("manager"));
    renderTab("manager");
    expect(await screen.findByTestId("finance-default-deny")).toHaveTextContent(
      "No financial authority is in force — recording payments is disabled.");
    expect(screen.getByTestId("finance-policy-label")).toHaveTextContent(DEFAULT_DENY);
    const rows = screen.getAllByTestId("finance-authority-row");
    expect(rows).toHaveLength(10);
    for (const row of rows) {
      expect(row).toHaveAttribute("data-outcome", "denied");
      expect(row).toHaveTextContent("no financial authority is in force");
    }
    // the Owner-only reads are refused in words, and not requested
    expect(screen.getByTestId("finance-records-denied")).toHaveTextContent("Nothing was requested.");
    expect(screen.getByTestId("shop-receipts-denied")).toHaveTextContent("Nothing was requested.");
    expect(mockRecords).not.toHaveBeenCalled();
    expect(mockReceipts).not.toHaveBeenCalled();
    // delegations: cannot lend, cannot read — both said with the reason; no request
    expect(screen.getByTestId("delegation-grant-denied")).toHaveTextContent("no financial authority is in force");
    expect(screen.getByTestId("delegations-read-denied")).toHaveTextContent("Nothing was requested.");
    expect(screen.queryByTestId("delegation-grant-form")).toBeNull();
    expect(mockDelegations).not.toHaveBeenCalled();
    expect(mockGrant).not.toHaveBeenCalled();
  });

  it("the Owner under default deny still reads: empty records say that no payment has been recorded", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("owner"));
    renderTab("owner");
    expect(await screen.findByTestId("finance-default-deny")).toBeInTheDocument();
    expect(await screen.findByTestId("finance-records-empty")).toHaveTextContent("No financial record exists for this shop. No payment has been recorded.");
    expect(await screen.findByTestId("shop-receipts-empty")).toHaveTextContent("No receipt has been issued by this shop.");
    expect(await screen.findByTestId("delegations-empty")).toHaveTextContent("No delegation has been granted in this shop.");
    expect(screen.getByTestId("delegation-grant-denied")).toHaveTextContent("The Owner does not lend payment actions");
  });

  it("the authority question unanswered: the refusal is shown and no policy is claimed", async () => {
    mockAuthority.mockRejectedValue(opsRefusal(503, "unavailable"));
    renderTab("manager");
    expect(await screen.findByTestId("finance-refusal")).toHaveAttribute("data-code", "unavailable");
    expect(screen.queryByTestId("finance-default-deny")).toBeNull();
    expect(screen.queryByTestId("delegations-panel")).toBeNull();
  });
});

describe("ShopMoneyPanel — the Owner's read-only records and receipts", () => {
  beforeEach(() => {
    mockAuthority.mockResolvedValue(financialAuthority("owner", { policy: APPROVED }));
  });

  it("records are listed a page at a time with the server's cursor, and can be filtered by kind", async () => {
    mockRecords.mockImplementation(async (_s, _shop, q = {}) => {
      if (q.record_type === "refund") return { items: [record({ id: "rec-9", record_type: "refund", reason: "damaged", effect_cents: -5000, amount_cents: 5000 })], next_cursor: null };
      if (q.cursor === "c2") return { items: [record({ id: "rec-1" })], next_cursor: null };
      return { items: [settlement()], next_cursor: "c2" };
    });
    renderTab("owner");
    await waitFor(() => expect(screen.getAllByTestId("finance-record")).toHaveLength(1));
    expect(mockRecords).toHaveBeenCalledWith(SESSION, SHOP, { record_type: undefined, limit: 25, cursor: undefined });
    fireEvent.click(within(screen.getByTestId("finance-records-panel")).getByTestId("ops-load-more"));
    await waitFor(() => expect(screen.getAllByTestId("finance-record")).toHaveLength(2));
    expect(mockRecords).toHaveBeenCalledWith(SESSION, SHOP, { record_type: undefined, limit: 25, cursor: "c2" });
    expect(within(screen.getByTestId("finance-records-panel")).queryByTestId("ops-load-more")).toBeNull();
    fireEvent.change(screen.getByTestId("finance-records-type"), { target: { value: "refund" } });
    await waitFor(() => expect(screen.getAllByTestId("finance-record").map((r) => r.getAttribute("data-record-id"))).toEqual(["rec-9"]));
    expect(screen.getByTestId("finance-record")).toHaveTextContent("damaged");
    // read-only: no control edits or deletes a record
    expect(within(screen.getByTestId("finance-records-panel")).queryByRole("button", { name: /edit|delete|remove/i })).toBeNull();
  });

  it("an error loading the records is shown as the service's refusal", async () => {
    mockRecords.mockRejectedValue(opsRefusal(422, "cursor-invalid"));
    renderTab("owner");
    const refusal = await within(await screen.findByTestId("finance-records-panel")).findByTestId("finance-refusal");
    expect(refusal).toHaveAttribute("data-code", "cursor-invalid");
  });

  it("receipts show their delivery state; an opened receipt says NOT A TAX INVOICE, top and bottom", async () => {
    mockReceipts.mockResolvedValue({
      items: [shopReceipt(), shopReceipt({ id: "rcpt-2", delivery: { event_id: "ev-2", state: "pending", attempts: 0, channels: [] } }),
        shopReceipt({ id: "rcpt-3", delivery: null })],
      next_cursor: null,
    });
    renderTab("owner");
    await waitFor(() => expect(screen.getAllByTestId("shop-receipt-row")).toHaveLength(3));
    expect(screen.getByTestId("shop-receipts-tax-note")).toHaveTextContent("NOT A TAX INVOICE");
    const states = screen.getAllByTestId("receipt-delivery");
    expect(states.map((s) => s.getAttribute("data-state"))).toEqual(["delivered", "pending", ""]);
    expect(states[0]).toHaveTextContent("Delivered in the app");
    expect(states[1]).toHaveTextContent("Not delivered yet");
    expect(states[2]).toHaveTextContent("No delivery record");
    fireEvent.click(screen.getAllByTestId("shop-receipt-open")[0]);
    const receipt = await screen.findByTestId("shop-receipt");
    expect(within(receipt).getByTestId("shop-receipt-tax-notice-top")).toHaveTextContent("NOT A TAX INVOICE");
    expect(within(receipt).getByTestId("shop-receipt-tax-notice-bottom")).toHaveTextContent("NOT A TAX INVOICE");
    expect(within(receipt).getByTestId("commission-status")).toHaveTextContent("Not assessed");
    const channels = within(receipt).getAllByTestId("receipt-channel");
    expect(channels.map((c) => `${c.getAttribute("data-channel")}:${c.getAttribute("data-status")}`)).toEqual(["in_app:delivered", "sms:disabled"]);
  });

  it("the Owner can revoke a delegation with a reason; the service's answer is what is shown", async () => {
    mockDelegations.mockResolvedValue({ items: [delegation()] });
    mockDelegation.mockResolvedValue(delegation({ uses: [] }));
    mockRevoke.mockResolvedValue(delegation({ state: "revoked", uses: [] }));
    renderTab("owner");
    fireEvent.click(await screen.findByTestId("delegation-open"));
    expect(await screen.findByTestId("delegation-detail-state")).toHaveAttribute("data-state", "active");
    expect(screen.getByTestId("delegation-no-uses")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("delegation-revoke-open"));
    const confirm = screen.getByTestId("delegation-revoke-confirm");
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByTestId("delegation-revoke-reason"), { target: { value: "shift ended early" } });
    fireEvent.click(confirm);
    await waitFor(() => expect(mockRevoke).toHaveBeenCalledWith(SESSION, SHOP, "del-1", "shift ended early"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Delegation revoked. It lends nothing from now on."));
  });
});

describe("DelegationsPanel — a Manager lends, bounded by the authority answer", () => {
  const managerAuthority = () => financialAuthority("manager", { allowed: [CASH, REFUND, GRANT, READ, REVOKE], delegable: [CASH] });

  it("offers exactly the actions the answer lists as lendable, to a Staff member of the shop", async () => {
    mockAuthority.mockResolvedValue(managerAuthority());
    renderTab("manager");
    const form = await screen.findByTestId("delegation-grant-form");
    const actions = within(form).getAllByTestId("delegation-action");
    expect(actions.map((a) => a.getAttribute("data-action"))).toEqual([CASH]);        // refund is held but not lendable
    await waitFor(() => expect(within(form).getByTestId("delegation-staff").tagName).toBe("SELECT"));
    expect(within(form).getByRole("option", { name: /user-staff — cashier/ })).toBeInTheDocument();
    expect(mockMembers).toHaveBeenCalledWith(SESSION, BUSINESS, false);
  });

  it("grants with the chosen person, actions, expiry and reason — and shows the service's answer", async () => {
    mockAuthority.mockResolvedValue(managerAuthority());
    mockGrant.mockResolvedValue(delegation());
    renderTab("manager");
    const form = await screen.findByTestId("delegation-grant-form");
    const grant = within(form).getByTestId("delegation-grant");
    expect(grant).toBeDisabled();
    await waitFor(() => expect(within(form).getByTestId("delegation-staff").tagName).toBe("SELECT"));
    fireEvent.change(within(form).getByTestId("delegation-staff"), { target: { value: STAFF } });
    fireEvent.click(within(form).getByTestId("delegation-action"));
    fireEvent.change(within(form).getByTestId("delegation-expires"), { target: { value: "2030-01-01T18:00" } });
    fireEvent.change(within(form).getByTestId("delegation-reason"), { target: { value: "evening shift" } });
    expect(grant).toBeEnabled();
    fireEvent.click(grant);
    await waitFor(() => expect(mockGrant).toHaveBeenCalledTimes(1));
    expect(mockGrant).toHaveBeenCalledWith(SESSION, SHOP, {
      staff_user_uuid: STAFF, actions: [CASH], expires_at: new Date("2030-01-01T18:00").toISOString(), reason: "evening shift",
    });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Delegation granted."));
  });

  it("the server's refusal of a grant is the final word", async () => {
    mockAuthority.mockResolvedValue(managerAuthority());
    mockGrant.mockRejectedValue(opsRefusal(403, "delegation-wider-than-authority", { action: CASH }));
    renderTab("manager");
    const form = await screen.findByTestId("delegation-grant-form");
    await waitFor(() => expect(within(form).getByTestId("delegation-staff").tagName).toBe("SELECT"));
    fireEvent.change(within(form).getByTestId("delegation-staff"), { target: { value: STAFF } });
    fireEvent.click(within(form).getByTestId("delegation-action"));
    fireEvent.change(within(form).getByTestId("delegation-expires"), { target: { value: "2030-01-01T18:00" } });
    fireEvent.change(within(form).getByTestId("delegation-reason"), { target: { value: "evening shift" } });
    fireEvent.click(within(form).getByTestId("delegation-grant"));
    const refusal = await within(form).findByTestId("finance-refusal");
    expect(refusal).toHaveAttribute("data-code", "delegation-wider-than-authority");
    expect(refusal).toHaveTextContent("“Record a cash payment” is not the Manager’s to lend under the financial authority in force.");
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("a Manager who may grant but has nothing lendable is told so — no form", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("manager", { allowed: [CASH, GRANT, READ, REVOKE], delegable: [] }));
    renderTab("manager");
    expect(await screen.findByTestId("delegation-nothing-lendable")).toBeInTheDocument();
    expect(screen.queryByTestId("delegation-grant-form")).toBeNull();
  });

  it("when the service gives no Staff list, the person's ID is typed and the service checks it", async () => {
    mockAuthority.mockResolvedValue(managerAuthority());
    mockMembers.mockResolvedValue({ business_id: BUSINESS, members: [] });
    renderTab("manager");
    const form = await screen.findByTestId("delegation-grant-form");
    await waitFor(() => expect(within(form).getByTestId("delegation-staff-hint")).toHaveTextContent("The service lists no active Staff member for this shop."));
    expect(within(form).getByTestId("delegation-staff").tagName).toBe("INPUT");
  });
});

describe("DelegationsPanel — a Staff member sees its own delegations and what it may do now", () => {
  it("lists the delegations it holds with state, window, actions and its own uses; requests nothing else", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("staff", {
      allowed: [CASH], reason: "delegation-required",
      delegations: [delegation({ uses: [{ record_id: "rec-1", shop_order_id: "order-1", record_type: "payment", permission: CASH,
        amount_cents: 216000, currency: "KES", correlation_id: "c", at: "2026-12-17T09:00:00Z" }] }),
      delegation({ id: "del-0", state: "revoked", uses: [], revocation: { revoked_by: OWNER, revoked_role: "owner", cause: "person", reason: "misuse", revoked_at: "2026-12-16T09:00:00Z" } })],
    }));
    renderTab("staff");
    const held = await screen.findAllByTestId("delegation-held");
    expect(held.map((h) => h.getAttribute("data-state"))).toEqual(["active", "revoked"]);
    expect(held[0]).toHaveTextContent("In force");
    expect(within(held[0]).getByTestId("delegation-actions")).toHaveTextContent("Record a cash payment");
    expect(within(held[0]).getByTestId("delegation-use")).toHaveTextContent("KES 2,160");
    expect(within(held[1]).getByTestId("delegation-revocation")).toHaveTextContent("Reason: misuse");
    // what it may do now: the authority table
    const cash = screen.getAllByTestId("finance-authority-row").find((r) => r.getAttribute("data-permission") === CASH)!;
    expect(cash).toHaveAttribute("data-outcome", "allowed");
    const refund = screen.getAllByTestId("finance-authority-row").find((r) => r.getAttribute("data-permission") === REFUND)!;
    expect(refund).toHaveTextContent("no delegation lends it to you");
    expect(mockDelegations).not.toHaveBeenCalled();
    expect(mockMembers).not.toHaveBeenCalled();
    expect(screen.queryByTestId("delegation-grant-form")).toBeNull();
  });

  it("a Staff member with no delegation is told that it records money only under one", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("staff", { policy: APPROVED, reason: "delegation-required" }));
    renderTab("staff");
    expect(await screen.findByTestId("delegations-held-none")).toHaveTextContent("You hold no delegation here.");
  });
});
