// OrderMoneyPanel + MoneyActionForm: the money of one shop order on the seller's order view. Everything is
// drawn from the service's answers — the financial authority (default deny unless the Owner approved one), the
// introspection, the order's financial read — and every write is ONE intent with ONE Idempotency-Key.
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
import type { PermissionsMineOut } from "../../../../api/governance";
import type { ShopOrder } from "../../../../api/shopOperations";
import { MANAGER, OWNER, SESSION, SHOP, STAFF, approval, renderTeam } from "../../../../test-utils/governanceHarness";
import { ORDER, opsPermissions, opsRefusal, shopOrder } from "../../../../test-utils/shopOpsHarness";
import {
  APPROVED, DEFAULT_DENY, FINANCE_NETWORK_FUNCTIONS, delegation, financialAuthority, financialWrite, orderFinancial,
  record, settlement, shopReceipt, unpaid,
} from "../../../../test-utils/financeHarness";
import OrderMoneyPanel from "./OrderMoneyPanel";

const mockAuthority = vi.mocked(fin.getFinancialAuthority);
const mockSend = vi.mocked(fin.sendMoneyIntent);
const mockRead = vi.mocked(fin.getOrderFinancial);
const mockApproval = vi.mocked(gov.getApproval);

const CASH = "payments.cash.record";
const REFUND = "payments.refund.issue";
/** The introspection of the general engine: only the Owner reads the financial records. */
const mineOf = (role: "owner" | "manager" | "staff"): PermissionsMineOut =>
  opsPermissions(role, { "records.statement.read": role === "owner" ? "allowed" : "denied", "records.receipt.read": role === "owner" ? "allowed" : "denied" });

function renderPanel(role: "owner" | "manager" | "staff" = "manager", order: ShopOrder = shopOrder()) {
  const me = role === "owner" ? OWNER : role === "manager" ? MANAGER : STAFF;
  return renderTeam(<OrderMoneyPanel session={SESSION} shopId={SHOP} order={order} mine={mineOf(role)} me={me} />);
}
const openAction = async (action: string) => {
  const buttons = await screen.findAllByTestId("money-open");
  fireEvent.click(buttons.find((b) => b.getAttribute("data-action") === action)!);
  return screen.findByTestId("money-form");
};
const sent = (n: number) => mockSend.mock.calls[n][3];

beforeEach(() => {
  vi.resetAllMocks();
});

describe("OrderMoneyPanel — default deny (no Owner-approved financial authority: the production default)", () => {
  it("says that no financial authority is in force, shows the policy verbatim, and offers no action", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("manager"));
    renderPanel("manager");
    const notice = await screen.findByTestId("finance-default-deny");
    expect(notice).toHaveTextContent("No financial authority is in force — recording payments is disabled.");
    expect(notice).toHaveAttribute("role", "note");
    expect(screen.getByTestId("finance-policy-label")).toHaveTextContent(DEFAULT_DENY);
    expect(screen.getByTestId("finance-policy")).toHaveAttribute("data-default-deny", "true");
    expect(screen.queryByTestId("money-open")).toBeNull();
    expect(screen.getByTestId("money-none-offered")).toHaveTextContent("The service allows you no financial action on this order.");
  });

  it("does not hide the reason: every denied action is listed with why", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("manager"));
    renderPanel("manager");
    const rows = await screen.findAllByTestId("money-denied-row");
    expect(rows).toHaveLength(7);
    for (const row of rows) {
      expect(row).toHaveAttribute("data-reason", "permission-denied");
      expect(row).toHaveTextContent("Not allowed: no financial authority is in force");
    }
  });

  it("never sends a payment and never reads the Owner-only records for a Manager", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("manager"));
    renderPanel("manager");
    await screen.findByTestId("finance-default-deny");
    expect(mockSend).not.toHaveBeenCalled();
    expect(mockRead).not.toHaveBeenCalled();
    expect(screen.getByTestId("finance-state-word")).toHaveTextContent("Money state reported on the order: No payment recorded (“none”).");
    expect(screen.getByTestId("finance-state-word")).toHaveTextContent("to the Owner only");
  });

  it("when the service does not answer the authority question, nothing is offered and nothing is claimed", async () => {
    mockAuthority.mockRejectedValue(opsRefusal(404, "not-found"));
    renderPanel("manager");
    const refusal = await screen.findByTestId("finance-refusal");
    expect(refusal).toHaveAttribute("data-code", "not-found");
    expect(screen.queryByTestId("finance-default-deny")).toBeNull();
    expect(screen.queryByTestId("money-actions")).toBeNull();
    expect(mockSend).not.toHaveBeenCalled();
  });
});

describe("OrderMoneyPanel — what is offered follows the authority answer", () => {
  it("a Manager the authority allows cash only: one action, for the order's total, nothing else", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("manager", { allowed: [CASH] }));
    renderPanel("manager");
    const buttons = await screen.findAllByTestId("money-open");
    expect(buttons.map((b) => b.getAttribute("data-action"))).toEqual(["cash"]);
    expect(screen.queryByTestId("finance-default-deny")).toBeNull();
    expect(screen.getByTestId("finance-policy-label")).toHaveTextContent(APPROVED);
    expect(screen.getAllByTestId("money-denied-row")).toHaveLength(6);
  });

  it("the Owner is read-only: the records are read, no action is offered, and the reason is the Owner's", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("owner", { policy: APPROVED }));
    mockRead.mockResolvedValue(orderFinancial());
    renderPanel("owner", shopOrder({ financial_state: "settled" }));
    expect(await screen.findByTestId("finance-state")).toHaveTextContent("Paid and settled");
    expect(mockRead).toHaveBeenCalledWith(SESSION, SHOP, ORDER);
    expect(screen.queryByTestId("money-open")).toBeNull();
    expect((await screen.findAllByTestId("money-denied-row"))[0]).toHaveTextContent("the Owner reads the financial records and never writes them");
    expect(screen.getByTestId("finance-reconciles")).toHaveAttribute("data-reconciles", "true");
    expect(screen.getByTestId("finance-chain")).toHaveAttribute("data-verified", "true");
    expect(screen.getAllByTestId("finance-record").map((r) => r.getAttribute("data-record-type"))).toEqual(["payment", "settlement"]);
    expect(screen.queryByTestId("finance-integrity-alert")).toBeNull();
  });

  it("commission is shown only as not assessed — never an amount", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("owner", { policy: APPROVED }));
    mockRead.mockResolvedValue(orderFinancial({ records: [record(), settlement({ commission_cents: 6480, net_to_shop_cents: 209520 })] }));
    renderPanel("owner", shopOrder({ financial_state: "settled" }));
    const status = await screen.findByTestId("commission-status");
    expect(status).toHaveAttribute("data-status", "not_assessed");
    expect(status).toHaveTextContent("Not assessed");
    expect(screen.getByTestId("order-money").textContent).not.toMatch(/64\.80|2,095\.20|209520|6480/);
  });

  it("a broken chain or a failed reconciliation is said, loudly", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("owner", { policy: APPROVED }));
    const f = orderFinancial({ chain_verified: false });
    f.totals.reconciles = false;
    mockRead.mockResolvedValue(f);
    renderPanel("owner", shopOrder({ financial_state: "settled" }));
    expect(await screen.findByTestId("finance-integrity-alert")).toHaveAttribute("role", "alert");
    expect(screen.getByTestId("finance-chain")).toHaveTextContent("NOT VERIFIED");
    expect(screen.getByTestId("finance-reconciles")).toHaveTextContent("DOES NOT RECONCILE");
  });

  it("a Staff member without a delegation: the reason is the delegation's, and nothing is offered", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("staff", { policy: APPROVED, reason: "delegation-required" }));
    renderPanel("staff");
    const rows = await screen.findAllByTestId("money-denied-row");
    expect(rows[0]).toHaveAttribute("data-reason", "delegation-required");
    expect(rows[0]).toHaveTextContent("no delegation lends it to you");
    expect(screen.queryByTestId("money-open")).toBeNull();
  });

  it("a Staff member whose delegation lends cash is offered cash — because the authority answer says allowed", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("staff", { allowed: [CASH], reason: "delegation-required", delegations: [delegation()] }));
    renderPanel("staff");
    expect((await screen.findAllByTestId("money-open")).map((b) => b.getAttribute("data-action"))).toEqual(["cash"]);
  });

  it("a paid order offers the corrections the authority allows, not a second payment", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("manager", { allowed: [CASH, REFUND, "payments.reversal.issue"] }));
    renderPanel("manager", shopOrder({ financial_state: "settled" }));
    expect((await screen.findAllByTestId("money-open")).map((b) => b.getAttribute("data-action"))).toEqual(["refund", "reversal"]);
  });

  it("the rail payment is labelled an inert stub before anything is sent", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("manager", { allowed: ["payments.payment.take"] }));
    renderPanel("manager");
    await openAction("rail");
    expect(screen.getByTestId("money-help")).toHaveTextContent("INERT STUB — no money moves.");
    expect(screen.getByTestId("money-help")).toHaveAttribute("role", "note");
  });
});

describe("MoneyActionForm — recording a cash payment", () => {
  beforeEach(() => {
    mockAuthority.mockResolvedValue(financialAuthority("manager", { allowed: [CASH, REFUND] }));
  });

  it("sends the order's total with one Idempotency-Key, then shows the service's answer and the receipt", async () => {
    mockSend.mockResolvedValue(financialWrite());
    renderPanel("manager");
    await openAction("cash");
    expect(screen.getByTestId("money-amount-fixed")).toHaveTextContent("KES 2,160");
    fireEvent.click(screen.getByTestId("money-submit"));
    await screen.findByTestId("shop-receipt");
    expect(mockSend).toHaveBeenCalledTimes(1);
    expect(mockSend.mock.calls[0].slice(0, 3)).toEqual([SESSION, SHOP, ORDER]);
    expect(sent(0).action).toBe("cash");
    expect(sent(0).body).toEqual({ amount_cents: 216000, currency: "KES" });
    expect(sent(0).idempotencyKey).toMatch(/^[0-9a-f-]{32,36}$/);
    expect(sent(0).approvalId).toBeUndefined();
    expect(screen.getByTestId("finance-state")).toHaveTextContent("Paid and settled");
    expect(screen.getByTestId("finance-from-write")).toBeInTheDocument();
    expect(screen.getAllByTestId("finance-record").map((r) => r.getAttribute("data-record-type"))).toEqual(["payment", "settlement"]);
    expect(screen.getByTestId("shop-receipt-tax-notice-top")).toHaveTextContent("NOT A TAX INVOICE");
    expect(screen.getByTestId("shop-receipt-tax-notice-bottom")).toHaveTextContent("NOT A TAX INVOICE");
    expect(within(screen.getByTestId("shop-receipt")).getByTestId("commission-status")).toHaveAttribute("data-status", "not_assessed");
    expect(screen.getByTestId("receipt-delivery")).toHaveAttribute("data-state", "delivered");
    expect(toast.success).toHaveBeenCalledWith("Payment recorded.");
    // the Manager still does not read the Owner-only route
    expect(mockRead).not.toHaveBeenCalled();
  });

  it("an unknown outcome keeps the intent: “Send again” repeats the SAME body with the SAME key", async () => {
    mockSend.mockRejectedValueOnce(new TypeError("Failed to fetch")).mockResolvedValueOnce(financialWrite({ replayed: true }));
    renderPanel("manager");
    await openAction("cash");
    fireEvent.click(screen.getByTestId("money-submit"));
    const unknown = await screen.findByTestId("money-unknown");
    expect(unknown).toHaveTextContent("it is not known whether this was recorded");
    expect(screen.queryByTestId("money-submit")).toBeNull();          // no second, different attempt can be started
    fireEvent.click(screen.getByTestId("money-retry"));
    await screen.findByTestId("shop-receipt");
    expect(mockSend).toHaveBeenCalledTimes(2);
    expect(sent(1).idempotencyKey).toBe(sent(0).idempotencyKey);
    expect(sent(1).body).toEqual(sent(0).body);
    expect(toast.success).toHaveBeenCalledWith("The service had already recorded this request — nothing was written twice.");
  });

  it("a server fault (5xx) is also an unknown outcome: same key on the retry", async () => {
    mockSend.mockRejectedValueOnce(opsRefusal(502, "rail-failed")).mockResolvedValueOnce(financialWrite());
    renderPanel("manager");
    await openAction("cash");
    fireEvent.click(screen.getByTestId("money-submit"));
    fireEvent.click(await screen.findByTestId("money-retry"));
    await screen.findByTestId("shop-receipt");
    expect(sent(1).idempotencyKey).toBe(sent(0).idempotencyKey);
  });

  it("a new intent gets a new key (a refund after the payment)", async () => {
    mockSend.mockResolvedValueOnce(financialWrite()).mockResolvedValueOnce(financialWrite({
      record: record({ id: "rec-3", seq: 3, record_type: "refund", amount_cents: 5000, effect_cents: -5000, reason: "damaged", state_after: "partially_refunded" }),
      settlement: null, receipt: null, financial: orderFinancial({ financial_state: "partially_refunded", records: null }),
    }));
    renderPanel("manager");
    await openAction("cash");
    fireEvent.click(screen.getByTestId("money-submit"));
    await screen.findByTestId("shop-receipt");
    await openAction("refund");
    fireEvent.change(screen.getByTestId("money-amount"), { target: { value: "50" } });
    fireEvent.change(screen.getByTestId("money-reason"), { target: { value: "damaged" } });
    fireEvent.click(screen.getByTestId("money-submit"));
    await waitFor(() => expect(mockSend).toHaveBeenCalledTimes(2));
    expect(sent(1).action).toBe("refund");
    expect(sent(1).body).toEqual({ amount_cents: 5000, reason: "damaged" });
    expect(sent(1).idempotencyKey).not.toBe(sent(0).idempotencyKey);
    expect(await screen.findByTestId("finance-state")).toHaveTextContent("Partially refunded");
  });

  it.each([
    ["idempotency-key-reused", "already stood for a DIFFERENT request"],
    ["idempotency-key-unverifiable", "cannot confirm it is the same request"],
  ])("409 %s: said plainly, nothing claimed, and the next attempt is a new intent", async (code, words) => {
    mockSend.mockRejectedValueOnce(opsRefusal(409, code)).mockResolvedValueOnce(financialWrite());
    renderPanel("manager");
    await openAction("cash");
    fireEvent.click(screen.getByTestId("money-submit"));
    const refusal = await screen.findByTestId("finance-refusal");
    expect(refusal).toHaveAttribute("data-code", code);
    expect(refusal).toHaveTextContent(words);
    expect(refusal).toHaveTextContent("Nothing was written.");
    expect(screen.queryByTestId("shop-receipt")).toBeNull();
    expect(screen.queryByTestId("money-retry")).toBeNull();           // not an unknown outcome: no blind repeat
    fireEvent.click(screen.getByTestId("money-submit"));
    await screen.findByTestId("shop-receipt");
    expect(sent(1).idempotencyKey).not.toBe(sent(0).idempotencyKey);
  });

  it("409 already-paid shows the state the refusal carries and records nothing", async () => {
    mockSend.mockRejectedValue(opsRefusal(409, "already-paid", { financial_state: "settled" }));
    renderPanel("manager");
    await openAction("cash");
    fireEvent.click(screen.getByTestId("money-submit"));
    const refusal = await screen.findByTestId("finance-refusal");
    expect(refusal).toHaveTextContent("A payment is already recorded for this order (state reported: “settled”). Nothing was written.");
    expect(screen.queryByTestId("shop-receipt")).toBeNull();
  });

  it("a refusal for lack of authority (403) is shown and the authority is asked again", async () => {
    mockSend.mockRejectedValue(opsRefusal(403, "permission-denied", {}, CASH));
    renderPanel("manager");
    await openAction("cash");
    const before = mockAuthority.mock.calls.length;
    fireEvent.click(screen.getByTestId("money-submit"));
    expect(await screen.findByTestId("finance-refusal")).toHaveTextContent(`The service refuses this to you now (permission: ${CASH}). Nothing was written.`);
    await waitFor(() => expect(mockAuthority.mock.calls.length).toBeGreaterThan(before));
  });

  it("a refund needs an amount and a reason before it can be sent", async () => {
    renderPanel("manager", shopOrder({ financial_state: "settled" }));
    await openAction("refund");
    const submit = screen.getByTestId("money-submit");
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByTestId("money-amount"), { target: { value: "12.50" } });
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByTestId("money-reason"), { target: { value: "ok" } });
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByTestId("money-reason"), { target: { value: "wrong size" } });
    expect(submit).toBeEnabled();
    expect(mockSend).not.toHaveBeenCalled();
  });
});

describe("MoneyActionForm — an action that needs approval", () => {
  beforeEach(() => {
    mockAuthority.mockResolvedValue(financialAuthority("manager", { approval: [REFUND] }));
  });

  async function attemptRefund() {
    renderPanel("manager", shopOrder({ financial_state: "settled" }));
    const form = await openAction("refund");
    expect(form).toHaveAttribute("data-outcome", "approval_required");
    expect(screen.getByTestId("money-needs-approval")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("money-amount"), { target: { value: "100" } });
    fireEvent.change(screen.getByTestId("money-reason"), { target: { value: "returned item" } });
    fireEvent.click(screen.getByTestId("money-submit"));
    return screen.findByTestId("money-approval");
  }

  it("the refused attempt shows the request it filed; nothing is recorded; the retry waits for the decision", async () => {
    const { ShopOpsError } = await import("../../../../api/shopOperations");
    mockSend.mockRejectedValueOnce(new ShopOpsError(403, "approval-required", REFUND, "ap-7"));   // the envelope carries the request id
    mockApproval.mockResolvedValue(approval({ approval_id: "ap-7", permission: REFUND, state: "pending", requested_by: MANAGER }));
    const card = await attemptRefund();
    expect(card).toHaveAttribute("data-approval-id", "ap-7");
    expect(card).toHaveTextContent("Nothing was recorded. This needs approval: request ap-7 was filed");
    expect(screen.getByTestId("money-approval-link")).toHaveAttribute("href", `/trade/sell/team/shops/${SHOP}`);
    expect(await screen.findByTestId("money-approval-state")).toHaveTextContent("Pending");
    expect(screen.getByTestId("money-approval-retry")).toBeDisabled();
    expect(mockApproval).toHaveBeenCalledWith(SESSION, SHOP, "ap-7");
    expect(mockSend).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("shop-receipt")).toBeNull();
  });

  it("once approved, the SAME request is sent again with the approval id and the same key", async () => {
    const { ShopOpsError } = await import("../../../../api/shopOperations");
    mockSend.mockRejectedValueOnce(new ShopOpsError(403, "approval-required", REFUND, "ap-7")).mockResolvedValueOnce(financialWrite({
      record: record({ id: "rec-3", record_type: "refund" }), settlement: null, receipt: null,
      financial: orderFinancial({ financial_state: "partially_refunded" }),
    }));
    mockApproval.mockResolvedValueOnce(approval({ approval_id: "ap-7", state: "pending" }))
      .mockResolvedValue(approval({ approval_id: "ap-7", state: "approved", decided_by: OWNER, decided_role: "owner" }));
    await attemptRefund();
    await screen.findByTestId("money-approval-state");
    fireEvent.click(screen.getByTestId("money-approval-check"));
    await waitFor(() => expect(screen.getByTestId("money-approval-state")).toHaveTextContent("Approved"));
    const retry = screen.getByTestId("money-approval-retry");
    expect(retry).toBeEnabled();
    fireEvent.click(retry);
    await waitFor(() => expect(mockSend).toHaveBeenCalledTimes(2));
    expect(sent(1).approvalId).toBe("ap-7");
    expect(sent(1).idempotencyKey).toBe(sent(0).idempotencyKey);
    expect(sent(1).body).toEqual(sent(0).body);
    expect(sent(1).body).toEqual({ amount_cents: 10000, reason: "returned item" });
    expect(await screen.findByTestId("finance-state")).toHaveTextContent("Partially refunded");
  });

  it("a rejected request can no longer be used: the retry stays disabled and the person is told", async () => {
    const { ShopOpsError } = await import("../../../../api/shopOperations");
    mockSend.mockRejectedValueOnce(new ShopOpsError(403, "approval-required", REFUND, "ap-7"));
    mockApproval.mockResolvedValue(approval({ approval_id: "ap-7", state: "rejected", decided_by: OWNER, decided_role: "owner" }));
    await attemptRefund();
    expect(await screen.findByTestId("money-approval-closed")).toHaveTextContent("The request is rejected");
    expect(screen.getByTestId("money-approval-retry")).toBeDisabled();
    fireEvent.click(screen.getByTestId("money-discard"));
    await waitFor(() => expect(screen.queryByTestId("money-approval")).toBeNull());
    expect(screen.getByTestId("money-submit")).toBeInTheDocument();
  });

  it("an approval the service no longer honours (approval-invalid) ends the intent", async () => {
    const { ShopOpsError } = await import("../../../../api/shopOperations");
    mockSend.mockRejectedValueOnce(new ShopOpsError(403, "approval-required", REFUND, "ap-7"))
      .mockRejectedValueOnce(new ShopOpsError(403, "approval-invalid", REFUND));
    mockApproval.mockResolvedValue(approval({ approval_id: "ap-7", state: "approved" }));
    await attemptRefund();
    await waitFor(() => expect(screen.getByTestId("money-approval-retry")).toBeEnabled());
    fireEvent.click(screen.getByTestId("money-approval-retry"));
    const refusal = await screen.findByTestId("finance-refusal");
    expect(refusal).toHaveAttribute("data-code", "approval-invalid");
    expect(screen.queryByTestId("money-approval")).toBeNull();
  });
});

describe("OrderMoneyPanel — keyboard and names", () => {
  it("every control of the form has an accessible name and is reachable as a form control", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("manager", { allowed: ["payments.correction.record"] }));
    renderPanel("manager", shopOrder({ financial_state: "settled" }));
    await openAction("correction");
    expect(screen.getByRole("form", { name: "Correction" })).toBeInTheDocument();
    expect(screen.getByLabelText(/^Amount \(KES\)/)).toBeInTheDocument();
    expect(screen.getByLabelText("Direction")).toBeInTheDocument();
    expect(screen.getByLabelText(/^Record it refers to/)).toBeInTheDocument();
    expect(screen.getByLabelText(/^Reason/)).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Money" })).toBeInTheDocument();
  });

  it("only the arranged client functions were called", async () => {
    mockAuthority.mockResolvedValue(financialAuthority("manager"));
    renderPanel("manager");
    await screen.findByTestId("finance-default-deny");
    for (const name of FINANCE_NETWORK_FUNCTIONS) {
      if (name !== "getFinancialAuthority") expect(vi.mocked(fin[name]), name).not.toHaveBeenCalled();
    }
    expect(shopReceipt().tax_notice).toBe("NOT A TAX INVOICE");
    expect(unpaid().financial_state).toBe("none");
  });
});
