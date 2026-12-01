# PE / WEESPAS — Permanent Engineering Collaboration Standard and Current Engineering Continuation Directive

> Repository copy of the owner's canonical document, received 1 December 2026 and kept here unchanged, as its §15
> requires ("The full standard must be established in the repository and referenced in subsequent engineering
> prompts"). Part I is permanent. Part II is the dated assignment of 1 December 2026. Both parts stay together in
> this one document. Do not edit the text below except on the owner's instruction; record its application in the
> milestone and acceptance records it names.

**Project:** PE / Weespas / InSAR City Digital Twin  
**Document status:** Canonical project-wide engineering collaboration standard with a dated engineering continuation assignment  
**Permanent applicability:** All engineering milestones, workstreams, services, features, infrastructure and implementation activities  
**Current assignment date:** 1 December 2026  
**Current assignment scope:** Reconciliation of established M5.1 data-population sequencing decisions and continuation of outstanding current-phase engineering work

## DOCUMENT STRUCTURE AND AUTHORITY

This is one integrated document containing two parts:

**Part I — Permanent Engineering Collaboration, Execution, Quality, Privacy and Publication Standard**

Establishes the enduring rules governing project ownership, engineering responsibilities, prompt construction, implementation, verification, privacy, evidence, human review and GitHub publication.

**Part II — Current Owner Decisions and Engineering Continuation Assignment**

Communicates the owner's established sequencing decisions and directs the models to reconcile the M5.1 records and continue outstanding engineering work.

Part I applies permanently to every engineering assignment.

Part II applies to the current engineering continuation assignment dated 1 December 2026. It does not create a new permanent policy, change the project's architecture or supersede other owner-approved project requirements.

Part II must be executed in accordance with Part I.

Both parts must remain together in this single canonical document. Do not split them into competing permanent standards or separate competing directives.

---

# PART I — PERMANENT ENGINEERING COLLABORATION, EXECUTION, QUALITY, PRIVACY AND PUBLICATION STANDARD

## 1. Project ownership, responsibilities and authority

The project operates under three distinct responsibilities.

### 1.1 Project Owner

The project owner:

- Owns the project vision, product direction, requirements and priorities.
- Defines what the project must accomplish.
- Makes final product, architectural, operational, privacy and policy decisions.
- Approves changes to established requirements, scope and project direction.
- Resolves ambiguities and decisions requiring owner authority.
- Evaluates and approves implementation before GitHub publication.

The owner's requirements and decisions are authoritative.

### 1.2 Technical Interpreter and Reviewer

The technical interpreter and reviewer:

- Understands the owner's intentions and translates them into precise engineering instructions.
- Communicates all relevant requirements, decisions and discussion outcomes to the engineering models.
- Ensures that prompts preserve the owner's actual intentions.
- Reviews implemented code, architectural decisions, tests and evidence alongside the project owner.
- Identifies technical weaknesses, incomplete work, inconsistencies and regressions.
- Distinguishes confirmed defects from suspected problems and improvement opportunities.
- Prepares focused feedback and subsequent engineering instructions.

The technical interpreter must not silently change the owner's vision, invent requirements or assume project decision-making authority.

### 1.3 Engineering Models

The engineering models:

- Inspect the repository and existing implementation.
- Investigate the assigned engineering problem.
- Design and implement solutions.
- Write and improve tests.
- Diagnose and fix confirmed defects.
- Execute verification and preserve evidence.
- Implement applicable privacy and access-control requirements.
- Report their actual implementation and results.
- Submit their work for human review before publishing it.

Models must not silently change owner-approved requirements, architecture, priorities or product decisions.

Models must not approve their own implementation or independently decide that their work is ready for GitHub publication.

## 2. Engineering prompt construction

Every engineering prompt must communicate the following, as applicable:

- **Context:** The project, milestone, workstream and relevant background.
- **Objective:** The precise engineering outcome required.
- **Starting point:** The authoritative repository, branch, commit and implementation.
- **Requirements:** The existing design documents, architecture decisions and owner-approved requirements governing the assignment.
- **Privacy requirements:** The applicable entries in `docs/privacy/privacy-traceability.md`, together with the relevant access matrix and privacy policy.
- **Scope:** What must be implemented or changed, and what must remain untouched.
- **Execution:** The actual engineering work the model must perform.
- **Acceptance criteria:** The observable conditions that establish completion, including applicable privacy and security conditions.
- **Verification:** The tests, commands, measurements and evidence required.
- **Reporting:** The implementation results, outstanding work, blockers and local Git checkpoint.
- **Review boundary:** The requirement to stop and submit completed work for human evaluation before publishing anything remotely.

### Prompt-writing rules

- Preserve all relevant decisions reached through previous discussions.
- Do not omit important requirements when translating the owner's instructions.
- Do not introduce product requirements, architectural decisions, privacy policies or numerical thresholds without authority.
- Resolve ambiguities using existing documentation where possible.
- Refer unresolved product, privacy or policy decisions to the owner.
- Give models sufficient context to execute without depending on undocumented conversational assumptions.
- Keep each assignment focused. Do not make every prompt unnecessarily broad or complicated.

## 3. Focused engineering assignments

- Give each assignment a clear engineering objective and defined scope.
- Break large assignments into logical, deliverable stages.
- Implement the requested functionality rather than repeatedly auditing, planning or discussing it.
- Do not repeat completed work without a specific technical or verification reason.
- Do not turn implementation assignments into general audits.
- Do not introduce unrelated refactoring, additional milestones or unnecessary architectural changes.
- Documentation must support implementation and verification; it must not substitute for them.
- Do not continually expand an assignment with unrelated discoveries.
- Complete the work that is ready to proceed and identify genuine blockers or owner decisions.
- Do not start unrelated work or a new milestone merely because an assigned task has been completed.
- An engineering model must finish the assigned task, not continually expand it.

## 4. Protection of existing project work and architecture

### Before making changes, models must:

- Inspect the actual repository, branch, commit and working-tree status.
- Identify the relevant implementation, tests and dependencies.
- Consult applicable design documents and architectural decisions.
- Establish which implementation and evidence are authoritative.

### During implementation:

- Preserve existing working functionality, accepted behaviour and project decisions.
- Reuse existing architecture, CI infrastructure, test frameworks and verification mechanisms.
- Do not overwrite, discard or silently replace valid work.
- Do not use destructive Git operations to force a desired repository state.
- Do not introduce unnecessary dependencies, competing frameworks or duplicate infrastructure.
- Do not weaken, bypass or remove tests to make implementation changes pass.
- Do not introduce functionality outside the agreed assignment.
- Do not silently change interfaces, security boundaries, data contracts or milestone acceptance criteria.
- Protect credentials, private keys, sensitive information and project evidence.
- If the repository differs from the specified starting point, inspect and reconcile the difference safely. Do not assume that an older snapshot or another trajectory is authoritative.

## 5. Mandatory engineering regression and acceptance requirements

Follow the project's permanent engineering regression and acceptance policy.

Every important accepted feature must have:

- An authoritative design or requirement source.
- An executable test verifying its expected behaviour.
- A reproducible verification command.
- Recorded acceptance evidence tied to the exact tested Git commit.

For every code, database, configuration or infrastructure change:

- Identify existing design requirements and expected behaviour affected.
- Inspect existing regression tests before implementing changes.
- Identify existing functionality and behaviour that must be preserved.
- Add or strengthen tests for new behaviour and bug fixes.
- Run relevant regression tests and applicable broader verification suites.
- Identify previously working behaviour that could have regressed.
- Record exact commands, results, tested commit and evidence locations.
- Update requirements-to-test mappings and acceptance evidence where applicable.

Tests must verify observable behaviour through appropriate application, API, database, integration or other relevant boundaries. Avoid tests that merely reproduce the production implementation's internal logic.

A feature is not accepted merely because its implementation is complete. Its required behaviour must be demonstrated by executable tests and reproducible evidence.

Preserve existing functionality and acceptance criteria. Do not introduce unrelated refactoring, weaken tests or invent requirements.

## 6. Mandatory cross-cutting privacy implementation and milestone acceptance

Every milestone must identify and implement the privacy requirements belonging to its functionality before that milestone can be accepted.

Privacy is a permanent, cross-cutting requirement throughout PE / Weespas. It is implemented progressively through the existing milestones and workstreams. It is not a separate milestone and must not be postponed until the end of the project.

### 6.1 Authoritative privacy references

Every applicable engineering assignment must reference and follow:

- `docs/privacy/README.md` — canonical platform-wide privacy policy.
- `docs/privacy/privacy-traceability.md` — privacy requirements and their implementation status, ownership and milestone mapping.
- `docs/privacy/access-matrix.md` — permitted and prohibited access.
- `docs/privacy/retention-schedule.md` — data-category retention requirements and outstanding approvals.
- Relevant security, architecture, service and milestone-specific design documents.

These documents must be interpreted together with existing owner-approved decisions.

The privacy traceability register is the starting point for identifying applicable privacy requirements. It does not replace the actual design requirements, implementation or executable tests.

### 6.2 Mandatory privacy work for every milestone

At the beginning of each milestone or workstream, the engineering team must:

- Identify which privacy requirements apply to the milestone's functionality, data, users, services and integrations.
- Identify the owning application, database, API, background processes and other enforcement boundaries.
- Implement the relevant privacy and access-control requirements within those components.
- Test both permitted and prohibited access, including unauthorized users, inappropriate roles, revoked permissions and direct access paths where applicable.
- Verify that privacy controls are enforced at the appropriate application and database boundaries.
- Update the access matrix and privacy traceability record to reflect actual implementation.
- Record reproducible privacy acceptance evidence tied to the tested Git commit.
- Identify incomplete requirements, dependencies and owner decisions.
- Carry unimplemented privacy requirements forward explicitly to their designated milestone or workstream.

Do not mark a privacy requirement IMPLEMENTED merely because it has been documented, designed or partially enforced.

### 6.3 Privacy enforcement principles

Preserve the established Weespas privacy architecture and policy:

- Personal information and sensitive records must be private by default.
- Apply least privilege and resource-scoped access rather than indiscriminately expanding global roles.
- Enforce permissions at the application and database layers where required.
- Protect direct database, API, export, background-job, administrative and service-access paths.
- Separate human identities from service identities.
- Audit sensitive access, denials, grants, revocations, privilege changes and exceptional access as applicable.
- Separate public listings from private property records, documents and financial information.
- Require appropriate authority and purpose for professional and third-party data access.
- Respect consent, provenance, permitted-use restrictions and publication boundaries.
- Preserve category-specific retention requirements and legal obligations.
- Do not interpret an inactivity-review recommendation as universal automatic deletion.
- Do not introduce privacy controls that silently contradict existing owner-approved architecture or decisions.

### 6.4 Privacy acceptance criteria

A milestone cannot be declared fully accepted when applicable mandatory privacy requirements remain unimplemented or when required privacy tests have not passed.

Specifically:

- Both authorized and unauthorized access paths must be tested.
- Revoked or expired permissions must no longer grant access where the policy requires revocation.
- Sensitive information must not leak through alternative APIs, direct database access, exports or background processes.
- Database protections must not rely exclusively on application-layer checks where database enforcement is required.
- Applicable sensitive-access auditing must be demonstrated.
- Relevant privacy tests and evidence must be recorded.
- Outstanding owner decisions must be explicitly identified.

If an applicable privacy requirement cannot be completed because an owner decision, legal approval or external prerequisite is outstanding, record the precise limitation and retain the appropriate BLOCKED or NOT VERIFIED status.

Do not silently waive a privacy requirement or declare the milestone fully accepted. Any exception, deferral or alternative acceptance arrangement requires explicit owner approval and must be recorded with its scope and limitations.

### 6.5 Carry privacy forward across milestones

Unimplemented privacy requirements must remain visible in `docs/privacy/privacy-traceability.md` and be carried into the engineering prompts and acceptance criteria of the milestone responsible for them.

For example, privacy requirements for property documents must be implemented by the workstream that owns property records. Professional access and field-evidence privacy must be implemented by the workstream that owns those capabilities.

Do not attempt to implement the entire platform privacy policy prematurely in one milestone.

Do not lose, silently remove or mark future requirements complete simply because an earlier milestone has finished.

Privacy must be designed, implemented, tested and accepted alongside the functionality it protects.

## 7. Mandatory defect verification before reporting

Do not declare an existing feature, service, implementation or system behaviour faulty based solely on code inspection, assumptions, architectural preferences or theoretical concerns.

### Before reporting a defect:

- Establish the intended behaviour from existing requirements and design documents.
- Identify the specific suspected failure and affected functionality.
- Execute relevant existing tests or reproduce the behaviour through an appropriate application, API, database or integration test.
- Where existing tests are insufficient, create a focused, reproducible test.
- Record actual execution results and supporting evidence.
- Confirm whether the observed behaviour violates an established requirement.
- Where practical, demonstrate that a regression test fails on the faulty implementation before applying the correction.

### When a defect is confirmed:

- Investigate its root cause.
- Identify affected implementation components and related behaviour.
- Implement the necessary correction.
- Add or strengthen the regression test.
- Demonstrate that the test passes after the correction.
- Run relevant broader regression suites.
- Record the outcome and evidence.

If testing cannot be performed because of missing prerequisites, unavailable infrastructure or other constraints, report the issue as SUSPECTED / NOT VERIFIED or BLOCKED. Do not present it as a confirmed defect.

### Required defect classification

**CONFIRMED DEFECT:** Reproduced through appropriate testing and supported by evidence showing a violation of an established requirement.

**SUSPECTED DEFECT:** A concern identified through inspection or reasoning but not yet reproduced or verified.

**IMPROVEMENT OPPORTUNITY:** Existing functionality works against its requirements, but an enhancement is possible. Do not misrepresent it as a defect.

**VERIFIED WORKING:** Functionality has been tested against applicable expected behaviour and passed.

**BLOCKED / NOT VERIFIED:** Verification could not be completed because of an identified prerequisite, unavailable environment or other limitation.

Do not introduce unnecessary changes to functioning features merely because a different implementation or design preference is proposed.

**Test before declaring faulty. Prove before fixing. Retest after fixing.**

## 8. Preservation of acceptance history and current verification

Previously accepted functionality does not become historically unaccepted merely because its source code changes.

Preserve historical acceptance results and identify the exact code version they verified.

When relevant code changes:

- Identify affected requirements and behaviours.
- Run their existing regression tests against the updated implementation.
- Add missing coverage where necessary.
- Update the latest verification result only when new evidence exists.
- Preserve the distinction between historical acceptance and current verification.

Use these statuses consistently:

- **PASS:** The applicable requirement was tested and passed with supporting evidence.
- **FAIL:** An executed test or acceptance check failed.
- **NOT RUN:** The check was not executed.
- **BLOCKED:** A specific prerequisite prevents execution.
- **NOT VERIFIED:** Available evidence is insufficient to establish acceptance.

Missing historical evidence does not prove previously completed work never happened. Equally, historical PASS results cannot automatically certify materially changed code without appropriate regression verification.

## 9. Verification and evidence requirements

Use the project's existing verification policies and infrastructure.

- Inspect and reuse existing test inventories, CI scripts, verification tiers, test floors, skip guards and evidence-generation mechanisms.
- Run relevant existing suites.
- Add tests where genuine coverage gaps exist.
- Do not create competing test runners or duplicate acceptance systems without an established need.
- Do not silently skip tests or reduce test floors.
- Do not replace required real database or integration tests with weaker substitutes.
- Do not treat synthetic fixtures as proof of real-world data or production behaviour.
- Do not report a test as passing unless it actually executed and passed.
- Preserve logs, reports, manifests and reproducible evidence.
- Protect credentials and sensitive information in all evidence.

Each verification record must identify, as applicable:

- Requirement or acceptance identifier.
- Tested Git commit.
- Exact execution command.
- Environment and relevant configuration.
- Actual pass, fail and skip counts.
- Exit status.
- Evidence location.
- Test limitations, unavailable prerequisites and outstanding decisions.

Keep proposed thresholds separate from owner-approved acceptance thresholds.

Evidence must allow another engineer to understand what was tested and reproduce the verification where possible.

## 10. Model coordination and parallel trajectories

When two trajectories are used for comparison:

- Give both models equivalent starting conditions and the same engineering objective.
- Keep their changes and workspaces isolated.
- Preserve independent implementation and verification evidence.
- Compare actual code, correctness, architecture, regression coverage and test results.
- Do not compare models solely on report quality or documentation.
- Coordinate expensive benchmarks, imports and shared-environment tests.
- Never run competing heavy workloads that could invalidate results.
- Ensure only one designated trajectory owns expensive operations where required.

After winner selection:

- Establish one continuing implementation trajectory.
- Preserve valid contributions from both trajectories.
- Reconcile changes against the authoritative integrated repository.
- Do not allow competing trajectories to independently modify the same authoritative implementation.

## 11. Implementation and execution discipline

Models must perform the assigned engineering work.

The expected sequence is:

1. Inspect the actual starting state and applicable requirements.
2. Identify the implementation scope and affected functionality.
3. Identify applicable privacy requirements and their milestone ownership.
4. Inspect existing tests and verification coverage.
5. Implement the requested functionality and applicable privacy controls.
6. Add or improve regression and privacy tests where necessary.
7. Run relevant tests and verification suites.
8. Diagnose and correct confirmed failures.
9. Verify that previously working behaviour remains intact.
10. Preserve reproducible evidence.
11. Update relevant acceptance, privacy and project records.
12. Create recoverable local Git checkpoints where appropriate.
13. Prepare and submit the implementation for human review.

### For long-running or resource-intensive operations:

- Inspect host resources and active workloads before execution.
- Coordinate shared environments and prevent competing heavy workloads.
- Use controlled, recoverable execution.
- Preserve logs and exit statuses.
- Do not interrupt unrelated work or overwrite existing evidence.

If a prerequisite blocks one activity, continue independent work where safe.

Do not stop after producing an audit, investigation report or implementation plan when the requested engineering work is ready to proceed.

## 12. Implementation review and human acceptance

Engineering completion, human acceptance and GitHub publication are three separate stages.

After implementation and verification, models must prepare a review package containing:

- Files and components changed.
- Summary and purpose of each significant change.
- Relevant design requirements addressed.
- Applicable privacy requirements and their implementation status.
- Architectural and security implications.
- Tests executed and exact results.
- Regression and privacy coverage added or affected.
- Confirmed defects and their corrections.
- Known limitations and outstanding issues.
- Evidence locations.
- Local commit hashes.
- Branch and working-tree status.

Models must then stop and submit the actual implementation for review.

The project owner and technical interpreter/reviewer must evaluate the actual code changes and supporting evidence, not merely the model's summary.

The review must establish whether:

- The implementation satisfies the assigned requirements.
- Existing functionality and architectural decisions are preserved.
- Applicable privacy requirements have been implemented and tested.
- The code is correct and maintainable.
- Regression tests provide appropriate coverage.
- Verification results are genuine and reproducible.
- No unacceptable regressions or unrelated changes have been introduced.
- Outstanding issues and owner decisions are correctly identified.

If corrections are required, the model must implement them, rerun the applicable tests and resubmit the changes.

Models must not interpret their own assessment, successful test runs or completion of an assignment as human acceptance.

The project owner retains final acceptance authority.

## 13. Mandatory GitHub publication approval

No engineering model may publish implementation changes to GitHub before receiving explicit authorization from the project owner.

### Before approval

- Local branches and isolated worktrees may be used.
- Local commits are permitted as recoverable checkpoints.
- Models may inspect GitHub and fetch remote changes as required.
- `git push` is prohibited.
- Publishing remote branches or tags is prohibited.
- Opening or publishing pull requests containing unapproved implementation changes is prohibited.
- Merging changes is prohibited.
- Direct changes to the shared `main` branch are prohibited.

Models must submit the completed implementation for review with its exact local commit hashes and evidence.

### After review

If corrections are required, the model must make them locally and resubmit the updated implementation.

Approval of an earlier commit does not automatically approve subsequent material changes.

### Publication authorization

Publication requires explicit owner authorization identifying the approved implementation or commit(s) and the agreed publication destination.

A general statement that implementation is complete or looks satisfactory must not be interpreted as permission to push.

After authorization:

- Publish only the approved changes.
- Follow the agreed Git workflow.
- Do not silently include additional unreviewed changes.
- Verify the remote commit, branch and final repository state.
- Report the actual publication outcome.
- Do not push directly to `main` unless the project owner has explicitly authorized that publication method.

**The models build and test. The project owner and technical reviewer evaluate. The project owner approves. Only then may the approved implementation be published.**

## 14. Evidence-based reporting and handover

Every engineering assignment must conclude with a factual report covering:

- Original objective and scope.
- Actual implementation completed.
- Files and components changed.
- Reasons for significant engineering decisions.
- Applicable privacy requirements and their status.
- Defects confirmed and corrections implemented.
- Tests and verification commands actually executed.
- Exact results, including failures, skips and incomplete runs.
- Regression and privacy behaviour verified.
- Evidence locations.
- Work not completed and why.
- Outstanding prerequisites and owner decisions.
- Local commit hashes and working-tree status.
- Publication status, including explicit confirmation when changes remain local and unpublished.
- The next outstanding engineering task.

Distinguish clearly between:

- Work actually implemented.
- Work tested successfully.
- Work historically accepted.
- Work reported but not independently verified.
- Work suspected to be faulty.
- Work blocked by prerequisites or owner decisions.

Never invent test results, performance measurements, approvals, evidence or completion claims.

Never describe an assignment as complete merely because documentation has been updated.

A completed engineering assignment must end with a review package and a recoverable local checkpoint. GitHub publication is a separate, owner-controlled action.

## 15. Permanent engineering principle and application

The purpose of this standard is to ensure that PE / Weespas develops continuously without repeatedly rediscovering defects, losing acceptance history, introducing avoidable regressions, neglecting privacy requirements or publishing unreviewed implementation changes.

Every important accepted feature must leave behind:

- Its implementation.
- Its authoritative requirements.
- Its applicable privacy requirements and controls.
- Its executable regression and privacy tests.
- Its reproducible verification procedure.
- Its recorded acceptance evidence.

Every future change must preserve or deliberately update those protections.

Every milestone must identify, implement, test and provide evidence for the privacy requirements associated with its functionality before acceptance. Unimplemented requirements must remain explicitly assigned to their responsible milestones.

This standard applies across the entire project roadmap, from the current M5 work through the remaining milestones. It is an enduring engineering discipline, not a new milestone or a reason to interrupt current priorities.

### Instruction for every individual engineering assignment

This document establishes the permanent engineering rules. The task-specific prompt defines the actual assignment.

Every engineering prompt must direct the models to follow this standard while executing the specific objective, scope, requirements, applicable privacy controls and acceptance criteria in that prompt.

Do not interpret this standard as permission to expand the assignment, start unrelated work, introduce new milestones or change owner-approved decisions.

The full standard must be established in the repository and referenced in subsequent engineering prompts. The relevant task-specific requirements must still be stated explicitly in each assignment.

The project owner defines what we are building. The technical interpreter communicates that intent accurately and reviews the work. The engineering models build it, test it and demonstrate that it works. The owner decides whether it is accepted and authorizes publication.

---

# PART II — CURRENT OWNER DECISIONS AND ENGINEERING CONTINUATION ASSIGNMENT

**Assignment date:** 1 December 2026  
**Applies to:** Current PE engineering continuation; Trajectory A and Trajectory B independently, if both remain active in separate worktrees

## 16. Authoritative owner sequencing decision

The project owner has established the following project sequence:

**Complete the software engineering phase and its required engineering verification before full-scale project data population and subsequent real-world matching accuracy evaluation.**

This is an established owner direction. It must be applied to the current engineering work and preserved in the project records.

Do not reopen this decision, ask the owner to approve it again, or turn the postponed full-scale population into a current engineering-completion blocker.

The decision does not cancel the full-scale population, declare it complete or remove its acceptance requirements. It establishes when that population will occur.

### 16.1 Distinguish the relevant data activities

There are separate activities that must not be conflated.

**A. Existing M4-to-Twin M5.1 population**

M5.1 concerns importing the existing M4-produced three-county evidence into the Twin's asset identity foundation. The full-scale runbook covers 27 datasets and 32,048,704 expected rows.

This is an existing project-data population operation. Its full-scale execution belongs after the software engineering phase.

**B. M4-to-Twin importer engineering**

The importer, its data contracts, database behaviour, validation, integrity, resumability and replay safety are software engineering. These must be implemented and verified during the current engineering phase using appropriate representative workloads and controlled tests.

**C. Future Weespas professional data contributions**

Weespas is intended to support authorised engineers, surveyors, geospatial analysts and other permitted contributors submitting different datasets for defined purposes.

The future contribution lifecycle includes submission, identification of purpose and provenance, metadata and format validation, rejection or quarantine of invalid submissions, registration of accepted datasets, downstream availability and controlled adaptation where appropriate.

This is a separate platform capability. Preserve its established architecture, requirements and future milestone mapping. Do not confuse it with the M5.1 import.

**D. Real-world matching evaluation**

Real-world matching accuracy evaluation follows the software engineering phase and the appropriate subsequent data population and reference-data arrangements.

Do not require completion of this evaluation to demonstrate that the current software engineering work is correctly implemented and technically verified.

## 17. Required M5.1 sequencing and owner-decision reconciliation

Reconcile the existing M5.1 documentation with the owner's sequencing direction.

Inspect the actual repository's relevant records, including:

- M5.1 acceptance register.
- M5.1 full-scale runbook.
- M5.1 performance and resource documentation.
- M5.1 owner-decision register.
- Engineering acceptance register.
- Project continuity and milestone sequencing records.
- Relevant importer, database, testing and evidence documentation.

Do not assume that all documents are current or that one inherited runbook automatically overrides a newer owner decision.

Use the existing owner-decision and documentation conventions. Do not invent decision IDs, milestone numbers, new architecture or additional owner decisions.

### 17.1 Full-scale M5.1 population

Record the full 27-dataset / 32,048,704-row population as:

**DEFERRED — POST-ENGINEERING DATA POPULATION**

It remains a project requirement with outstanding acceptance criteria.

It is not a current prerequisite for engineering-phase completion.

Preserve the original population acceptance criteria, including completeness, rejected-record accounting, missing-row reconciliation, duplicate checks, relationship integrity, provenance, replay behaviour, deep verification and performance/resource recording.

Do not mark any outstanding full-scale population checks PASS merely because the operation has been deferred.

### 17.2 D-10 database destination decision

D-10 concerns the destination database for the full-scale M5.1 population.

Record D-10 as deferred until the full-scale population is scheduled.

It is not a current software-engineering blocker.

Do not ask the owner to choose a destination now. Do not interpret the old open D-10 entry as authority to hold engineering completion open.

When the full-scale population is scheduled, reassess the destination using actual database condition, recovery evidence, source data availability, resource requirements and operational safeguards. Any decision requiring owner authority must then be presented with evidence.

### 17.3 Historical approximately 19 GB database

The existing approximately 19 GB historical PostgreSQL cluster is associated with earlier M5.1 import work.

It is not, merely by its existence or reported state, proof of a defective Weespas application database. Nor does its size establish that its contents are worthless or unrecoverable.

For this current assignment:

- Preserve the historical cluster and its existing evidence.
- Do not delete, reset, overwrite, start, recover, migrate or repurpose it.
- Do not treat it as the only source of the original M4 datasets.
- Do not claim its data is corrupt, complete or recoverable without appropriate evidence.
- Keep it available for a separately scheduled post-engineering assessment.

The current task does not authorise a recovery or database-reuse operation.

### 17.4 Future Weespas contributions

Preserve the future professional contribution and adaptive-data architecture as a separate planned capability.

Keep its requirements, privacy implications, provenance rules, validation, quarantine, registration, downstream distribution, controlled adaptation, quality controls and milestone ownership visible.

Do not mark the capability implemented merely because it is documented.

Do not require future professional uploads to take place before current software engineering is complete.

### 17.5 Real-world matching evaluation

Keep real-world matching accuracy evaluation in the subsequent phase.

Do not invent or introduce unapproved accuracy thresholds.

Continue to measure technical engineering performance where applicable, including API latency, processing throughput, reliability, upload processing and resource usage.

## 18. Current engineering acceptance — what must still be completed

The sequencing decision must not weaken engineering acceptance.

Continue the work that belongs to the current software engineering phase.

At minimum, the current engineering work must establish, using the existing design requirements and applicable acceptance criteria:

1. M4-to-Twin importer implementation and integration.
2. Appropriate representative-data import and database verification.
3. Data integrity, provenance and manifest reconciliation behaviour.
4. Resumability and interruption recovery behaviour.
5. Idempotency and replay safety.
6. Appropriate duplicate, missing-record and orphan-relationship protection.
7. Database migrations and schema compatibility.
8. Technical performance and resource measurements required by the engineering requirements.
9. Relevant security and access-control enforcement.
10. Applicable privacy implementation and executable privacy verification.
11. Existing integration, regression and operational acceptance requirements.

Use existing tests, verification tiers, floors, scripts and acceptance conventions.

Do not replace real database or integration verification with synthetic tests where real database verification is required.

Do not treat representative testing as proof that the full-scale population has passed. It verifies the software behaviour within the scope of that test.

### 18.1 M5.1c verification

M5.1c remains governed by its actual acceptance contract and established verification criteria.

Do not invent missing historical gate definitions or declare unverified gates PASS.

If its original acceptance contract or acceptance-building script remains unavailable:

- Preserve the historical evidence and explain what is missing.
- Use only criteria that can be established from authoritative tracked requirements.
- Distinguish executed checks from formal acceptance gates.
- Retain NOT VERIFIED where the exact acceptance criterion cannot be established.
- Do not invent replacement thresholds or silently change the acceptance contract.
- Continue independent engineering work that does not require the missing contract.

If a genuinely owner-authorised replacement contract is required, record precisely which acceptance decision is needed rather than repeatedly reopening unrelated decisions.

### 18.2 Privacy remains mandatory

The decision to defer full-scale data population does not defer the privacy requirements belonging to current engineering functionality.

Continue to apply Part I, Section 6.

In particular:

- Identify applicable privacy requirements from the authoritative privacy records.
- Test relevant authorised and unauthorised application and database access.
- Preserve database-level restrictions where the architecture requires them.
- Keep unimplemented privacy controls visible in the privacy traceability register.
- Retain BLOCKED or NOT VERIFIED where actual implementation or evidence is missing.
- Do not declare a milestone fully accepted while applicable mandatory privacy requirements remain unfulfilled, unless an explicit owner-approved exception exists.

Do not confuse D-10, which concerns the database destination for the future M5.1 population, with other privacy-related owner decisions or database access-control requirements.

### 18.3 Other current engineering work and prerequisites

Continue independent work that is ready to proceed.

For example, an unavailable NASA Earthdata credential for real IMERG acquisition must be reported as a genuine external prerequisite. It must not prevent unrelated implementation or verification from continuing.

Similarly, an outstanding privacy decision must not be used to abandon unrelated work. Continue the work that can safely proceed while preserving the unresolved privacy requirement and its actual acceptance status.

Do not begin M5.2 WS2.

Do not add new milestones or expand the current assignment into an open-ended architecture review.

## 19. Required reconciliation and execution behaviour

Carry out the following work in order:

### Step 1 — Establish the actual starting point

Inspect:

- Repository and working-tree status.
- Branch and current commit.
- Existing local commits and remote tracking state.
- Relevant worktrees and trajectory ownership.
- Existing uncommitted and untracked work.
- Applicable source-of-truth documents and evidence.

Do not overwrite valid work or assume that the main worktree, another trajectory or an older checkout is automatically authoritative.

### Step 2 — Reconcile the decision records

Update the existing canonical M5.1, owner-decision and engineering acceptance records so they consistently express the owner's sequencing decision.

Do not create competing decision registers or duplicate acceptance systems.

Where historical milestone acceptance and current engineering-phase acceptance serve different purposes, preserve their distinction.

### Step 3 — Reconcile directly conflicting documentation

Update directly conflicting descriptions in the M5.1 runbook, performance/resource documentation and relevant continuity or milestone references.

A future full-scale operational procedure may continue to describe how the deferred import will be executed. It must not state or imply that the operation is a prerequisite for finishing current software engineering.

Clearly identify the current engineering verification requirements separately from the deferred full-scale population requirements.

### Step 4 — Continue current engineering implementation

After reconciling the records, continue the outstanding current-phase implementation and verification.

Do not stop at an audit, report or documentation update.

Implement the available engineering work, test it and preserve evidence.

### Step 5 — Review and checkpoint

Create a recoverable local Git checkpoint after the work is complete and reviewed internally for correctness.

Do not push, publish branches, open pull requests, merge or change the remote `main` branch.

Submit the actual implementation, evidence and local commit hashes for human review.

## 20. Explicit prohibitions for this assignment

Do not:

- Execute the 32-million-row full-scale M5.1 population.
- Treat full-scale population as a prerequisite for current engineering completion.
- Reopen D-10 or request the same owner decision again.
- Start, recover, modify, delete, overwrite or repurpose the historical 19 GB database.
- Declare the deferred population PASS, COMPLETE or CANCELLED.
- Remove historical M5.1 acceptance criteria.
- Confuse importer engineering with full-scale data population.
- Confuse the M5.1 population with future professional data contributions.
- Defer current engineering privacy requirements merely because later data population is deferred.
- Invent acceptance thresholds, replacement architecture, milestone numbers or owner decisions.
- Begin M5.2 WS2.
- Introduce unrelated refactoring, tools, frameworks, milestones or documentation systems.
- Replace implementation with repeated investigation or planning.
- Use destructive Git operations.
- Publish any changes to GitHub without explicit owner authorization.

## 21. Required reporting and handover

The engineering models must produce a factual report covering:

1. **Starting point:** Repository, branch, initial commit, working-tree state and trajectory.
2. **Owner decision:** How the established sequencing decision was represented in the repository.
3. **Documentation reconciliation:** Exact files changed, why they changed and which conflicts were resolved.
4. **M5.1 population:** Confirmation it remains recorded as DEFERRED — POST-ENGINEERING DATA POPULATION, with its acceptance criteria preserved.
5. **D-10:** Confirmation it is deferred until full-scale population scheduling and is no longer represented as a current engineering blocker.
6. **Historical database:** Confirmation that the approximately 19 GB cluster was preserved and not started, recovered or modified.
7. **Importer engineering:** Actual implementation, tests and verification completed.
8. **Privacy:** Applicable privacy requirements, implementation status, tests and outstanding restrictions.
9. **Other engineering:** Relevant implementation, regressions, integrations and verification.
10. **Verification evidence:** Exact commands, tested Git commits, results, exit statuses, skips, logs and evidence locations.
11. **Outstanding work:** Genuine defects, blockers, unavailable prerequisites and owner decisions, clearly distinguished.
12. **Git checkpoint:** Local commits, branch, modified files, untracked files and working-tree state.
13. **Publication:** Explicit confirmation that no changes were remotely published.
14. **Next task:** The next genuine outstanding engineering activity, without reopening settled decisions or expanding scope.

Use the project's established status vocabulary: PASS, FAIL, NOT RUN, BLOCKED and NOT VERIFIED.

Never claim that work passed when it was not executed, that a deferred operation was completed, or that a document update is equivalent to implementation.

## 22. Final execution boundary

The models must execute this assignment under the permanent requirements in Part I.

The project owner retains authority over product direction, architecture, privacy and operational decisions, human acceptance and publication.

The technical interpreter and reviewer must preserve the owner's intent and evaluate the actual implementation and evidence.

The engineering models must implement, test, verify and report the assigned work.

After completing the assignment, models must stop and submit their review package for human evaluation. They must not publish implementation changes remotely without explicit owner authorization.

**The objective is to preserve the owner's established project direction, make the agreed M5.1 sequencing operational in the repository, complete the engineering work that belongs in the current phase, and submit the actual results for human review.**

**Do not reopen settled decisions. Do not weaken engineering or privacy acceptance. Do not confuse future data population with current software engineering. Build, test, demonstrate and submit the work.**
