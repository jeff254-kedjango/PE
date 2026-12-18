"""Milestone files (milestones/M<NN>.toml): loading, validation, and the content hash that makes a result stale."""
from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MILESTONES_REL = "docs/insar-city-digital-twin/milestones"

CLASSES = ("engineering", "real_data", "owner_decision", "external")
GATES = ("blocking", "release_gate", "informational")
CHECK_TYPES = ("pytest", "vitest", "tsc", "browser", "command", "evidence", "doc", "unspecified")
PLANNING = ("active", "defined", "proposed")
STATUSES = ("PASS", "FAIL", "NOT RUN", "BLOCKED", "NOT VERIFIED", "PASS WITH LIMITATIONS", "NEEDS OWNER DECISION")
PASSING = ("PASS", "PASS WITH LIMITATIONS")
BROWSER_PROFILES = ("weespas-e2e", "twin-e2e")
NOT_EXECUTABLE = ("evidence", "unspecified")
PYTEST_PROFILES = ("twin", "commerce-sqlite", "commerce-postgres", "weespas", "weespas-postgres", "seed", "plain")
NEEDS_OWNER = "NEEDS OWNER DECISION"
_SKIP_DIRS = {"__pycache__", "node_modules", ".git", ".ci-work", "dist", ".pytest_cache"}


class DefinitionError(Exception):
    """A milestone file that cannot be used (reported by `sync` as drift, with the file and the reason)."""


@dataclass
class Criterion:
    id: str
    statement: str
    source: str
    cls: str
    gate: str
    checks: list[dict]
    paths: list[str] = field(default_factory=list)
    work_package: str = ""
    safe_default: str = ""
    default_status: str = ""
    limitations: str = ""
    owner_decision: str = ""
    added: str = ""
    kind: str = ""
    historical: dict | None = None

    def __post_init__(self) -> None:
        if isinstance(self.checks, dict):          # one check
            self.checks = [self.checks]
        for i, chk in enumerate(self.checks, 1):
            chk.setdefault("id", str(i))

    @property
    def check(self) -> dict:
        """The first (usually the only) check."""
        return self.checks[0] if self.checks else {}

    @property
    def targets(self) -> list[str]:
        return [t for chk in self.checks for t in chk.get("targets", [])]

    @property
    def planned(self) -> list[str]:
        return [t for chk in self.checks for t in chk.get("planned", [])]

    @property
    def executable(self) -> bool:
        return any(chk.get("type") not in NOT_EXECUTABLE for chk in self.checks)

    def thresholds(self) -> str:
        return " | ".join(dict.fromkeys(str(chk.get("threshold", "")) for chk in self.checks))

    def target_files(self) -> list[str]:
        """Repository-relative files of the check's targets (a pytest node id `file::test` names its file)."""
        return [t.split("::", 1)[0] for t in self.targets]

    def initial_status(self) -> str:
        if self.default_status:
            return self.default_status
        if self.cls == "engineering":
            return "NOT RUN"
        return NEEDS_OWNER if self.cls == "owner_decision" else "NOT VERIFIED"


@dataclass
class Milestone:
    id: str
    title: str
    objective: str
    planning: str
    path: Path
    depends_on: list[str] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)
    work_packages: list[dict] = field(default_factory=list)
    design_docs: list[str] = field(default_factory=list)
    implementation_records: list[str] = field(default_factory=list)
    mentions: list[str] = field(default_factory=list)
    spec_ids: list[dict] = field(default_factory=list)
    generators: list[str] = field(default_factory=list)
    test_globs: list[str] = field(default_factory=list)
    criteria_spec: str = ""
    criteria: list[Criterion] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def number(self) -> int:
        return int(self.id[1:])

    def criterion(self, cid: str) -> Criterion | None:
        return next((c for c in self.criteria if c.id == cid), None)


def milestone_id(text: str) -> str:
    m = re.fullmatch(r"[Mm]0*(\d{1,2})", text.strip())
    if not m:
        raise DefinitionError(f"not a milestone id: {text!r} (expected M1 … M23)")
    return f"M{int(m.group(1))}"


def milestone_file(repo: Path, mid: str) -> Path:
    return repo / MILESTONES_REL / f"M{int(milestone_id(mid)[1:]):02d}.toml"


def results_file(repo: Path, mid: str) -> Path:
    return repo / MILESTONES_REL / "results" / f"M{int(milestone_id(mid)[1:]):02d}.json"


def all_milestone_ids(repo: Path) -> list[str]:
    files = sorted((repo / MILESTONES_REL).glob("M[0-9][0-9].toml"))
    return [f"M{int(f.stem[1:])}" for f in files]


def load(repo: Path, mid: str) -> Milestone:
    """Parse and validate one milestone file. Structural problems are collected in `.errors` (sync reports them);
    only an unreadable file raises."""
    path = milestone_file(repo, mid)
    if not path.is_file():
        raise DefinitionError(f"{path.relative_to(repo)} does not exist")
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise DefinitionError(f"{path.relative_to(repo)}: {exc}") from exc
    errs: list[str] = []
    want = milestone_id(mid)
    if raw.get("id") != want:
        errs.append(f"id is {raw.get('id')!r}, the file name says {want}")
    for key in ("title", "objective"):
        if not str(raw.get(key, "")).strip():
            errs.append(f"missing `{key}`")
    planning = raw.get("planning", "")
    if planning not in PLANNING:
        errs.append(f"`planning` must be one of {PLANNING}, not {planning!r}")
    ms = Milestone(
        id=want, title=str(raw.get("title", "")), objective=str(raw.get("objective", "")), planning=planning, path=path,
        depends_on=[milestone_id(d) for d in raw.get("depends_on", [])], sources=list(raw.get("sources", [])),
        work_packages=list(raw.get("work_packages", [])), design_docs=list(raw.get("design_docs", [])),
        implementation_records=list(raw.get("implementation_records", [])),
        mentions=list(raw.get("mentions", [])) or [want, f"Milestone {want[1:]}"],
        spec_ids=list(raw.get("spec_ids", [])), generators=list(raw.get("generators", [])),
        test_globs=list(raw.get("test_globs", [])),
        criteria_spec=str(raw.get("criteria_spec", "")), errors=errs,
    )
    if not ms.sources:
        errs.append("no `[[sources]]` (the authoritative specification of this milestone)")
    for s in ms.sources:
        if not s.get("doc"):
            errs.append("a `[[sources]]` entry has no `doc`")
    wp_ids = {w.get("id") for w in ms.work_packages}
    seen: set[str] = set()
    for c in raw.get("criteria", []):
        cid = str(c.get("id", "")).strip()
        where = f"criterion {cid or '<no id>'}"
        if not cid:
            errs.append("a criterion has no id")
            continue
        if cid in seen:
            errs.append(f"{where}: duplicate id")
        seen.add(cid)
        if c.get("checks") and c.get("check"):
            errs.append(f"{where}: has both [criteria.check] and [[criteria.checks]] — use one form")
        raw_checks = c.get("checks") or [c.get("check") or {}]
        checks = [dict(x) for x in raw_checks]
        crit = Criterion(
            id=cid, statement=str(c.get("statement", "")).strip(), source=str(c.get("source", "")).strip(),
            cls=c.get("class", ""), gate=c.get("gate", ""), checks=checks, paths=list(c.get("paths", [])),
            work_package=str(c.get("work_package", "")), safe_default=str(c.get("safe_default", "")).strip(),
            default_status=str(c.get("default_status", "")), limitations=str(c.get("limitations", "")).strip(),
            owner_decision=str(c.get("owner_decision", "")), added=str(c.get("added", "")), kind=str(c.get("kind", "")),
            historical=c.get("historical"),
        )
        ms.criteria.append(crit)
        if not crit.statement:
            errs.append(f"{where}: no statement")
        if not crit.source:
            errs.append(f"{where}: no source reference")
        if crit.cls not in CLASSES:
            errs.append(f"{where}: class {crit.cls!r} is not one of {CLASSES}")
        if crit.gate not in GATES:
            errs.append(f"{where}: gate {crit.gate!r} is not one of {GATES}")
        if crit.work_package and crit.work_package not in wp_ids:
            errs.append(f"{where}: work_package {crit.work_package!r} is not declared in [[work_packages]]")
        if crit.default_status and crit.default_status not in STATUSES:
            errs.append(f"{where}: default_status {crit.default_status!r} is not a status")
        if crit.default_status in PASSING:
            errs.append(f"{where}: default_status may not be a pass — a pass is only ever a recorded result")
        if crit.cls in CLASSES and crit.cls != "engineering" and not crit.safe_default:
            errs.append(f"{where}: class {crit.cls} needs a `safe_default` (what is in force until it is resolved)")
        check_ids = [chk["id"] for chk in crit.checks]
        if len(set(check_ids)) != len(check_ids):
            errs.append(f"{where}: its checks have duplicate ids")
        kinds = {chk.get("type") for chk in crit.checks}
        if len(crit.checks) > 1 and kinds & set(NOT_EXECUTABLE):
            errs.append(f"{where}: an `evidence` / `unspecified` check cannot be combined with other checks "
                        "(a recorded result covers the whole criterion)")
        for check in crit.checks:
            cw = where if len(crit.checks) == 1 else f"{where} check {check['id']}"
            ctype = check.get("type", "")
            if ctype not in CHECK_TYPES:
                errs.append(f"{cw}: check.type {ctype!r} is not one of {CHECK_TYPES}")
            if not str(check.get("threshold", "")).strip():
                errs.append(f"{cw}: check has no `threshold` (use \"{NEEDS_OWNER}\" where the specification gives none)")
            if ctype == "pytest" and check.get("profile") not in PYTEST_PROFILES:
                errs.append(f"{cw}: pytest check needs `profile`, one of {PYTEST_PROFILES}")
            if ctype in ("vitest", "tsc") and not check.get("app"):
                errs.append(f"{cw}: {ctype} check needs `app` (the frontend directory)")
            if ctype == "browser" and check.get("profile") and check["profile"] not in BROWSER_PROFILES:
                errs.append(f"{cw}: browser profile must be one of {BROWSER_PROFILES}")
            if ctype == "command" and not (isinstance(check.get("argv"), list) or check.get("planned")):
                errs.append(f"{cw}: command check needs `argv` (a list), or `planned` while its script does not exist")
            if ctype == "browser" and not (check.get("profile") or isinstance(check.get("argv"), list) or check.get("planned")):
                errs.append(f"{cw}: browser check needs `profile` (+ `targets`), or `argv`, or `planned`")
            if ctype == "doc" and not check.get("path"):
                errs.append(f"{cw}: doc check needs `path`")
        hist = crit.historical
        if hist is not None:
            if hist.get("status") not in STATUSES:
                errs.append(f"{where}: historical.status {hist.get('status')!r} is not a status")
            for key in ("date", "record"):
                if not hist.get(key):
                    errs.append(f"{where}: historical needs `{key}`")
    if planning == "active" and not ms.criteria:
        errs.append("an active milestone has no criteria")
    if not ms.criteria and not ms.criteria_spec:
        errs.append("no criteria and no `criteria_spec` (where they will be specified)")
    return ms


# ---- content hash -----------------------------------------------------------------------------------------------
def expand(repo: Path, patterns: list[str]) -> list[Path]:
    """Files matching the patterns (repository-relative globs, `**` allowed), sorted, without build/cache dirs."""
    found: set[Path] = set()
    for pat in patterns:
        pat = pat.strip().lstrip("/")
        if not pat:
            continue
        direct = repo / pat
        if not any(ch in pat for ch in "*?["):
            if direct.is_file():
                found.add(direct)
            elif direct.is_dir():
                found.update(p for p in direct.rglob("*") if p.is_file())
            continue
        found.update(p for p in repo.glob(pat) if p.is_file())
    return sorted(p for p in found if not (_SKIP_DIRS & set(p.relative_to(repo).parts)))


def criterion_patterns(crit: Criterion) -> list[str]:
    pats = list(crit.paths) + crit.target_files()
    for chk in crit.checks:
        pats += list(chk.get("paths", []))
        if chk.get("type") == "doc" and chk.get("path"):
            pats.append(chk["path"])
    return sorted(set(pats))


def content_hash(repo: Path, crit: Criterion) -> tuple[str, int]:
    """sha256 over the criterion's check definition and the name + content of every file its `paths` and targets
    match. The working tree is usually uncommitted, so a commit id cannot tell whether a result is current: this
    does. Returns (hex digest, number of files)."""
    h = hashlib.sha256()
    definition = crit.check if len(crit.checks) == 1 else crit.checks
    if len(crit.checks) == 1:
        definition = {k: v for k, v in definition.items() if not (k == "id" and v == "1")}
    h.update(json.dumps(definition, sort_keys=True, ensure_ascii=True).encode())
    files = expand(repo, criterion_patterns(crit))
    for p in files:
        h.update(b"\0" + p.relative_to(repo).as_posix().encode() + b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest(), len(files)
