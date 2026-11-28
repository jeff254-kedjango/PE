"""Source identity for the M5 benchmarks (M5.1c): WHICH code a measurement ran, proven — not assumed.

Why this exists. `python -m PE.twin.identity` puts the current directory first on `sys.path`, and a relative
`PYTHONPATH=..` means "whatever directory called PE is next to where I am". A benchmark started from the wrong
directory, or in a worktree whose directory is not called `PE`, then imports the PRIMARY checkout for the baseline
and for the candidate alike — and reports two measurements of the same code as a comparison. A symlink alias does not
help: it resolves to wherever it points. So:

  materialise   each variant is a directory of real files (no symlink into a checkout):
                  baseline    `git archive <commit>` — the exact commit, nothing of the working tree
                  candidate   the working tree as it is: every tracked file with its modifications and every
                              untracked file Git does not ignore (`git ls-files -co --exclude-standard`), copied.
                              Ignored files (.ci-work, caches, virtualenvs, data) are not part of the source
  digest        SHA-256 over the sorted lines `<path>\\0<sha256 of the file's bytes>\\n` — deterministic; the same
                files give the same digest wherever they are. Two digests: every file, and the implementation
                (everything but documentation: `docs/` and `*.md`)
  distinct      the two roots are different directories, neither inside the other nor inside a checkout's
                importable tree, with different digests
  proof         every child process reports the files its `PE.*` modules were actually loaded from (and its
                sys.path, cwd, executable); `check_origins` requires ALL of them to lie under the variant's root and
                none under any other root. A run whose origins cannot be proven is INVALID and is never reported

Nothing here trusts a path it was merely told.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

PACKAGE = "PE"
DOC_PREFIXES = ("docs/",)
DOC_SUFFIXES = (".md",)


class SourceIdentityError(RuntimeError):
    """The source a benchmark would run, or ran, cannot be proven. The benchmark must stop."""


def _git(repo: Path, *args: str, text: bool = True):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=text).stdout


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def is_documentation(rel: str) -> bool:
    return rel.startswith(DOC_PREFIXES) or rel.endswith(DOC_SUFFIXES)


def tree_digest(root: Path, files: list[str] | None = None) -> dict:
    """Deterministic digests of the files under `root` (relative POSIX paths, sorted). `files`: the list to hash
    (default: every regular file under root). A symlink is hashed as its link text, never followed."""
    root = Path(root)
    if files is None:
        files = sorted(str(p.relative_to(root)).replace(os.sep, "/") for p in root.rglob("*") if p.is_file() or p.is_symlink())
    full, impl, n_impl, size = hashlib.sha256(), hashlib.sha256(), 0, 0
    per_file = {}
    for rel in sorted(files):
        p = root / rel
        if p.is_symlink():
            digest = hashlib.sha256(("symlink:" + os.readlink(p)).encode()).hexdigest()
        else:
            digest = sha256_file(p)
            size += p.stat().st_size
        per_file[rel] = digest
        line = rel.encode() + b"\0" + digest.encode() + b"\n"
        full.update(line)
        if not is_documentation(rel):
            impl.update(line)
            n_impl += 1
    return {"algorithm": "sha256 over sorted '<path>\\0<sha256(file bytes)>\\n' lines", "files": len(per_file), "bytes": size,
            "sha256": full.hexdigest(), "implementation_files": n_impl, "implementation_sha256": impl.hexdigest(),
            "implementation_excludes": "documentation only: docs/ and *.md", "per_file": per_file}


def materialise_baseline(repo: Path, rev: str, dest: Path) -> dict:
    """The tree of exactly `rev`, from Git's object store, at dest/PE. `rev` must be a full 40-character commit id."""
    if len(rev) != 40 or any(c not in "0123456789abcdef" for c in rev):
        raise SourceIdentityError(f"the baseline must be named by its full commit id, got {rev!r}")
    resolved = _git(repo, "rev-parse", "--verify", rev + "^{commit}").strip()
    if resolved != rev:
        raise SourceIdentityError(f"{rev} resolves to {resolved}")
    root = Path(dest).resolve()
    pkg = root / PACKAGE
    if root.exists():
        shutil.rmtree(root)
    pkg.mkdir(parents=True)
    tar = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", rev], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(pkg)], input=tar, check=True)
    listed = sorted(f for f in _git(repo, "ls-tree", "-r", "--name-only", "-z", rev).split("\0") if f)
    digest = tree_digest(pkg)
    if sorted(digest["per_file"]) != listed:
        raise SourceIdentityError(f"the extracted baseline has {digest['files']} files, commit {rev} lists {len(listed)}")
    return {"variant": "baseline", "method": f"git archive {rev} (the commit's tree from Git's object store; no working-tree file)",
            "commit": rev, "tree": _git(repo, "rev-parse", rev + "^{tree}").strip(), "root": str(root), "package_dir": str(pkg),
            "digest": {k: v for k, v in digest.items() if k != "per_file"}, "per_file": digest["per_file"]}


def materialise_candidate(repo: Path, dest: Path) -> dict:
    """The working tree of `repo` as it is now, copied to dest/PE: tracked files (with their modifications) and
    untracked files that Git does not ignore. Deleted tracked files are absent, as in the working tree."""
    repo = Path(repo).resolve()
    head = _git(repo, "rev-parse", "HEAD").strip()
    names = sorted({f for f in _git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0") if f})
    status = [line for line in _git(repo, "status", "--porcelain=v1", "--untracked-files=all").splitlines() if line]
    root = Path(dest).resolve()
    pkg = root / PACKAGE
    if root.exists():
        shutil.rmtree(root)
    pkg.mkdir(parents=True)
    copied, missing = [], []
    for rel in names:
        src = repo / rel
        if not (src.is_file() or src.is_symlink()):
            missing.append(rel)                         # deleted in the working tree
            continue
        dst = pkg / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink():
            os.symlink(os.readlink(src), dst)
        else:
            shutil.copyfile(src, dst)
            shutil.copymode(src, dst)
        copied.append(rel)
    digest = tree_digest(pkg)
    source_digest = tree_digest(repo, copied)           # the working tree itself, same files: must be the same digest
    if digest["sha256"] != source_digest["sha256"]:
        raise SourceIdentityError("the candidate snapshot differs from the working tree it was copied from (a file changed "
                                  "during the copy)")
    changed = sorted({line[3:].split(" -> ")[-1] for line in status})
    return {"variant": "candidate",
            "method": "copy of the working tree: `git ls-files -z --cached --others --exclude-standard` (tracked files with "
                      "their modifications + untracked files not ignored by Git); real files, no symlink to a checkout",
            "excluded": "everything Git ignores (.gitignore): .ci-work/ (virtualenvs, evidence, work files), __pycache__, "
                        "data and build outputs; and tracked files deleted in the working tree",
            "working_tree": str(repo), "starting_commit": head, "git_status_porcelain": status,
            "modified_or_added_files": changed, "deleted_in_working_tree": missing,
            "root": str(root), "package_dir": str(pkg),
            "digest": {k: v for k, v in digest.items() if k != "per_file"}, "per_file": digest["per_file"]}


def changed_between(baseline: dict, candidate: dict) -> dict:
    """Files that differ between the two materialised trees (by content hash)."""
    a, b = baseline["per_file"], candidate["per_file"]
    return {"only_in_baseline": sorted(set(a) - set(b)), "only_in_candidate": sorted(set(b) - set(a)),
            "different_content": sorted(f for f in set(a) & set(b) if a[f] != b[f])}


def require_distinct(baseline: dict, candidate: dict, checkout: Path) -> dict:
    """The two roots are different, non-nested directories of real files with different content."""
    a, b = Path(baseline["root"]).resolve(), Path(candidate["root"]).resolve()
    checkout = Path(checkout).resolve()
    problems = []
    if a == b or a in b.parents or b in a.parents:
        problems.append(f"baseline root {a} and candidate root {b} are the same directory or nested")
    for name, root in (("baseline", a), ("candidate", b)):
        pkg = root / PACKAGE
        if pkg.is_symlink() or not pkg.is_dir():
            problems.append(f"{name}: {pkg} is not a real directory")
        if pkg.resolve() == checkout:
            problems.append(f"{name}: {pkg} IS the checkout {checkout}")
        if os.path.samefile(pkg, checkout):
            problems.append(f"{name}: {pkg} is the same directory as the checkout {checkout}")
    if baseline["digest"]["sha256"] == candidate["digest"]["sha256"]:
        problems.append("baseline and candidate have the same source digest: there is nothing to compare")
    if baseline["digest"]["implementation_sha256"] == candidate["digest"]["implementation_sha256"]:
        problems.append("baseline and candidate implementations are identical (they differ in documentation only)")
    if problems:
        raise SourceIdentityError("; ".join(problems))
    diff = changed_between(baseline, candidate)
    return {"distinct": True, "baseline_root": str(a), "candidate_root": str(b),
            "inode_of_package_dir": {"baseline": os.stat(a / PACKAGE).st_ino, "candidate": os.stat(b / PACKAGE).st_ino,
                                     "checkout": os.stat(checkout).st_ino},
            "files_only_in_baseline": len(diff["only_in_baseline"]), "files_only_in_candidate": len(diff["only_in_candidate"]),
            "files_with_different_content": len(diff["different_content"]), "difference": diff}


def check_origins(origins: dict, expected_root: Path, forbidden_roots: list[Path], what: str) -> dict:
    """`origins`: what a child process reported (written by _child_bootstrap / the unit worker). Every `PE.*` module
    must have been loaded from under expected_root/PE; none from a forbidden root. Raises SourceIdentityError."""
    expected = (Path(expected_root) / PACKAGE).resolve()
    mods = origins.get("modules") or {}
    if not mods or PACKAGE not in mods:
        raise SourceIdentityError(f"{what}: the process reported no module of package {PACKAGE} — its source is unproven")
    # PE is a namespace package: Python assembles it from EVERY directory called PE on sys.path. Exactly one is allowed.
    paths = [Path(p).resolve() for p in origins.get("package_path") or []]
    if paths != [expected]:
        raise SourceIdentityError(f"{what}: package {PACKAGE} was assembled from {[str(p) for p in paths]}, not from {expected} alone")
    bad, n = [], 0
    for name, file in sorted(mods.items()):
        if file is None:
            continue
        n += 1
        real = Path(file).resolve()
        if expected != real and expected not in real.parents:
            bad.append(f"{name} ← {real}")
        for other in forbidden_roots:
            other = Path(other).resolve()
            if other == real or other in real.parents:
                bad.append(f"{name} ← {real} (inside {other})")
    if bad:
        raise SourceIdentityError(f"{what}: {len(bad)} module(s) were NOT imported from {expected}: " + "; ".join(bad[:6]))
    return {"what": what, "expected_package_dir": str(expected), "modules_checked": n, "all_under_expected_root": True,
            "pid": origins.get("pid"), "cwd": origins.get("cwd"), "executable": origins.get("executable"),
            "sys_path": origins.get("sys_path"), "package_path": [str(p) for p in paths]}


def write_identity(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=False) + "\n")
