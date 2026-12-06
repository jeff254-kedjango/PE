// DecisionLog: the Owner's read-only activity log, paged with `before`.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor } from "@testing-library/react";

vi.mock("../../../../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../../../../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../../../../api/governance")>());
});

import { listPermissionDecisions } from "../../../../api/governance";
import { DECISIONS_PAGE_SIZE } from "../../../../hooks/useGovernance";
import { BUSINESS, MANAGER, OWNER, SESSION, SHOP, STAFF, decision, refusal, renderTeam } from "../../../../test-utils/governanceHarness";
import DecisionLog from "./DecisionLog";

const mockList = vi.mocked(listPermissionDecisions);
const SHOPS = [{ shop_id: SHOP, name: "Mama Mboga Kiambu" }];

const renderLog = () => renderTeam(<DecisionLog session={SESSION} businessId={BUSINESS} shops={SHOPS} me={OWNER} />);
const rows = () => screen.getAllByTestId("log-row");
const page = (n: number, from = 0) => ({
  business_id: BUSINESS,
  decisions: Array.from({ length: n }, (_, i) => decision({
    decision_id: `d-${from + i}`,
    created_at: new Date(Date.UTC(2026, 11, 6, 8, 0, 0) - (from + i) * 60_000).toISOString(),
  })),
});

beforeEach(() => {
  vi.resetAllMocks();
});

describe("DecisionLog", () => {
  it("says it is loading, then that nothing is recorded", async () => {
    let answer: (v: ReturnType<typeof page>) => void = () => undefined;
    mockList.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    renderLog();
    expect(screen.getByRole("status")).toHaveTextContent("Loading the log…");
    answer(page(0));
    expect(await screen.findByTestId("log-empty")).toHaveTextContent("Nothing has been recorded yet.");
    expect(screen.queryByTestId("log-older")).not.toBeInTheDocument();
  });

  it("asks for the first page with the page size and no `before`", async () => {
    mockList.mockResolvedValue(page(1));
    renderLog();
    await screen.findByTestId("log-table");
    expect(mockList).toHaveBeenCalledWith(SESSION, BUSINESS, { shop_id: undefined, limit: DECISIONS_PAGE_SIZE, before: undefined });
  });

  it("shows who did what: person, role, scope, permission, result, operation and the approver", async () => {
    mockList.mockResolvedValue({ business_id: BUSINESS, decisions: [
      decision(),
      decision({ decision_id: "d-2", actor_user_uuid: STAFF, actor_role: "staff", duty_profile: "cashier", shop_id: SHOP,
        permission: "inventory.stock.adjust", outcome: "approval_required", effect: "performed",
        operation_ref: "PATCH /api/v1/listings/l-1/stock", approval_id: "ap-1", approver_user_uuid: MANAGER,
        detail: "{\"listing_id\": \"l-1\"}" }),
      decision({ decision_id: "d-3", actor_user_uuid: MANAGER, actor_role: "manager", permission: "staff.member.read",
        outcome: "denied", effect: "refused", reason: "permission-denied" }),
    ] });
    renderLog();
    await screen.findByTestId("log-table");
    const [first, second, third] = rows();
    expect(first).toHaveTextContent(OWNER);
    expect(first).toHaveTextContent("(you)");
    expect(first).toHaveTextContent("Owner");
    expect(first).toHaveTextContent("Whole business");
    expect(first).toHaveTextContent("staff.invitation.create");
    expect(first).toHaveTextContent("Done");
    expect(second).toHaveTextContent("Staff (cashier)");
    expect(second).toHaveTextContent("Shop: Mama Mboga Kiambu");
    expect(second).toHaveTextContent("Needs approval");
    expect(second).toHaveTextContent(MANAGER); // the approver
    expect(second).toHaveTextContent("PATCH /api/v1/listings/l-1/stock");
    expect(third).toHaveAttribute("data-effect", "refused");
    expect(third).toHaveTextContent("Refused");
    expect(third).toHaveTextContent("permission-denied");
  });

  it("is read-only: no control changes an entry", async () => {
    mockList.mockResolvedValue(page(2));
    renderLog();
    await screen.findByTestId("log-table");
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(screen.queryAllByRole("textbox")).toHaveLength(0);
  });

  it("“Show older” asks for the rows before the oldest one shown; a short page ends the paging", async () => {
    const first = page(DECISIONS_PAGE_SIZE);
    mockList.mockResolvedValueOnce(first).mockResolvedValueOnce(page(3, DECISIONS_PAGE_SIZE));
    renderLog();
    await screen.findByTestId("log-table");
    expect(rows()).toHaveLength(DECISIONS_PAGE_SIZE);
    fireEvent.click(screen.getByTestId("log-older"));
    await waitFor(() => expect(rows()).toHaveLength(DECISIONS_PAGE_SIZE + 3));
    expect(mockList).toHaveBeenLastCalledWith(SESSION, BUSINESS, {
      shop_id: undefined, limit: DECISIONS_PAGE_SIZE, before: first.decisions[DECISIONS_PAGE_SIZE - 1].created_at,
    });
    expect(screen.queryByTestId("log-older")).not.toBeInTheDocument();
  });

  it("a refusal while paging keeps the rows already shown and says older entries could not be loaded", async () => {
    mockList.mockResolvedValueOnce(page(DECISIONS_PAGE_SIZE)).mockRejectedValueOnce(refusal(404, "not-found"));
    renderLog();
    await screen.findByTestId("log-table");
    fireEvent.click(screen.getByTestId("log-older"));
    const alert = await screen.findByTestId("team-refusal");
    expect(alert).toHaveTextContent("Couldn’t load older entries.");
    expect(rows()).toHaveLength(DECISIONS_PAGE_SIZE);
  });

  it("the shop filter is the backend’s shop_id", async () => {
    mockList.mockResolvedValue(page(1));
    renderLog();
    await screen.findByTestId("log-table");
    fireEvent.change(screen.getByTestId("log-shop"), { target: { value: SHOP } });
    await waitFor(() => expect(mockList).toHaveBeenLastCalledWith(SESSION, BUSINESS, {
      shop_id: SHOP, limit: DECISIONS_PAGE_SIZE, before: undefined,
    }));
  });

  it.each([
    [404, "not-found", /no role in it/],
    [403, "permission-denied", /Your role does not allow this/],
  ])("shows the backend’s refusal (%i %s) and no entries", async (status, code, text) => {
    mockList.mockRejectedValue(refusal(status, code));
    renderLog();
    const alert = await screen.findByTestId("team-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent(text);
    expect(screen.queryByTestId("log-table")).not.toBeInTheDocument();
  });
});
