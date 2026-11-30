# Engineering acceptance register — software engineering phase

The persistent register of the current phase's engineering requirements (owner directive of 2026-11-30, §6). Every
entry gives:
- **requirement:** its ID and description;
- **target:** a numerical target, or an exhaustive pass/fail check;
- **conditions:** the test environment and workload;
- **how:** the command or procedure that verifies it;
- **result:** the measured result of the latest execution;
- **status:** pass or fail;
- **evidence:** where the logs are;
- **depends on:** any dependency or owner approval.

A requirement is complete only when its criterion has passed and its evidence is recorded.

**Environment for every entry unless stated:**
- local development machine: WSL2 Ubuntu 22.04, PostgreSQL 14 + PostGIS 3, Redis 6;
- Python 3.10.12 (system: GDAL 3.4.1) and Python 3.12 (Weespas); Node 22;
- class **DEV** (05 §1.2): shared with other work, so never SRV-REF acceptance evidence.

**Evidence root:** `.ci-work/engineering-phase/evidence/` (git-ignored; SHA-256 manifest `MANIFEST.sha256` there).
Verification is local only. GitHub is the remote and is not part of verification.

**Status values:** PASS · FAIL · NOT RUN (with the reason) · MEASURED — TARGET AWAITING OWNER APPROVAL ·
PLANNED · DEFERRED TO REAL-WORLD EVALUATION.

<!-- sections below are filled from executed runs only -->
