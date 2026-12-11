"""Media continuity check — READ ONLY. Answers "why are the photos and videos not showing?".

A stored media reference is "/uploads/<path>"; the file is "<media root>/<path>"
(core/media_storage.py). Media is therefore displayed only when the media root the application
resolves is the directory that actually holds the files. This script reports, without changing
anything (no file is written, moved or deleted unless --out names a NEW manifest file; the
database is only SELECTed, in a READ ONLY transaction):

    report      the media root in use and where it comes from, how many files it holds, whether it
                (or the private document directory) lies in another user's home directory, and —
                when the database can be reached — how many stored references resolve to a file
                beneath the root, how many are missing, external or malformed
    inventory   a manifest of a directory tree: every file's relative path, size and SHA-256, with
                totals by file type — the "before" and "after" evidence of a media migration
    compare     two manifests: files missing from the second, files whose size or SHA-256 differ

        PYTHONPATH=<parent of PE> python -m PE.weespas.scripts.media_doctor report
        PYTHONPATH=<parent of PE> python -m PE.weespas.scripts.media_doctor report --media-root /srv/candidate/uploads
        PYTHONPATH=<parent of PE> python -m PE.weespas.scripts.media_doctor inventory --root /old/uploads --out before.json
        PYTHONPATH=<parent of PE> python -m PE.weespas.scripts.media_doctor compare before.json after.json

Database: `report` uses the application's own DATABASE_URL (weespas/.env or the environment) for
the Weespas references and, when COMMERCE_CHECK_DATABASE_URL is set, that database for the
commerce references (listing media, shop avatar / banner — the trade and advertisement media).
--no-database skips both. A connection string is never printed.

Exit status: 0 = nothing wrong found, 1 = findings (missing files, an empty or foreign media root,
manifests that differ), 2 = the check could not be completed (e.g. the database was unreachable).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

from PE.ops.backup import media_refs
from PE.weespas.core import media_storage

CHUNK = 1024 * 1024


def _safe_error(exc: BaseException) -> str:
    """The exception's type only: a driver's message can quote the connection string."""
    return type(exc).__name__


def reference_check(service: str, database_url: str, media_root: str) -> dict:
    """Every media reference of ``service``'s database against ``media_root``. SELECT only."""
    from sqlalchemy import create_engine, inspect, text
    from sqlalchemy.pool import NullPool
    url = database_url.replace("postgresql://", "postgresql+psycopg2://", 1) \
        if database_url.startswith("postgresql://") else database_url
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as c:
            postgres = engine.dialect.name == "postgresql"
            if postgres:
                c.execute(text("SET TRANSACTION READ ONLY"))
            schema = "public" if postgres else None
            tables = set(inspect(c).get_table_names(schema=schema))
            columns = media_refs.SERVICE_COLUMNS[service]
            tally = media_refs.collect(lambda col: c.execute(text(media_refs.select_sql(col, schema))), tables, columns)
            c.rollback()
    finally:
        engine.dispose()
    out = media_refs.check_against_root(tally, media_root)
    out.pop("unreferenced_domains", None)
    out["tables_missing"] = sorted({col.table for col in columns} - tables)
    return out


def report(media_root: Optional[str], use_database: bool) -> tuple[dict, int]:
    storage = media_storage.describe_storage()
    root = os.path.abspath(media_root) if media_root else storage["upload_root"]
    out: dict = {"storage": storage, "checked_root": root, "findings": list(storage["warnings"]), "references": {}}
    incomplete = False
    if media_root:
        counts = media_storage._count_files(Path(root))
        out["checked_root_files"] = counts["files"]
        out["checked_root_files_by_subdirectory"] = counts["by_subdirectory"]
        files = counts["files"]
    else:
        files = storage["files"]
    if not os.path.isdir(root):
        out["findings"].append(f"the media root {root} does not exist")
    elif files == 0:
        out["findings"].append(f"the media root {root} holds no files: every stored /uploads/ reference answers 404")

    if use_database and os.path.isdir(root):
        targets = {}
        try:
            from PE.weespas.core.config import settings
            targets["weespas"] = settings.database_url
        except Exception as exc:  # noqa: BLE001
            out["references"]["weespas"] = {"error": f"settings could not be loaded ({_safe_error(exc)})"}
            incomplete = True
        if os.environ.get("COMMERCE_CHECK_DATABASE_URL"):
            targets["commerce"] = os.environ["COMMERCE_CHECK_DATABASE_URL"]
        else:
            out["references"]["commerce"] = {"skipped": "COMMERCE_CHECK_DATABASE_URL is not set"}
        for service, url in targets.items():
            try:
                result = reference_check(service, url, root)
            except Exception as exc:  # noqa: BLE001 - reported; never the message (may quote the URL)
                out["references"][service] = {"error": f"the database could not be read ({_safe_error(exc)})"}
                incomplete = True
                continue
            out["references"][service] = result
            if result["missing"]:
                out["findings"].append(f"{service}: {result['missing']} of {result['local_files_referenced']} "
                                       "referenced local files are not beneath the media root")
            for key, label in (("path_escapes", "references that escape the media root"),
                               ("size_mismatch", "files whose size differs from the database's record"),
                               ("malformed", "malformed reference values")):
                if result.get(key):
                    out["findings"].append(f"{service}: {result[key]} {label}")
    elif not use_database:
        out["references"] = {"skipped": "--no-database"}
    out["ok"] = not out["findings"] and not incomplete
    return out, (2 if incomplete else (0 if out["ok"] else 1))


def inventory(root: str) -> dict:
    """{files: {relative path: [size, sha256]}, totals}. Regular files only; symlinks are listed, not followed."""
    base = os.path.abspath(root)
    if not os.path.isdir(base):
        raise FileNotFoundError(base)
    files: dict = {}
    by_type: Counter = Counter()
    bytes_by_type: Counter = Counter()
    symlinks = []
    for directory, subdirectories, names in os.walk(base, followlinks=False):
        subdirectories.sort()
        for name in sorted(names):
            path = os.path.join(directory, name)
            rel = os.path.relpath(path, base).replace(os.sep, "/")
            if os.path.islink(path):
                symlinks.append(rel)
                continue
            if not os.path.isfile(path):
                continue
            digest = hashlib.sha256()
            size = 0
            with open(path, "rb") as f:
                while True:
                    block = f.read(CHUNK)
                    if not block:
                        break
                    digest.update(block)
                    size += len(block)
            files[rel] = [size, digest.hexdigest()]
            kind = os.path.splitext(name)[1].lower() or "(no extension)"
            by_type[kind] += 1
            bytes_by_type[kind] += size
    return {"root": base, "file_count": len(files), "total_bytes": sum(v[0] for v in files.values()),
            "by_type": dict(sorted(by_type.items())), "bytes_by_type": dict(sorted(bytes_by_type.items())),
            "symlinks_not_followed": symlinks, "files": files}


def compare(before: dict, after: dict) -> dict:
    a, b = before["files"], after["files"]
    missing = sorted(p for p in a if p not in b)
    changed = sorted(p for p in a if p in b and list(a[p]) != list(b[p]))
    extra = sorted(p for p in b if p not in a)
    return {"before_files": len(a), "after_files": len(b), "identical": len(a) - len(missing) - len(changed),
            "missing_in_after": len(missing), "changed": len(changed), "only_in_after": len(extra),
            "examples": {"missing_in_after": missing[:10], "changed": changed[:10], "only_in_after": extra[:10]},
            "ok": not missing and not changed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command")
    r = sub.add_parser("report")
    r.add_argument("--media-root", help="check this directory instead of the media root in use (a candidate to restore from)")
    r.add_argument("--no-database", action="store_true")
    i = sub.add_parser("inventory")
    i.add_argument("--root", required=True)
    i.add_argument("--out", help="write the manifest to this NEW file (refused if it exists); default: totals to stdout")
    c = sub.add_parser("compare")
    c.add_argument("before")
    c.add_argument("after")
    a = ap.parse_args(argv)
    command = a.command or "report"
    try:
        if command == "report":
            out, code = report(getattr(a, "media_root", None), not getattr(a, "no_database", False))
            print(json.dumps(out, indent=2, default=str))
            return code
        if command == "inventory":
            manifest = inventory(a.root)
            if a.out:
                with open(a.out, "x", encoding="utf-8") as f:      # "x": never overwrite
                    json.dump(manifest, f, indent=1, sort_keys=True)
            print(json.dumps({k: v for k, v in manifest.items() if k != "files"}, indent=2))
            return 0
        with open(a.before, encoding="utf-8") as f:
            before = json.load(f)
        with open(a.after, encoding="utf-8") as f:
            after = json.load(f)
        out = compare(before, after)
        print(json.dumps(out, indent=2))
        return 0 if out["ok"] else 1
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
