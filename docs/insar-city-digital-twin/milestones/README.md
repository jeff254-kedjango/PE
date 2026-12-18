# Milestones — the single source of truth for "where is M<N>?"

> **Current status of every milestone: [STATUS.md](STATUS.md)** (generated — never edited by hand).
> Tool: `dev/audit/pe-audit` (the same as `python -m PE.dev.audit` on Python ≥ 3.11). Operating protocol for a
> session: [`CLAUDE.md`](../../../CLAUDE.md) at the repository root.

This directory exists so that the instruction

> *"Evaluate the implementation condition of M12 against our development standards; if it passes continue to M13,
> otherwise continue hardening it until it meets the threshold in our design and implementation files."*

has exactly one meaning, for any session, any model and the Project Owner, and can be carried out with five
commands (§3). It replaces status restated by hand in several documents with:

| File | What it is | Who writes it |
|---|---|---|
| `M<NN>.toml` | the milestone's definition: objective, authoritative sources, dependencies, work packages, the documents that must stay in step, and every acceptance criterion with how it is verified and its threshold | engineering, reviewed like code; criteria come from the specification, never invented here |
| `results/M<NN>.json` | the recorded result of each criterion: status, date, tree, counts, duration, evidence | **only the tool** (`run`, `record`, `import-history`); a hand edit is detected by `sync` |
| `STATUS.md` | every milestone's gate, counts, open Owner decisions, data blocks | **only the tool** (`render`) |

The specification documents (07, 15, 24, the per-milestone documents, `m12/assignment-2026-12-17.md`, the WP-C
acceptance records) remain the authority for *what is required*. A milestone file points at them and `sync` fails
when the two disagree.

## 1. The DEVELOPMENT STANDARD (the engineering threshold)

A milestone's **engineering threshold is met** — `gate` prints **PROCEED** — when all three hold:

1. every criterion of `class = "engineering"` and `gate = "blocking"` is **PASS** (or **PASS WITH LIMITATIONS**, the
   limitation recorded) **on the current tree** — a result produced on different content is `STALE` and does not count;
2. `sync` is clean for the milestone (design files, implementation records, milestone file, results, generated
   documents and code agree);
3. every criterion that is not a current pass is either a non-blocking engineering criterion, or of class
   `real_data`, `owner_decision` or `external` with its **safe default** recorded and a non-blocking gate.

Otherwise:

- **HARDEN** — engineering work or re-verification is outstanding. The gate lists the failing, stale, historical
  and not-run engineering criteria in priority order (FAIL, BLOCKED, missing evidence, STALE, NOT VERIFIED,
  HISTORICAL, NOT RUN), each with the exact command that reproduces it.
- **BLOCKED** — engineering cannot proceed without something it cannot produce: a `blocking` criterion that is not
  an engineering criterion is unresolved; an engineering blocking criterion is recorded `BLOCKED` on the current
  tree; the milestone has no specified blocking engineering criterion; or `planning = "proposed"` — its acceptance
  criteria are only proposed and require Owner approval first (M18 … M23 are in this state by design).

Exit codes of `gate`: 0 PROCEED, 1 HARDEN, 2 BLOCKED.

**What the threshold is not.** Engineering threshold ≠ Owner acceptance ≠ real-world validation; the tool prints
this every time. The two-tap rule applies: development-pathway (synthetic / fixture / development-identity)
evidence satisfies **engineering** criteria only. Real-data accuracy, Owner decisions and external dependencies are
separate criteria (`real_data`, `owner_decision`, `external`); they never become PASS from a development run, and
the tool never records an Owner decision or acceptance. Dependencies (`depends_on`) are shown, not enforced: an
earlier milestone that is not re-verified does not block a later one by itself.

**Statuses** (the project's seven): `PASS`, `FAIL`, `NOT RUN`, `BLOCKED`, `NOT VERIFIED`, `PASS WITH LIMITATIONS`,
`NEEDS OWNER DECISION`. **States the tool adds** when it compares a recorded result with the present tree — none of
them is a pass: `STALE` (the check definition or a file under the criterion's `paths` changed since the result),
`HISTORICAL` (transcribed from an older record by `import-history`; not re-verified by this tool),
`EVIDENCE MISSING` (the evidence files of the result are no longer on disk), `INCOMPLETE` (the wired checks pass but
the check still lists `planned` verification that is not in the tree).

A PASS is only ever decided by the tool from an execution (`run`): exit code 0, no failure or error, **no skip**
(a skip is not a pass; pytest runs under `PE_CI_GUARD=1`), at least `min_tests` tests, or by `record` with an
evidence file for a result produced by a long external run. A measured threshold is taken from the specification;
where the specification gives none the criterion says `threshold = "NEEDS OWNER DECISION"` or names the documented
provisional value as provisional — a threshold is never invented.

## 2. The milestone file

```toml
id = "M12"                                   # must match the file name
title = "Building Condition and Property Intelligence"
objective = "…"                              # from the roadmap row
planning = "active"                          # active | defined (specified, not started) | proposed (criteria not yet specified)
depends_on = ["M5", "M7"]                    # must equal the dependency graph of 07 §1 where the milestone is drawn there
mentions = ["M12", "WP-C12"]                 # tokens a design doc / record must contain (default: the id, "Milestone N")
design_docs = ["docs/…/26-m12-….md"]         # implementation logic — must exist and mention the milestone
implementation_records = ["docs/commerce/wp-c12-acceptance-record.md"]   # progress records — same rule
generators = ["commerce-permission-docs"]    # generated documents that must be up to date (dev/audit/sync.py GENERATORS)
test_globs = ["twin/tests/test_m12_*.py"]    # every matching test file must be a target of some criterion (nothing unwired)
criteria_spec = "…"                          # only when there are no criteria yet: where they will be specified

[[sources]]                                  # the authoritative specification
doc = "docs/insar-city-digital-twin/07-milestone-dependencies-and-risk-register.md"
anchor = "2-milestone-mapping"               # a heading anchor that must exist in the doc
note = "M12 row"
# pending = true                             # only while another workstream is still writing the document

[[work_packages]]
id = "Core"
title = "Building condition and BIM / IFC"

[[spec_ids]]                                 # ids found in the doc by the pattern ⇄ criteria ids: both directions
doc = "docs/insar-city-digital-twin/15-commerce-development-plan-m7-m13.md"
pattern = 'AC-C12-\d+'

[[criteria]]
id = "AC-C12-1"                              # the specification's own id; otherwise M<N>-<AREA>-<n>
statement = "An unopened prompt disappears at 10 s ± 0.5 s and its body is no longer stored anywhere; …"
source = "15 §10 item 10; m12/assignment-2026-12-17.md Part C"
work_package = "WP-C12"
class = "engineering"                        # engineering | real_data | owner_decision | external
gate = "blocking"                            # blocking | release_gate | informational
paths = ["weespas/shopfloor/**/*.py"]        # code / docs whose change makes a recorded result STALE (targets are added automatically)
limitations = "…"                            # optional: a pass is then recorded as PASS WITH LIMITATIONS with this text
safe_default = "…"                           # required for every class other than engineering
owner_decision = "OD-35"                     # optional: the decision id it waits for
default_status = "NOT VERIFIED"              # optional: the state shown before any result (never a pass)
added = "2026-12-17"                         # optional, with kind = "hardening": a dated hardening criterion
kind = "hardening"

[criteria.check]
type = "pytest"                              # pytest | vitest | tsc | browser | command | evidence | doc | unspecified
profile = "weespas"                          # pytest: twin | commerce-sqlite | commerce-postgres | weespas | weespas-postgres | seed | plain
targets = ["weespas/tests/test_shopfloor_prompts.py"]   # repository-relative; `file::test` allowed; must exist
planned = ["weespas-frontend/e2e/shopfloor.e2e.cjs"]    # named by the spec, not yet in the tree (sync demands promotion once it exists)
args = ["-k", "expiry"]                      # optional extra pytest arguments
threshold = "all pass, 0 skipped; expiry measured 10 s ± 0.5 s (15 §10 AC-C12-1)"
min_tests = 1                                # optional floor on executed tests

[criteria.historical]                        # optional: what an older record says — imported as HISTORICAL, never current
status = "PASS"
date = "2026-12-16"
record = "docs/commerce/wp-c11-acceptance-record.md#3-acceptance-criteria"
tree = "8199009 + uncommitted"
evidence = "~/.local/share/pe-evidence/2026-12-16-r3/wp-c11/….log"   # flagged when it is no longer on disk
note = "…"
```

A criterion that needs more than one way of verification carries several checks instead of one
`[criteria.check]` — each with its own type / profile, optional own `id` and `paths`:

```toml
[[criteria.checks]]
id = "backend"
type = "pytest"
profile = "weespas"
targets = ["weespas/tests/test_shop_floor_chat.py::test_location_needs_consent_for_every_message"]
threshold = "all pass, 0 skipped"

[[criteria.checks]]
id = "component"                # vitest = COMPONENT (mocked) evidence, never browser evidence
type = "vitest"
app = "weespas-frontend"
targets = ["weespas-frontend/src/components/shopfloor/ShopFloorThread.test.tsx"]
threshold = "all pass, 0 skipped"

[[criteria.checks]]
id = "browser"                  # real Chromium against real services on a disposable stack
type = "browser"
profile = "weespas-e2e"         # ci/test-e2e.sh <tier> <spec…>   |  "twin-e2e" → ci/test-twin-e2e.sh <spec…>
tier = "pr"
targets = ["weespas-frontend/e2e/shop-floor.e2e.cjs"]
threshold = "every journey passes, 0 skipped, 0 flaky"
```

The criterion is a pass only when **every** check is a pass on the current tree; its status is the worst check
(a check that could not run is NOT RUN); evidence is kept per check; `run --criterion ID` runs all of them; one
content hash covers all checks, so a change under any check's paths makes the whole criterion STALE. An `evidence`
or `unspecified` check cannot be combined with others. Browser profiles reuse `node_modules` and hand the stack a
throwaway key pair through `E2E_JWT_KEY_DIR` — nothing is written into `dev/keys`, `PE_ALLOW_DEV_KEYGEN` is never set.

Check types: `pytest` runs through `dev/audit/runner.sh` (disposable PostgreSQL / Redis from `ci/lib.sh`, the
project virtualenvs, `PE_CI_GUARD=1`); `vitest` / `tsc` take `app` (the frontend directory); `command` / `browser`
take `argv` (+ `cwd`) and pass on exit 0 — a `browser` check must drive a real browser against real services
(component or mocked tests are `vitest`, never `browser`); `doc` takes `path` and `must_contain` /
`must_not_contain` strings; `evidence` cannot be executed — its result comes from `record` with an evidence file
(real data, an external run, a recorded decision); `unspecified` marks a criterion whose verification is not yet
designed.

## 3. Commands

```
dev/audit/pe-audit sync M12        # drift check; exit 1 and the exact list of what to fix          (sync --all: everything)
dev/audit/pe-audit status M12      # criteria, recorded results, STALE / missing evidence, verdict   (read-only, runs nothing)
dev/audit/pe-audit run M12         # execute every check that is not a current pass, under the shared lock; evidence kept;
                                   #   results + STATUS.md updated; prints the gate.  --only-stale | --failed | --all | --criterion ID
dev/audit/pe-audit gate M12        # PROCEED / HARDEN / BLOCKED (exit 0 / 1 / 2)
dev/audit/pe-audit render          # regenerate STATUS.md
dev/audit/pe-audit record M12 --criterion ID --status "PASS WITH LIMITATIONS" --evidence <file> [--limitations …] [--counts c/p/f/s]
dev/audit/pe-audit import-history --all    # (re)transcribe [criteria.historical] blocks; never replaces a run / record result
```

Environment: `PE_TEST_LOCK` (the host's shared flock file — every agent and developer on the host must use the
same one; default `/tmp/pe-test.lock`), `PE_AUDIT_EVIDENCE_DIR` (default `~/.local/share/pe-evidence/<date>-audit/`; evidence goes to
`<dir>/M<N>/<criterion>-<time>.{log,junit.xml,meta}`, new files only), `PE_AUDIT_PYTHON`.

`sync` checks: the milestone file is well-formed; every source document and section anchor exists; every design
document and implementation record exists and mentions the milestone; `depends_on` equals the dependency graph of
07 §1; every criterion id in the specification (per `[[spec_ids]]`) is in the milestone file and the reverse; every
check target, document and command path exists; a planned target that has appeared is promoted; every `paths` glob
matches a file; results belong to existing criteria and were not edited by hand; generated documents are up to date
(the Commerce permission catalogue, `STATUS.md`); backticked repository paths in
`docs/product/capability-register*.md` exist.

## 4. Rules for changing these files

- A criterion is added, changed or removed only together with the specification that states it (`sync` enforces
  the id sets). Hardening rounds add dated criteria (`added`, `kind = "hardening"`) with the assignment's ids.
- Never write a status into a milestone file except inside `[criteria.historical]` (a quotation of an older record,
  with its date and section) — and never edit `results/*.json` or `STATUS.md`.
- A design document or record states status by linking to `STATUS.md#M<N>`, not by restating it.
- Owner decisions are never recorded here as taken. An `owner_decision` criterion becomes PASS only through
  `record` with the Owner's own recorded decision as the evidence file.
