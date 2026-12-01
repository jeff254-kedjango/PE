# PE / Weespas — Pre-Selection Evidence Handover

**Date:** 1 December 2026  
**Purpose:** Preserve useful findings from both OnFrontier trajectories before winner selection.  
**Recommended winner:** Trajectory B  
**Status:** Prepared from the trajectory outputs pasted into the working conversation and the local evidence availability check. Original evidence transfer is partial.

## 1. Selection decision

Select Trajectory B as the sole continuing implementation trajectory.

B identified a material integration issue: M5.1c Stage I verification was performed on an earlier implementation tree, while the current integrated main branch is at `b5f6e46`. B reported 13 changed files under `twin/identity/`, including `importer.py` and `datasets.py`, and migration `0012` in the current candidate.

This means earlier Stage I evidence cannot automatically certify the current integrated implementation. B identified the necessary revalidation sequence.

A nevertheless produced valuable measured rainfall results and a more populated engineering acceptance register. Those contributions must be retained where their evidence supports them.

This selection is based on B's stronger integration analysis, not a claim that B completed all outstanding work.

## 2. Trajectory A contributions to preserve

A reported the following TAMSAT 3.1 results:

| Item | Reported result | Status |
|---|---|---|
| TAMSAT 2020 acquisition | 12/12 files; 58,206,538 bytes; zero failures; 1,324 seconds | PASS |
| Real-file reader test | One test passed against `rfe2020_01.v3.1.nc` | PASS |
| Real crop validation | 7/7 checks; 12/12 months; source/crop integrity had zero mismatches | PASS |
| Crop values and NoData | Finite values in 0–3,000 mm; worst NoData 0.0652% (December 2020) | PASS, subject to stated thresholds |
| Reproducibility | 12/12 crops byte-identical across independent data roots | PASS |
| Processing resources | Process 3.2 seconds / 102 MB peak RSS; validation 1.7 seconds; bundling 1.2 seconds | Measured |
| Real TAMSAT Twin ingestion | Not executed against the real bundle | NOT RUN |
| NASA GPM IMERG V07B | Real acquisition/read not performed because credentials were unavailable | NOT RUN |
| Rainfall unit tests | 33 passed, 1 skipped; real-file test run separately | PASS |

The proposed crop thresholds and performance targets were not owner-approved merely because measurements passed.

A also reported privacy findings concerning migration `0012` and the dwelling credential boundary. The migration performance result was not conclusively resolved: an earlier benchmark was invalidated by excessive variability and host activity. Do not record this as a clean performance pass.

A's populated engineering acceptance register is a valuable source, but its original file was not recovered in the current checkout. The figures above are preserved as reported findings, not as a substitute for the original register or its raw evidence.

## 3. Trajectory B contributions to preserve

### Integration and M5.1c

B reported that the earlier Stage I implementation and the current integrated tree differ in 13 identity files, including `importer.py` and `datasets.py`, with migration `0012` added to the current candidate.

Required order:

1. Verify the current integrated tree and the exact source diff.
2. Rerun Stage I acceptance checks A1–C4 against that tree.
3. Confirm those checks pass.
4. Rebuild the Stage II benchmark candidate and verify workload provenance.
5. Run Stage II serially, without competing heavy host workloads.
6. Evaluate D1–D8, E1–E4 and F1–F2 against the original acceptance contract.

### Workload provenance

B reported PASS on 1 December 2026, with 10/10 acquisition files accounted for. This establishes workload provenance only; it does not establish that the Stage II performance benchmarks passed.

### Cross-service and browser evidence

B located cross-service JWT logs, rerun-after-fix logs, browser E2E logs and backend test summaries. Their actual contents and outcomes were not available in the current checkout inspection. Do not report them as passed until their logs are examined.

## 4. Consolidated status of outstanding work

| Workstream | Established status |
|---|---|
| M5.1 full-scale three-county import | NOT COMPLETE / NOT VERIFIED |
| M5.1c Stage I | Completed on earlier tree; revalidation against integrated tree required |
| M5.1c Stage II D1–D8, E1–E4, F1–F2 | NOT VERIFIED |
| Cross-service JWT tests | Logs reported by B; actual outcomes require inspection |
| Browser E2E tests | Logs reported by B; actual outcomes require inspection |
| TAMSAT acquisition and processing | Several real-data checks reported PASS by A |
| Real TAMSAT Twin ingestion | NOT RUN |
| NASA GPM IMERG V07B real acquisition/read | NOT RUN |
| Platform-wide privacy | Progressive implementation and verification remain required |
| OD-12 dwelling privacy | No real dwelling data until the required database-enforced controls are approved and independently tested |
| M3 | Accepted with limitations; external distribution remains subject to legal licence review |
| M4 | Implemented; independent real-world matching accuracy evaluation remains deferred |

M5.1 full-scale acceptance concerns 32,048,704 expected rows across 27 datasets. The historical approximately 19 GB database was reported incomplete and must remain untouched unless the owner explicitly decides otherwise under D-10. The fresh dedicated cluster remains the recommended route, subject to the documented resource and operational prerequisites.

## 5. Engineering decisions to preserve

- Privacy is cross-cutting; do not create a standalone privacy milestone.
- Preserve the existing project roadmap, architecture and accepted milestone decisions.
- Do not undo or repeat completed M5.2 Workstream 1 implementation merely to revisit M5.1 evidence.
- Do not start M5.2 Workstream 2 prematurely.
- Preserve JWT trust, session revocation and service-specific database privilege boundaries.
- Do not expose production secrets or use production credentials for local testing.
- Keep historical databases and evidence intact.
- Distinguish synthetic, representative and real-data verification.
- Do not invent test results, approvals, benchmark measurements or acceptance targets.
- Only one trajectory may run resource-intensive imports or benchmarks after selection.
- Keep all unresolved owner decisions unresolved until explicitly approved.

## 6. Local evidence availability at handover preparation

The following were found in the current checkout:

- `docs/insar-city-digital-twin/engineering-acceptance-register.md` — present, 1,392 bytes. This is not A's populated register.
- `docs/insar-city-digital-twin/m5-1/full-scale-runbook.md` — present, 15,657 bytes.
- `docs/insar-city-digital-twin/m5-1/m5-1c-verification.md` — present, 9,437 bytes.
- `.ci-work/engineering-phase/evidence/rainfall/01-archive-sizes.json` — present.
- `.ci-work/engineering-phase/evidence/rainfall/02a-FAILED-RUN-tamsat-acquire-2020-provider-tls-outage.txt` — present.
- `.ci-work/engineering-phase/evidence/rainfall/02b-tamsat-acquire-2020.txt` — present.

The checked `.ci-work/engineering-phase/evidence/suites` directory was not found. The checked `.ci-work/m5-1c/benchmark/stage2-provenance.json` file was not found.

The original trajectory worktree directories under `.cache/claude-hfi` are absent. The remaining Git HFI refs inspected do not establish which refs correspond to the December 1 A/B comparison. Do not infer an A/B-to-elm/oak mapping from those old refs.

Consequently, the original A register, full A rainfall evidence set, B cross-service/E2E logs and B Stage II provenance file have not been transferred or independently checksummed. The reported findings above are preserved as conversation-derived handover information only.

## 7. Instructions for promoted B

After winner selection and promotion:

1. Establish the exact current repository state and working tree.
2. Reconcile this handover against the actual implementation and available evidence. Do not treat this document as raw test evidence.
3. Reconstruct and update the canonical engineering acceptance register using accessible original evidence.
4. Revalidate M5.1c Stage I A1–C4 against the integrated tree.
5. Complete Stage II in accordance with the original acceptance contract and controlled-run requirements.
6. Inspect or rerun the cross-service JWT and browser suites as needed, recording exact outcomes.
7. Continue outstanding TAMSAT, IMERG, privacy and OD-12 work.
8. Keep the M5.1 full-scale import gated by its prerequisites and owner decisions.
9. Preserve all evidence and report completed, historical, blocked and outstanding work accurately.

**Handover principle:** Preserve valid work from both trajectories, but never promote a reported result to verified acceptance without the underlying evidence.

**Winner selection remains pending until this handover is secured.**

---

## Addendum — reconciliation after selection (2026-12-01)

The text above is kept as written. It was reconciled against the machine after selection; the result, claim by claim,
is in the [engineering acceptance register §1](engineering-acceptance-register.md#1-reconciliation-of-the-pre-selection-hand-over).
What changed against the statements above:

- **Trajectory A's TAMSAT data root was found intact** (`~/.local/share/pe-rainfall-traj-a41c504f/` and its `-repro`
  root): 12 provider files, crops, manifest, validation report and bundle. A's acquisition, validation, value-range,
  NoData and reproducibility results are therefore verified from original evidence, not only preserved as reported.
  One figure is corrected: the 12 files total **58,198,346** bytes on disk, not 58,206,538. A's logs (durations,
  peak memory) and A's populated register were not found; those figures stay as historically reported.
- **The surviving cross-service and browser logs were failures, not passes**: the cross-service revocation check
  failed in every earlier run, and the browser suite never executed a test. The cause of the first was a defect in
  the Weespas session-authority process, fixed after selection.
- **The M5.1c acceptance contract, its acceptance builder and the Stage I evidence are not on the machine.** Stage I
  checks were run again on the integrated tree; individual lettered gates and F1 / F2 cannot be evaluated until the
  contract is restored.
