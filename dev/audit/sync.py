"""Drift check between design files, implementation records, milestone files, results and code.

`static_drift` is pure file inspection (fast, deterministic; `render` and `status` use it). `full_drift` adds the
checks that need a second artefact: the generated STATUS.md, and the generators that have a `--check` mode.
Every line returned says exactly what to fix.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess  # nosec B404 — fixed argv of this checkout's own generators
import sys
from pathlib import Path

from . import model, results

CAPABILITY_GLOB = "docs/product/capability-register*"
STATUS_LINK = "milestones/STATUS.md"
ROADMAP_GRAPH_DOC = "docs/insar-city-digital-twin/07-milestone-dependencies-and-risk-register.md"

# Generators with a verify mode: name → (virtualenv, module, args). A milestone lists the names it depends on in
# `generators = [...]`; `sync --all` checks every one that any milestone lists.
GENERATORS = {
    "commerce-permission-docs": ("commerce", "PE.commerce.scripts.permission_docs", ["--check"]),
}


def slug(heading: str) -> str:
    """GitHub's anchor of a markdown heading."""
    text = re.sub(r"[`*_]|\[([^\]]*)\]\([^)]*\)", lambda m: m.group(1) or "", heading.strip())
    text = re.sub(r"[^\w\- ]", "", text.lower(), flags=re.UNICODE)
    return text.replace(" ", "-")


def anchors(text: str) -> set[str]:
    found: set[str] = set()
    counts: dict[str, int] = {}
    in_code = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        m = re.match(r"#{1,6}\s+(.*?)\s*#*\s*$", line)
        if m:
            s = slug(m.group(1))
            n = counts.get(s, 0)
            counts[s] = n + 1
            found.add(s if n == 0 else f"{s}-{n}")
        found.update(re.findall(r"<a\s+(?:id|name)=[\"']([^\"']+)[\"']", line))
    return found


def _mentions(text: str, tokens: list[str]) -> bool:
    return any(re.search(rf"(?<![\w-]){re.escape(t)}(?![\w])", text) for t in tokens)


def seal(entry: dict) -> str:
    """Integrity value of one result entry: a hand edit of a result changes it (the tool is the only writer)."""
    body = {k: v for k, v in entry.items() if k != "seal"}
    return hashlib.sha256(("pe-audit-result/1\n" + json.dumps(body, sort_keys=True, ensure_ascii=True)).encode()).hexdigest()


def roadmap_edges(repo: Path) -> dict[str, set[str]] | None:
    doc = repo / ROADMAP_GRAPH_DOC
    if not doc.is_file():
        return None
    deps: dict[str, set[str]] = {}
    for a, b in re.findall(r"\bM(\d+)(?:\[[^\]]*\])?\s*-->\s*M(\d+)\b", doc.read_text(encoding="utf-8")):
        deps.setdefault(f"M{int(b)}", set()).add(f"M{int(a)}")
    return deps


def milestone_drift(repo: Path, ms: model.Milestone, data: dict | None = None) -> list[str]:
    out: list[str] = []
    rel = ms.path.relative_to(repo).as_posix()

    def add(msg: str) -> None:
        out.append(f"{ms.id}: {msg}")

    for e in ms.errors:
        add(f"{rel}: {e}")
    # sources, design docs, implementation records
    for s in ms.sources:
        doc = s.get("doc", "")
        p = repo / doc
        if not doc:
            continue
        if not p.is_file():
            if not s.get("pending"):
                add(f"source {doc} does not exist (fix the path in {rel}, or mark it `pending = true` while it is being written)")
            continue
        if s.get("pending"):
            add(f"source {doc} now exists: remove `pending = true` from {rel}")
        if s.get("anchor") and s["anchor"] not in anchors(p.read_text(encoding="utf-8")):
            add(f"source {doc} has no section anchor #{s['anchor']} (fix the anchor in {rel} or restore the heading)")
    for kind, docs in (("design_doc", ms.design_docs), ("implementation_record", ms.implementation_records)):
        for doc in docs:
            p = repo / doc
            if not p.is_file():
                add(f"{kind} {doc} does not exist")
            else:
                text = p.read_text(encoding="utf-8", errors="replace")
                if not _mentions(text, ms.mentions):
                    add(f"{kind} {doc} never mentions {' / '.join(ms.mentions)} — it is not in step with this milestone")
                if kind == "implementation_record" and STATUS_LINK not in text:
                    add(f"{kind} {doc} does not link to {STATUS_LINK}#{ms.id} — add the pointer line under its title "
                        f"(status is generated, not restated by hand)")
    for dep in ms.depends_on:
        if not model.milestone_file(repo, dep).is_file():
            add(f"depends_on {dep} has no milestone file")
    graph = roadmap_edges(repo)
    if graph is not None and (ms.id in graph or any(ms.id in v for v in graph.values())):
        want = graph.get(ms.id, set()) - {"M1"}
        have = set(ms.depends_on) - {"M1"}
        if want != have:
            add(f"depends_on {sorted(have, key=lambda m: int(m[1:]))} differs from the dependency graph of "
                f"{ROADMAP_GRAPH_DOC} §1 {sorted(want, key=lambda m: int(m[1:]))}")
    # acceptance-criterion ids: specification ⇄ milestone file
    ids = {c.id for c in ms.criteria}
    for spec in ms.spec_ids:
        doc, pattern = spec.get("doc", ""), spec.get("pattern", "")
        p = repo / doc
        if not p.is_file():
            add(f"spec_ids document {doc} does not exist")
            continue
        try:
            rx = re.compile(rf"(?<![\w-])(?:{pattern})(?![\w])")
        except re.error as exc:
            add(f"spec_ids pattern {pattern!r} is not a regular expression: {exc}")
            continue
        in_doc = set(rx.findall(p.read_text(encoding="utf-8")))
        if not in_doc:
            add(f"spec_ids pattern {pattern!r} matches nothing in {doc}")
        for cid in sorted(in_doc - ids):
            add(f"criterion {cid} is in {doc} but not in {rel} — add it (or the specification changed)")
        for cid in sorted(i for i in ids if rx.fullmatch(i) and i not in in_doc):
            add(f"criterion {cid} is in {rel} but no longer in {doc} — remove it or restore the specification")
    # checks
    for c in ms.criteria:
        for t in c.target_files():
            if not (repo / t).exists():
                add(f"criterion {c.id}: check target {t} does not exist")
        for chk in c.checks:
            cw = f"criterion {c.id}" + ("" if len(c.checks) == 1 else f" check {chk['id']}")
            for t in chk.get("planned", []):
                hits = model.expand(repo, [t.split("::", 1)[0]])
                if hits:
                    names = ", ".join(h.relative_to(repo).as_posix() for h in hits[:6]) + (" …" if len(hits) > 6 else "")
                    add(f"{cw}: planned target {t} now exists ({names}) — wire the file(s) that verify this "
                        f"criterion into a check's `targets` and drop `planned` in {rel}")
            if chk.get("type") == "doc" and chk.get("path") and not (repo / chk["path"]).is_file() and not chk.get("planned"):
                add(f"{cw}: document {chk['path']} does not exist")
            if chk.get("type") in ("vitest", "tsc") and chk.get("app") and not (repo / chk["app"] / "package.json").is_file():
                add(f"{cw}: frontend {chk['app']} has no package.json")
            if chk.get("type") in ("command", "browser"):
                for arg in chk.get("argv", [])[:2]:
                    if "/" in arg and not arg.startswith(("-", "~", "/")) and not (repo / arg).exists():
                        add(f"{cw}: command path {arg} does not exist")
            if chk.get("type") in ("pytest", "vitest") and not chk.get("targets") and not chk.get("planned"):
                add(f"{cw}: {chk['type']} check has neither `targets` nor `planned`")
            if chk.get("type") == "browser" and chk.get("profile") and not chk.get("targets") and not chk.get("planned"):
                add(f"{cw}: browser check has neither `targets` (spec files) nor `planned`")
            for pat in chk.get("paths", []):
                if not model.expand(repo, [pat]):
                    add(f"{cw}: paths glob {pat!r} matches no file")
        for pat in c.paths:
            if not model.expand(repo, [pat]) and not c.planned:
                add(f"criterion {c.id}: paths glob {pat!r} matches no file (a change there could never make the result stale)")
        if c.historical and c.historical.get("record"):
            rec = results.evidence_path(c.historical["record"])
            if not (repo / rec).is_file():
                add(f"criterion {c.id}: historical.record {rec} does not exist")
        if c.cls == "engineering" and c.gate == "blocking" and c.check.get("type") == "pytest" and not c.paths:
            add(f"criterion {c.id}: no `paths` — name the implementation files whose change makes its result stale")
    # every test file of the milestone is wired to a criterion (no verification is "lost")
    wired = {t for c in ms.criteria for t in c.target_files()}
    for f in model.expand(repo, ms.test_globs):
        relf = f.relative_to(repo).as_posix()
        if relf not in wired:
            add(f"test file {relf} matches test_globs but is not a target of any criterion — wire it in {rel}")
    # results
    data = data if data is not None else results.load(repo, ms.id)
    for cid, entry in sorted(data.get("criteria", {}).items()):
        if cid not in ids:
            add(f"results/{model.results_file(repo, ms.id).name} holds a result for {cid}, which is not a criterion of {rel}")
        if entry.get("status") not in model.STATUSES:
            add(f"result {cid}: status {entry.get('status')!r} is not a status")
        if entry.get("source") not in results.SOURCES:
            add(f"result {cid}: source {entry.get('source')!r} is not one of {results.SOURCES}")
        if entry.get("seal") != seal(entry):
            add(f"result {cid} was edited by hand (integrity value mismatch) — rerun or re-record it: "
                f"dev/audit/pe-audit run {ms.id} --criterion {cid}")
    return out


def capability_drift(repo: Path) -> list[str]:
    """Backticked repository paths in the capability register must exist (routes are in their own column and are
    not files). An absent register is tolerated: it is created by the product documentation work."""
    out = []
    for doc in sorted(repo.glob(CAPABILITY_GLOB)):
        if not doc.is_file():
            continue
        for lineno, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
            for token in re.findall(r"`([^`\s]+)`", line):
                path = re.split(r"::|#|:\d", token, maxsplit=1)[0]
                if "/" not in path or path.startswith(("/", "http", "~", "<")) or any(ch in path for ch in "*{}<>$"):
                    continue
                if not re.search(r"\.[A-Za-z0-9]{1,5}$", path):
                    continue
                if not (repo / path).exists():
                    out.append(f"capability register {doc.relative_to(repo).as_posix()}:{lineno}: `{path}` does not exist")
    return out


def static_drift(repo: Path, mids: list[str]) -> dict[str, list[str]]:
    """{milestone id or "global": [drift lines]} — only keys with drift are present."""
    out: dict[str, list[str]] = {}
    for mid in mids:
        try:
            ms = model.load(repo, mid)
        except model.DefinitionError as exc:
            out[model.milestone_id(mid)] = [f"{model.milestone_id(mid)}: {exc}"]
            continue
        lines = milestone_drift(repo, ms)
        if lines:
            out[ms.id] = lines
    return out


def generator_drift(repo: Path, names: list[str]) -> list[str]:
    out = []
    for name in sorted(set(names)):
        if name not in GENERATORS:
            out.append(f"generator {name!r} is not known to dev/audit/sync.py")
            continue
        venv, module, args = GENERATORS[name]
        py = repo / ".ci-work" / "venvs" / venv / "bin" / "python"
        if not py.exists():
            out.append(f"generator {name}: NOT CHECKED — no {venv} virtualenv at {py.relative_to(repo)} "
                       f"(create it: ci/test-backend.sh {venv} --collect-only, then rerun sync)")
            continue
        root = import_root(repo)
        proc = subprocess.run([str(py), "-m", module, *args], cwd=root, capture_output=True, text=True,  # nosec B603
                              env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1",
                                   "HOME": str(Path.home())})
        if proc.returncode != 0:
            tail = (proc.stdout + proc.stderr).strip().splitlines()[-3:]
            out.append(f"generator {name}: generated documents are out of date — regenerate with "
                       f"`python -m {module}` ({' | '.join(tail)})")
    return out


def import_root(repo: Path) -> Path:
    """A directory from which `import PE` resolves to this checkout (the checkout may have any name)."""
    if repo.name == "PE":
        return repo.parent
    link_dir = repo / ".ci-work" / "audit-root"
    link_dir.mkdir(parents=True, exist_ok=True)
    link = link_dir / "PE"
    if not link.exists():
        link.symlink_to(repo)
    return link_dir


def full_drift(repo: Path, mids: list[str], *, all_milestones: bool) -> dict[str, list[str]]:
    from . import render  # local import: render uses static_drift

    out = static_drift(repo, mids)
    glob: list[str] = []
    if all_milestones:
        present = set(model.all_milestone_ids(repo))
        for n in range(1, 24):
            if f"M{n}" not in present:
                glob.append(f"milestone file M{n:02d}.toml is missing")
    gens: list[str] = []
    for mid in mids:
        try:
            gens += model.load(repo, mid).generators
        except model.DefinitionError:
            pass
    glob += generator_drift(repo, gens)
    glob += capability_drift(repo)
    status = repo / model.MILESTONES_REL / "STATUS.md"
    want = render.render(repo)
    if not status.is_file():
        glob.append(f"{model.MILESTONES_REL}/STATUS.md does not exist — run: dev/audit/pe-audit render")
    elif status.read_text(encoding="utf-8") != want:
        glob.append(f"{model.MILESTONES_REL}/STATUS.md is not what the milestone files, results and current tree "
                    "generate — run: dev/audit/pe-audit render")
    if glob:
        out["global"] = glob
    return out


def main_report(drift: dict[str, list[str]], stream=sys.stdout) -> int:
    total = sum(len(v) for v in drift.values())
    if not total:
        print("sync: CLEAN — design files, implementation records, milestone files, results and code agree", file=stream)
        return 0
    print(f"sync: DRIFT — {total} item(s) to fix", file=stream)
    for key in sorted(drift, key=lambda k: (k == "global", int(k[1:]) if k != "global" else 0)):
        for line in drift[key]:
            print(f"  - {line}", file=stream)
    return 1
