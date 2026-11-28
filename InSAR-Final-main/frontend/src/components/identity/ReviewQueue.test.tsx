import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ReviewQueue } from "./ReviewQueue";
import { PROPOSAL_UID, WSP_A, WSP_B, queuePage, summary } from "../../test-utils/identityFixtures";

describe("ReviewQueue", () => {
  const base = { tab: "open" as const, onTab: vi.fn(), summary: queuePage().summary, loading: false, hasMore: false, onMore: vi.fn(),
    selected: null, onSelect: vi.fn(), band: null, onBand: vi.fn() };

  it("lists proposals with their band, an uncalibrated rank and the identities by wsp_id", async () => {
    const onSelect = vi.fn();
    render(<ReviewQueue {...base} onSelect={onSelect} items={[
      summary(),
      summary({ proposal_uid: "22222222-2222-4333-8444-555555555555", proposal_kind: "asset_asset", candidate_id: null, a_wsp_id: WSP_B,
        band: "auto_match_band", score: 0.9, relationship: "one_to_many" })]} />);
    const items = screen.getAllByTestId("queue-item");
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent("Review band");
    expect(items[0]).toHaveTextContent("rank 0.70");
    expect(items[1]).toHaveTextContent("High-score band");                  // never "auto-merge" or "match"
    expect(items[1]).toHaveTextContent(WSP_B);
    expect(items[1]).toHaveTextContent(WSP_A);
    expect(items[1]).toHaveTextContent("identity ↔ identity · one to many");
    await userEvent.setup().click(items[0]);
    expect(onSelect).toHaveBeenCalledWith(PROPOSAL_UID);
  });

  it("filters by band, pages with 'Load more' and shows a loading state", async () => {
    const onBand = vi.fn(), onMore = vi.fn();
    const { rerender } = render(<ReviewQueue {...base} onBand={onBand} onMore={onMore} hasMore items={[summary()]} />);
    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText("Band"), "review_band");
    expect(onBand).toHaveBeenCalledWith("review_band");
    await user.click(screen.getByRole("button", { name: "Load more" }));
    expect(onMore).toHaveBeenCalledTimes(1);
    rerender(<ReviewQueue {...base} loading items={[]} />);
    expect(screen.getByRole("status")).toHaveTextContent("Loading the queue");
    expect(screen.queryByTestId("queue-empty")).toBeNull();                 // loading is not empty
  });
});
