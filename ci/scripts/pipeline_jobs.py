"""The jobs of .github/workflows/_pipeline.yml for one tier, as commands — so a local run
(ci/verify.sh) executes EXACTLY what the workflow executes, read from the workflow itself.

    <python with PyYAML> ci/scripts/pipeline_jobs.py <pr|release|extended>
    <python with PyYAML> ci/scripts/pipeline_jobs.py --check

`--check` fails unless, for every tier, the jobs that RUN are exactly the jobs ci/scripts/gate.py
requires, and the gate job `needs` every job — so a job added to the workflow cannot silently be
left out of the required status.

Prints JSON: {"env": {...workflow env...}, "jobs": [{"job": id, "runs": bool, "commands": [...]}]}.
Evaluates each job's `if:` and the `${{ }}` expressions this pipeline uses (inputs.tier, matrix.*,
==, !=, &&, ||, string literals, always()); anything else is an error, never a guess.
"""
from __future__ import annotations

import itertools
import json
import re
import sys
from pathlib import Path

import yaml

PIPELINE = Path(__file__).resolve().parents[2] / ".github/workflows/_pipeline.yml"
_TOKEN = re.compile(r"\s*(inputs\.tier|matrix\.[a-z_-]+|always\(\)|'[^']*'|==|!=|&&|\|\||\(|\))")


def evaluate(expr: str, tier: str, matrix: dict) -> object:
    """A tiny, closed evaluator for GitHub expressions of the forms used in _pipeline.yml."""
    pos, out = 0, []
    expr = expr.strip()
    while pos < len(expr):
        m = _TOKEN.match(expr, pos)
        if not m:
            raise ValueError(f"unsupported expression: {expr!r} (at {expr[pos:]!r})")
        tok = m.group(1)
        pos = m.end()
        if tok == "inputs.tier":
            out.append(repr(tier))
        elif tok.startswith("matrix."):
            out.append(repr(matrix[tok.split(".", 1)[1]]))
        elif tok == "always()":
            out.append("True")
        elif tok.startswith("'"):
            out.append(repr(tok[1:-1]))
        else:
            out.append({"&&": "and", "||": "or"}.get(tok, tok))
    return eval(" ".join(out), {"__builtins__": {}}, {})  # noqa: S307 — tokens are whitelisted above


def substitute(text: str, tier: str, matrix: dict) -> str:
    return re.sub(r"\$\{\{(.*?)\}\}", lambda m: str(evaluate(m.group(1), tier, matrix)), text)


def check(wf: dict) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import gate
    problems = []
    job_ids = [j for j in wf["jobs"] if j != "gate"]
    needs = wf["jobs"]["gate"]["needs"]
    if sorted(needs) != sorted(job_ids):
        problems.append(f"gate needs {sorted(needs)} but the pipeline has {sorted(job_ids)}")
    if wf["jobs"]["gate"].get("if") != "always()":
        problems.append("the gate job must run `if: always()`")
    for tier, expected in gate.TIERS.items():
        running = sorted(j for j in job_ids if not wf["jobs"][j].get("if") or evaluate(wf["jobs"][j]["if"], tier, {}))
        if running != sorted(expected):
            problems.append(f"tier {tier}: runs {running}, gate requires {sorted(expected)}")
    for p in problems:
        print(f"  PIPELINE: {p}")
    print(f"pipeline/gate parity: {len(job_ids)} jobs, {len(gate.TIERS)} tiers — {'FAILED' if problems else 'ok'}")
    return 1 if problems else 0


def main() -> int:
    wf = yaml.safe_load(PIPELINE.read_text())
    if sys.argv[1] == "--check":
        return check(wf)
    tier = sys.argv[1]
    jobs = []
    for job_id, job in wf["jobs"].items():
        if job_id == "gate":
            continue
        cond = job.get("if")
        runs = bool(evaluate(cond, tier, {})) if cond else True
        axes = (job.get("strategy") or {}).get("matrix") or {}
        combos = [dict(zip(axes, values)) for values in itertools.product(*axes.values())] or [{}]
        commands = []
        for combo in combos:
            for step in job["steps"]:
                run = step.get("run", "")
                if run.strip().startswith("ci/"):
                    commands.append(substitute(run.strip(), tier, combo))
        jobs.append({"job": job_id, "runs": runs, "commands": commands})
    print(json.dumps({"env": wf.get("env", {}), "jobs": jobs}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
