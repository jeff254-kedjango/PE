// TeamNav: the console's staff-and-roles entries come from the backend's introspection — and from nothing else.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, waitFor } from "@testing-library/react";

vi.mock("../../../../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../../../../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../../../../api/governance")>());
});

import { getMyMemberships, listMyInvitations } from "../../../../api/governance";
import {
  BUSINESS, MANAGER, SESSION, STAFF, authority, invitation, myMemberships, refusal, renderTeam,
} from "../../../../test-utils/governanceHarness";
import TeamNav from "./TeamNav";

const mockMemberships = vi.mocked(getMyMemberships);
const mockInvitations = vi.mocked(listMyInvitations);

const renderNav = () => renderTeam(<TeamNav session={SESSION} />, "/trade/sell");
/** Both introspection calls have been answered (or refused) and the result rendered. */
const settled = async () => {
  await waitFor(() => expect(mockMemberships).toHaveBeenCalled());
  await waitFor(() => expect(mockInvitations).toHaveBeenCalled());
  await Promise.all([...mockMemberships.mock.results, ...mockInvitations.mock.results].map((r) => Promise.resolve(r.value).catch(() => undefined)));
  await new Promise((resolve) => setTimeout(resolve, 0));
};

beforeEach(() => {
  vi.resetAllMocks();
  mockMemberships.mockResolvedValue(myMemberships([]));
  mockInvitations.mockResolvedValue({ invitations: [] });
});

describe("TeamNav", () => {
  it("asks the backend who the caller is in which business, and which invitations are waiting", async () => {
    renderNav();
    await settled();
    expect(mockMemberships).toHaveBeenCalledWith(SESSION);
    expect(mockInvitations).toHaveBeenCalledWith(SESSION, "pending");
  });

  it("shows nothing while the backend has not answered", () => {
    mockMemberships.mockReturnValue(new Promise(() => undefined));
    mockInvitations.mockReturnValue(new Promise(() => undefined));
    renderNav();
    expect(screen.queryByTestId("team-nav")).not.toBeInTheDocument();
  });

  it("a person with no authority and no invitation sees no entry at all", async () => {
    renderNav();
    await settled();
    expect(screen.queryByTestId("team-nav")).not.toBeInTheDocument();
    expect(screen.queryByText(/Manage people/)).not.toBeInTheDocument();
    expect(screen.queryByText(/My roles/)).not.toBeInTheDocument();
  });

  it("shows nothing when the backend refuses or cannot be reached — an entry is never assumed", async () => {
    mockMemberships.mockRejectedValue(refusal(503, "unavailable"));
    mockInvitations.mockRejectedValue(refusal(503, "unavailable"));
    renderNav();
    await settled();
    expect(screen.queryByTestId("team-nav")).not.toBeInTheDocument();
  });

  it("an Owner gets “Manage people” for the business, and “My roles”", async () => {
    mockMemberships.mockResolvedValue(myMemberships([authority()]));
    renderNav();
    expect(await screen.findByTestId("team-nav-manage")).toHaveAttribute("href", `/trade/sell/team/businesses/${BUSINESS}`);
    expect(screen.getByTestId("team-nav-manage")).toHaveTextContent(/^Manage people$/);
    expect(screen.getByTestId("team-nav-mine")).toHaveAttribute("href", "/trade/sell/team");
  });

  it("an Owner of two businesses gets one management entry each, named", async () => {
    mockMemberships.mockResolvedValue(myMemberships([authority(), authority({ business_id: "biz-2", business_name: "Duka Mpya" })]));
    renderNav();
    await screen.findAllByTestId("team-nav-manage");
    const links = screen.getAllByTestId("team-nav-manage");
    expect(links.map((l) => l.textContent)).toEqual(["Manage people: Mama Mboga Ltd", "Manage people: Duka Mpya"]);
    expect(links[1]).toHaveAttribute("href", "/trade/sell/team/businesses/biz-2");
  });

  // Reconciliation 2026-12-15 (OD-30, decided 2026-12-08): until then a Manager was a second case of this test
  // ("NO management entry"). A Manager now manages the Staff of its scope — the test below; a Staff member still
  // gets no management entry of any kind.
  it.each([
    ["Staff member", authority({ role: "staff", duty_profile: "cashier", membership_id: "m-2" }), STAFF],
  ] as const)("a %s gets “My roles” and NO management entry", async (_label, own, user) => {
    mockMemberships.mockResolvedValue(myMemberships([own], user));
    renderNav();
    expect(await screen.findByTestId("team-nav-mine")).toHaveTextContent(/^My roles$/);
    expect(screen.queryByTestId("team-nav-manage")).not.toBeInTheDocument();
    expect(screen.queryByTestId("team-nav-manage-staff")).not.toBeInTheDocument();
  });

  it("a Manager gets “Manage staff” for the business (OD-30) — never “Manage people”, which is the Owner’s", async () => {
    mockMemberships.mockResolvedValue(myMemberships([
      authority({ role: "manager", membership_id: "m-1", shop_id: "shop-1" }),
      authority({ role: "manager", membership_id: "m-3", shop_id: "shop-2" }),      // two shops of ONE business: one entry
    ], MANAGER));
    renderNav();
    const links = await screen.findAllByTestId("team-nav-manage-staff");
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute("href", `/trade/sell/team/businesses/${BUSINESS}`);
    expect(links[0]).toHaveTextContent(/^Manage staff$/);
    expect(screen.queryByTestId("team-nav-manage")).not.toBeInTheDocument();
    expect(screen.getByTestId("team-nav-mine")).toHaveTextContent(/^My roles$/);
  });

  it("a person with no authority but a waiting invitation gets “My roles”, counted — and no management entry", async () => {
    mockInvitations.mockResolvedValue({ invitations: [invitation(), invitation({ invitation_id: "i-2" })] });
    renderNav();
    expect(await screen.findByTestId("team-nav-mine")).toHaveTextContent("My roles (2 invitations)");
    expect(screen.queryByTestId("team-nav-manage")).not.toBeInTheDocument();
  });

  it("asks nothing without a commerce session", () => {
    renderTeam(<TeamNav session={null} />);
    expect(mockMemberships).not.toHaveBeenCalled();
    expect(mockInvitations).not.toHaveBeenCalled();
    expect(screen.queryByTestId("team-nav")).not.toBeInTheDocument();
  });
});
