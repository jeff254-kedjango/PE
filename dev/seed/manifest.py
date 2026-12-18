"""The resumable run manifest — one JSON file per phase, rewritten atomically after every batch.

    <state-dir>/<run-id>/manifest-<phase>.json

``run_id`` is stable: a hash of the namespace version, the targets, the county weights and the three target
databases (host, port, name — never a credential). Rerunning the same configuration resumes the same run.

Per phase the manifest holds, for every (entity, county): requested, planned, created, already_present, skipped,
blocked, and the reasons (counted, first examples kept); per step the indices of the COMPLETED chunks. A chunk is
recorded complete only after its last item committed, so an interruption anywhere loses at most the chunk in
progress — whose items are then verified one by one (create-or-verify) on the next run.

Where it lives: ``PE_DEMO_SEED_STATE_DIR`` (default ~/.local/share/pe-demo-seed) — a DURABLE directory. It must not
be a job's temporary directory (ci/lib.sh removes PE_TMP on exit: the first volume run lost its manifest that way);
``state_dir_warning`` says so. ``PE_DEMO_SEED_SNAPSHOT_DIR`` additionally receives a copy of the manifest after every
step and at the end of every phase (``snapshot``).

No secret is ever written here: no password, no key, no URL with credentials.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from PE.dev.seed import NAMESPACE_VERSION

COUNTERS = ("requested", "planned", "created", "already_present", "skipped", "blocked")
_REASON_EXAMPLES = 3


def run_id(targets: dict, weights: dict, specs: dict) -> str:
    doc = {"ns": NAMESPACE_VERSION, "targets": targets, "weights": weights,
           "dbs": {k: [s.host, s.port, s.database] for k, s in sorted(specs.items())}}
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()[:16]


class Manifest:
    def __init__(self, path: Path, *, run: str, phase: str):
        self.path = Path(path)
        self.data = {"format": "pe-dev-seed-manifest/1", "run_id": run, "phase": phase, "status": "new",
                     "started_at": None, "updated_at": None, "finished_at": None, "runs": 0,
                     "counters": {}, "reasons": {}, "chunks": {}, "notes": {}}
        if self.path.exists():
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if loaded.get("run_id") != run or loaded.get("phase") != phase:
                raise ValueError(f"{self.path}: belongs to run {loaded.get('run_id')} / {loaded.get('phase')}")
            self.data = loaded

    # --- counters ---
    def _cell(self, entity: str, county: str) -> dict:
        return self.data["counters"].setdefault(entity, {}).setdefault(county, {c: 0 for c in COUNTERS})

    def set_plan(self, entity: str, county: str, requested: int, planned: int) -> None:
        cell = self._cell(entity, county)
        cell["requested"], cell["planned"] = requested, planned

    def reset_outcomes(self) -> None:
        """A new run of the phase recounts outcomes from scratch (completed chunks are re-verified cheaply)."""
        for by_county in self.data["counters"].values():
            for cell in by_county.values():
                for c in ("created", "already_present", "skipped", "blocked"):
                    cell[c] = 0
        self.data["reasons"] = {}

    def count(self, entity: str, county: str, outcome: str, n: int = 1, reason: str | None = None,
              example: str | None = None) -> None:
        self._cell(entity, county)[outcome] += n
        if reason:
            r = self.data["reasons"].setdefault(entity, {}).setdefault(reason, {"count": 0, "examples": []})
            r["count"] += n
            if example and len(r["examples"]) < _REASON_EXAMPLES:
                r["examples"].append(example)

    def totals(self, entity: str) -> dict:
        out = {c: 0 for c in COUNTERS}
        for cell in self.data["counters"].get(entity, {}).values():
            for c in COUNTERS:
                out[c] += cell[c]
        return out

    # --- chunks ---
    def chunk_done(self, step: str, index: int) -> bool:
        return index in self.data["chunks"].get(step, {}).get("done", [])

    def mark_chunk(self, step: str, index: int, outcome_counts: dict) -> None:
        c = self.data["chunks"].setdefault(step, {"done": [], "outcomes": {}})
        if index not in c["done"]:
            c["done"].append(index)
        c["outcomes"][str(index)] = outcome_counts
        self.save()

    def chunk_outcomes(self, step: str, index: int) -> dict | None:
        return self.data["chunks"].get(step, {}).get("outcomes", {}).get(str(index))

    def note(self, key: str, value) -> None:
        self.data["notes"][key] = value

    # --- lifecycle ---
    def start(self) -> None:
        self.data["runs"] += 1
        self.data["status"] = "running"
        self.data["started_at"] = self.data["started_at"] or _now()
        self.reset_outcomes()
        self.save()

    def finish(self, status: str = "complete") -> None:
        self.data["status"] = status
        self.data["finished_at"] = _now()
        self.save()
        self.snapshot(f"finished-run{self.data['runs']}")

    def snapshot(self, tag: str) -> str | None:
        """Copy the manifest as it is NOW into PE_DEMO_SEED_SNAPSHOT_DIR (if set): ``<run>-<phase>-<tag>.json``.
        A long run leaves a durable trail outside its state directory — a lost state directory loses no evidence.
        Never raises (a snapshot must not fail a run); returns the path written, or None."""
        root = (os.environ.get("PE_DEMO_SEED_SNAPSHOT_DIR") or "").strip()
        if not root:
            return None
        try:
            safe = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in tag)[:80]
            dest = Path(root) / f"{self.data['run_id']}-{self.data['phase']}-{safe}.json"
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, indent=1, sort_keys=True)
                fh.write("\n")
            os.replace(tmp, dest)
            return str(dest)
        except OSError:
            return None

    def save(self) -> None:
        self.data["updated_at"] = _now()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=1, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)


def state_dir_warning(state_dir: str) -> str | None:
    """Why the state directory is not durable (None = it is): under the job's PE_TMP or the system temp directory."""
    import tempfile
    p = Path(state_dir).expanduser().resolve()
    for name, root in (("PE_TMP", os.environ.get("PE_TMP")), ("the system temporary directory", tempfile.gettempdir())):
        if root:
            r = Path(root).resolve()
            if p == r or r in p.parents:
                return (f"the state directory {p} is under {name} ({r}): a cleanup of that directory loses the "
                        "manifests and the placement plan — set PE_DEMO_SEED_STATE_DIR to a durable directory")
    return None


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def load(path: Path) -> dict | None:
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
