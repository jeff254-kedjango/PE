// TeamPage: the member side — the caller's own invitations and roles.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import { Route, Routes } from "react-router";

vi.mock("../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../api/governance")>());
});
vi.mock("../context/AuthContext", () => ({
  useAuth: vi.fn(() => ({ isAuthenticated: true, token: "t", user: { id: "u-1" } })),
}));
vi.mock("../hooks/useCommerceSession", () => ({
  useCommerceSession: vi.fn(() => ({ session: { token: "ctok", commerce_url: "http://c" }, isLoading: false, error: null })),
}));
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import * as api from "../api/governance";
import { useAuth } from "../context/AuthContext";
import { useCommerceSession } from "../hooks/useCommerceSession";
import { GOVERNANCE_NETWORK_FUNCTIONS } from "../test-utils/governanceMock";

import {
  BUSINESS, OWNER, SESSION, STAFF, authority, catalogue, invitation, myMemberships, refusal, renderTeam,
} from "../test-utils/governanceHarness";
import TeamPage from "./TeamPage";

const mockMemberships = vi.mocked(api.getMyMemberships);
const mockInvitations = vi.mocked(api.listMyInvitations);
const mockCatalogue = vi.mocked(api.getPermissionCatalogue);

const renderPage = () =>
  renderTeam(<Routes><Route path="/trade/sell/team" element={<TeamPage />} /></Routes>, "/trade/sell/team");

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(useAuth).mockReturnValue({ isAuthenticated: true, token: "t", user: { id: "u-1" } } as ReturnType<typeof useAuth>);
  vi.mocked(useCommerceSession).mockReturnValue({ session: SESSION, isLoading: false, error: null });
  mockMemberships.mockResolvedValue(myMemberships([], STAFF));
  mockInvitations.mockResolvedValue({ invitations: [] });
  mockCatalogue.mockResolvedValue(catalogue());
});

describe("TeamPage", () => {
  it("a person with no role and no invitation: both said plainly, their own user id shown, nothing to manage", async () => {
    renderPage();
    expect(await screen.findByTestId("my-roles-empty")).toBeInTheDocument();
    expect(await screen.findByTestId("my-invitations-empty")).toBeInTheDocument();
    expect(screen.getByTestId("my-user-id")).toHaveTextContent(STAFF);
    expect(screen.queryByTestId("my-role-manage")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Seller console" })).toHaveAttribute("href", "/trade/sell");
  });

  it("only asks for the caller’s own records — never a business’s", async () => {
    renderPage();
    await screen.findByTestId("my-roles-empty");
    const called = GOVERNANCE_NETWORK_FUNCTIONS.filter((name) => vi.mocked(api[name]).mock.calls.length > 0);
    expect([...called].sort()).toEqual(["getMyMemberships", "getPermissionCatalogue", "listMyInvitations"]);
  });

  it("an invited person sees the invitation with the duty profile titled from the catalogue", async () => {
    mockInvitations.mockResolvedValue({ invitations: [invitation()] });
    renderPage();
    const card = await screen.findByTestId("my-invitation");
    await waitFor(() => expect(card).toHaveTextContent("Staff — Cashier"));
    expect(screen.getByTestId("my-invitation-accept")).toBeInTheDocument();
  });

  it("an Owner sees the role with the way to manage the business", async () => {
    mockMemberships.mockResolvedValue(myMemberships([authority()], OWNER));
    renderPage();
    expect(await screen.findByTestId("my-role-manage")).toHaveAttribute("href", `/trade/sell/team/businesses/${BUSINESS}`);
  });

  it("works without the catalogue: the duty profile’s key is shown instead of its title", async () => {
    mockCatalogue.mockRejectedValue(refusal(503, "unavailable"));
    mockInvitations.mockResolvedValue({ invitations: [invitation()] });
    renderPage();
    expect(await screen.findByTestId("my-invitation")).toHaveTextContent("Staff — cashier");
  });

  it("shows the backend’s refusal when the roles cannot be loaded, and no role is assumed", async () => {
    mockMemberships.mockRejectedValue(refusal(503, "unavailable"));
    renderPage();
    await waitFor(() => expect(screen.getByText(/Couldn’t load your roles\./)).toBeInTheDocument());
    expect(screen.queryByTestId("my-roles-list")).not.toBeInTheDocument();
    expect(screen.queryByTestId("my-role-manage")).not.toBeInTheDocument();
  });

  it("says it is connecting while the commerce session is being minted, and asks nothing yet", () => {
    vi.mocked(useCommerceSession).mockReturnValue({ session: null, isLoading: true, error: null });
    renderPage();
    expect(screen.getByRole("status")).toHaveTextContent("Connecting…");
    for (const name of GOVERNANCE_NETWORK_FUNCTIONS) expect(vi.mocked(api[name]), name).not.toHaveBeenCalled();
  });

  it("signed out: the sign-in gate", () => {
    vi.mocked(useAuth).mockReturnValue({ isAuthenticated: false, token: null, user: null } as ReturnType<typeof useAuth>);
    vi.mocked(useCommerceSession).mockReturnValue({ session: null, isLoading: false, error: null });
    renderPage();
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login?next=trade/sell");
  });
});
