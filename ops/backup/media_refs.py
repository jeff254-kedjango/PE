"""Database → uploaded-media references of Weespas (ops/README.md, "Uploaded media").

The application stores an uploaded file's location as the URL it serves it under: "/uploads/<path>",
where <path> is relative to the media root (UPLOAD_DIR; routers/media.py, routers/me.py,
services/image_processing.py) and is served by main.py's StaticFiles mount of that root. The columns
below are every database column that holds such a URL — the same list as
weespas/scripts/audit_media_urls.py, plus property_categories.icon_url (tests/test_media_refs_unit.py
fails if a model gains a media column that is not listed here).

A value is classified as:
  local         "/uploads/<path>" — a file under the media root; checked
  external      an absolute http(s) URL — remote media (seed photos, a configured MEDIA_ORIGINS CDN);
                NOT in the local media backup, reported, never treated as a local path
  unrecognised  anything else (a legacy value no current code writes); reported, not a local path
  escape        "/uploads/..." whose path is unsafe (traversal, backslash, control characters, …):
                it could resolve outside the media root — always a finding

Media domains WITHOUT a Weespas database reference: uploads/trade/images and uploads/trade/videos
(the commerce seller console's media) are referenced from the COMMERCE database (listing.media_urls,
seller avatar_url / banner_url), not from Weespas. They are backed up and restored with the media root
and verified against the inventory file by file, but their references are not checked here.

Standard library only (used by pg_backup with psycopg2 and by app_check with SQLAlchemy).
"""
from __future__ import annotations

import hashlib
import os
import stat
from typing import Iterable, NamedTuple

from PE.ops.backup.media_archive import CHUNK, check_relpath

UPLOADS_PREFIX = "/uploads/"


class Column(NamedTuple):
    table: str
    id_col: str
    url_col: str
    size_col: str | None      # the recorded byte size of the file the URL names, when the app records one
    domain: str


COLUMNS: tuple[Column, ...] = (
    Column("property_images", "id", "url", "file_size", "property_images"),
    Column("property_images", "id", "thumbnail_url", None, "property_images"),
    Column("property_videos", "id", "url", "file_size", "property_videos"),
    Column("property_videos", "id", "thumbnail_url", None, "property_videos"),
    Column("property_videos", "id", "streaming_url", None, "property_videos"),
    Column("users", "id", "avatar", None, "avatars"),
    Column("agents", "id", "agent_profile_picture", None, "avatars"),
    Column("property_categories", "id", "icon_url", None, "category_icons"),
)

UNREFERENCED_DOMAINS = {
    "trade/images": "referenced from the commerce database (listing.media_urls, seller avatar/banner), "
                    "not from Weespas: restored and inventory-verified, references not checked",
    "trade/videos": "referenced from the commerce database (listing.media_urls): restored and "
                    "inventory-verified, references not checked",
}


def classify(value) -> tuple[str, str | None]:
    """(kind, relative path or None) of one stored value. kind: local | external | unrecognised | escape."""
    if not isinstance(value, str):
        return "unrecognised", None
    if value.startswith(UPLOADS_PREFIX):
        rel = value[len(UPLOADS_PREFIX):]             # the stored value, literally (no decoding)
        return ("escape", None) if check_relpath(rel) else ("local", rel)
    low = value.strip().lower()
    if low.startswith("http://") or low.startswith("https://"):
        return "external", None
    return "unrecognised", None


def select_sql(col: Column, schema: str | None = "public") -> str:
    """SELECT of one column's non-empty values (identifiers are constants of this module; `schema`
    qualifies the table — "public" on PostgreSQL, None for a schema-less database such as SQLite)."""
    size = f'"{col.size_col}"' if col.size_col else "NULL"
    table = f'"{schema}"."{col.table}"' if schema else f'"{col.table}"'
    return (f'SELECT CAST("{col.id_col}" AS TEXT), "{col.url_col}", {size} FROM {table} '
            f'WHERE "{col.url_col}" IS NOT NULL AND "{col.url_col}" <> \'\' ORDER BY 1')


class Tally:
    """Aggregates references: per domain counts, the distinct local paths (path → expected size or
    None) and findings. Memory: O(distinct local paths)."""

    def __init__(self):
        self.domains: dict[str, dict] = {}
        self.paths: dict[str, int | None] = {}
        self.path_domain: dict[str, str] = {}
        self.findings: list[str] = []
        self.escapes = 0
        self.size_conflicts = 0

    def add(self, col: Column, row_id: str, value, size) -> None:
        d = self.domains.setdefault(col.domain, {"references": 0, "local": 0, "external": 0,
                                                 "unrecognised": 0, "escape": 0})
        d["references"] += 1
        kind, rel = classify(value)
        d[kind] += 1
        if kind == "escape":
            self.escapes += 1
            if len(self.findings) < 50:
                self.findings.append(f"{col.table}.{col.url_col} id={row_id}: path escapes the media root")
        if kind != "local":
            return
        want = int(size) if size is not None else None
        prev = self.paths.get(rel, None)
        if rel in self.paths and prev is not None and want is not None and prev != want:
            self.size_conflicts += 1
            if len(self.findings) < 50:
                self.findings.append(f"{col.table}.{col.url_col} id={row_id}: {rel} recorded with two sizes")
        if rel not in self.paths or want is not None:
            self.paths[rel] = want if want is not None else self.paths.get(rel)
        self.path_domain.setdefault(rel, col.domain)


def collect(rows_for: "callable", existing_tables: Iterable[str]) -> Tally:
    """Tally every reference: rows_for(column) yields (id, value, size) for each column whose table
    exists (a missing table is simply not part of this database's schema)."""
    t = Tally()
    have = set(existing_tables)
    for col in COLUMNS:
        if col.table not in have:
            continue
        for row_id, value, size in rows_for(col):
            t.add(col, row_id, value, size)
    return t


def against_inventory(t: Tally, inventory: dict) -> dict:
    """Backup-time consistency: every local reference of the database snapshot must be a file of the
    media archive's inventory ({rel: (size, sha)}), with the recorded size where there is one."""
    missing = [p for p in t.paths if p not in inventory]
    wrong_size = [p for p, s in t.paths.items() if p in inventory and s is not None and inventory[p][0] != s]
    return {"references": sum(d["references"] for d in t.domains.values()),
            "local_files_referenced": len(t.paths), "missing": len(missing), "size_mismatch": len(wrong_size),
            "path_escapes": t.escapes, "size_conflicts": t.size_conflicts,
            "external": sum(d["external"] for d in t.domains.values()),
            "unrecognised": sum(d["unrecognised"] for d in t.domains.values()),
            "unreferenced_archive_files": len(inventory) - (len(t.paths) - len(missing)),
            "by_domain": t.domains, "examples": (missing[:5] + wrong_size[:5])}


def _resolve(root_fd: int, rel: str):
    """Open `rel` beneath root_fd one component at a time without following any symlink; returns an
    fd of a regular file, or raises (FileNotFoundError, a symlink → OSError ELOOP / ENOTDIR, …).
    No path string is ever joined and canonicalised: containment is structural."""
    parts = rel.split("/")
    fd = root_fd
    opened = []
    try:
        for p in parts[:-1]:
            fd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            opened.append(fd)
        f = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=fd)
    finally:
        for o in opened:
            os.close(o)
    if not stat.S_ISREG(os.fstat(f).st_mode):
        os.close(f)
        raise IsADirectoryError(rel)
    return f


def check_against_root(t: Tally, media_root: str, inventory: dict | None = None) -> dict:
    """Recovery-time check: every local reference resolves to a regular file BENEATH media_root
    (opened component-wise, O_NOFOLLOW), with the database's recorded size, and — where the verified
    inventory ({rel: [size, sha256 hex]}) is given — that file's exact size and SHA-256 (streamed)."""
    root_fd = os.open(media_root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    missing, bad_size, bad_sha, not_in_inv, examples = 0, 0, 0, 0, []
    sha_checked = 0
    by_domain: dict[str, dict] = {d: {**v, "resolved": 0, "missing": 0} for d, v in t.domains.items()}
    try:
        for rel, want_size in t.paths.items():
            dom = by_domain[t.path_domain[rel]]
            try:
                fd = _resolve(root_fd, rel)
            except OSError as exc:
                missing += 1
                dom["missing"] += 1
                if len(examples) < 10:
                    examples.append(f"{rel}: {type(exc).__name__}")
                continue
            try:
                size = os.fstat(fd).st_size
                if want_size is not None and size != want_size:
                    bad_size += 1
                    if len(examples) < 10:
                        examples.append(f"{rel}: {size} bytes, the database records {want_size}")
                if inventory is not None:
                    exp = inventory.get(rel)
                    if exp is None:
                        not_in_inv += 1
                        if len(examples) < 10:
                            examples.append(f"{rel}: not in the backup's inventory")
                    else:
                        h = hashlib.sha256()
                        while True:
                            b = os.read(fd, CHUNK)
                            if not b:
                                break
                            h.update(b)
                        sha_checked += 1
                        if size != exp[0] or h.hexdigest() != exp[1]:
                            bad_sha += 1
                            if len(examples) < 10:
                                examples.append(f"{rel}: size / SHA-256 differ from the inventory")
            finally:
                os.close(fd)
            dom["resolved"] += 1
    finally:
        os.close(root_fd)
    refs = sum(d["references"] for d in t.domains.values())
    return {"references": refs, "local_files_referenced": len(t.paths), "resolved": len(t.paths) - missing,
            "missing": missing, "path_escapes": t.escapes, "size_mismatch": bad_size,
            "sha256_checked": sha_checked, "sha256_mismatch": bad_sha, "not_in_inventory": not_in_inv,
            "size_conflicts": t.size_conflicts,
            "external": sum(d["external"] for d in t.domains.values()),
            "unrecognised": sum(d["unrecognised"] for d in t.domains.values()),
            "by_domain": by_domain, "unreferenced_domains": UNREFERENCED_DOMAINS,
            "findings": t.findings + examples,
            "ok": not (missing or t.escapes or bad_size or bad_sha or not_in_inv or t.size_conflicts)}
