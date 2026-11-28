"""The consolidated required check: one stable status that is green only if every job the tier
requires concluded `success`.

    NEEDS='${{ toJSON(needs) }}' python3 ci/scripts/gate.py <pr|release|extended>

GitHub reports a job that was SKIPPED (an `if:` that evaluated false, a failed dependency) as
"skipped", and a required check that never ran as "expected — waiting" or, for skipped jobs, as
passing. Branch protection that lists individual jobs can therefore be satisfied by a job that did
not run. This gate is the one check branch protection requires: it runs `if: always()`, and it
fails unless EVERY job the tier expects is present in `needs` with result `success`. A job it does
not know is treated as expected (fail closed); a job outside the tier must have been skipped.
"""
from __future__ import annotations

import json
import os
import sys

PR = ["static", "secrets", "dependencies", "weespas", "weespas-postgres", "commerce", "insar",
      "mobility", "twin", "weespas-frontend", "insar-frontend", "browser-e2e", "twin-e2e"]
TIERS = {
    "pr": PR,
    "release": PR + ["cross-service"],
    "extended": PR + ["cross-service", "repeatability"],
}


def main() -> int:
    tier = sys.argv[1]
    needs = json.loads(os.environ["NEEDS"])
    expected = TIERS[tier]
    every = set().union(*TIERS.values())
    problems = []
    for job in expected:
        result = needs.get(job, {}).get("result", "absent")
        if result != "success":
            problems.append(f"{job}: {result}")
    for job, info in needs.items():
        result = info.get("result")
        if job not in every and result != "success":
            problems.append(f"{job}: {result} (unknown to the gate — fail closed)")
        elif job in every and job not in expected and result not in ("skipped", "success"):
            problems.append(f"{job}: {result} (outside the {tier} tier, but it ran and did not pass)")
    print(f"{tier} gate: {len(expected)} required jobs")
    for job in expected:
        print(f"  {needs.get(job, {}).get('result', 'absent'):>9}  {job}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write(f"### {tier} gate: {'❌ FAILED' if problems else '✅ passed'}\n\n")
            fh.write("\n".join(f"- {job}: `{needs.get(job, {}).get('result', 'absent')}`" for job in expected) + "\n")
    if problems:
        print("FAILED:\n  " + "\n  ".join(problems))
        return 1
    print("passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
