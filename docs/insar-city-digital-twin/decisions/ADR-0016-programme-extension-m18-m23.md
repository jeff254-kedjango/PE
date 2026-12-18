# ADR-0016: Programme extension — the product vision integrated as milestones M13 – M23

- **Decision ID:** ADR-0016
- **Status:** **Recorded at the Project Owner's instruction (2026-12-17) as the planning integration.** M18 – M23 as
  *governing* scope, and their acceptance criteria: **OPEN** — owner decision OD-46. Not implemented.
- **Date:** 2026-12-17

## Problem
The Owner supplied a product vision (WeesStock intelligence and funding, the supplier and procurement network,
platform security and governance, Mobile and Desktop, agentic services and integrations, country-aware tax and
invoicing, Mobility, Relay) and a ten-milestone discussion proposal (M13 – M22), and instructed: *"the integration
should be from M13 to M23; make sure you capture the scope, design decisions and the relevant decisions we made."*
The roadmap (07) ended at M17, described as the final milestone. The vision's own evidence section records that the
crowdfunding mechanism and the external supplier network were not allocated anywhere in M1 – M17.

## Decision
1. M13 – M17 keep their numbers, order, objectives and acceptance criteria. Nothing of the vision is absorbed into
   them.
2. Six milestones are added after M17 — **M18** Mobile, Desktop, Product Experience and Platform Control Plane;
   **M19** Supplier Network, Procurement and WeesStock Intelligence; **M20** Country-Aware Finance, Tax, Invoicing
   and WeesStock Funding; **M21** Mobility; **M22** Relay (a delivery type within Mobility, own gate); **M23**
   Controlled Agentic Services and Integrations. Their one definition is
   [`docs/product/roadmap-m13-m23.md`](../../product/roadmap-m13-m23.md); 07 carries summary rows and the graph.
3. The cross-platform control and security foundations (workstream E of the Owner's strategy document) are placed
   in M18, before the products that depend on them.
4. M17 is described as the final milestone **of the original M1 – M17 programme**.
5. Acceptance criteria for M18 – M23 are taken from the source documents' own tests and measures, are labelled
   *proposed — require Owner approval*, and contain no invented numeric threshold.

## Alternatives considered
(a) Keep the proposal's ten milestones with Relay and agents sharing M22 — rejected by the proposal's own
refinement (Relay belongs with Mobility under its own gate; the agentic release should be controlled and separate)
and by the Owner's M13 – M23 instruction. (b) Add the new products as work packages of M13 – M17 — rejected: the
proposal's first safeguard is that M13 – M17 are preserved without absorbing new products. (c) Leave security
foundations to M17 — rejected: the strategy document states that core security is not deferred to M17.

## Reasons for selection
It follows the Owner's instruction and the safeguards of the proposal (§6), keeps every existing criterion
untouched, and orders the work so that no product is built before the controls it needs.

## Trade-offs
M18 is large: it carries two experiences and seven foundation work packages. It is staged internally.

## Dependencies
ADR-0015 (Commerce workstream M7 – M13), ADR-0017 (two data pathways), 07 §1 – §2, 24 §12.

## Risks
The extension read as approved scope before the Owner approves it (mitigated: every M18 – M23 criterion is labelled
proposed; OD-46). Dilution of M12 – M17 work (mitigated: M18 – M23 are defined, not started).

## Evidence
The Owner's documents in [`docs/product/source/`](../../product/source/); the repository inspection recorded in each
milestone's "existing foundations" paragraph and in the
[Product Capability Register](../../product/capability-register.md).
