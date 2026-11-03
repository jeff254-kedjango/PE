"""List stored media URLs that today's rule would not accept — READ ONLY.

A client-supplied media URL is only stored if it is a relative ``/uploads/...`` path or on a
configured ``MEDIA_ORIGINS`` origin (core/media_policy.py), and the frontend only LOADS an
image from its own origin, the API origin or a configured media origin. Rows written before
that rule — by the seed scripts (Unsplash photos, remote sample videos), by hand, or through
``PATCH /auth/me`` when it accepted any string — are deliberately left untouched: nothing is
rewritten or deleted. Their images simply show the placeholder in the app.

This script reports those rows so an operator can decide what to do with them: re-upload the
media, or add its origin to MEDIA_ORIGINS / VITE_MEDIA_ORIGINS if it is genuinely ours. It
issues SELECTs only and never commits.

    PYTHONPATH=<parent of PE> python -m PE.weespas.scripts.audit_media_urls [--list]

Exit status: 0 = nothing found, 1 = at least one disallowed URL, 2 = could not run.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from typing import Iterable, NamedTuple, Optional
from urllib.parse import urlsplit

from PE.weespas.core.media_policy import media_url_problem


class Finding(NamedTuple):
    column: str      # "table.column"
    kind: str        # "image" | "video"
    row_id: str
    where: str       # the URL's origin, or a short description if it is not a URL
    problem: str


def _where(value: str) -> str:
    """Where a disallowed value points, for the report only (never used to decide anything)."""
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return "(unparsable)"
    if parts.scheme in ("http", "https") and parts.hostname:
        return f"{parts.scheme}://{parts.hostname}" + (f":{parts.port}" if parts.port else "")
    if parts.scheme:
        return f"({parts.scheme}: URL)"
    return "(protocol-relative URL)" if value.strip().startswith("//") else "(relative path outside /uploads/)"


def _columns():
    from PE.weespas.models.property import Agent, PropertyImage, PropertyVideo
    from PE.weespas.models.user import User

    return [
        ("users.avatar", "image", User.id, User.avatar),
        ("agents.agent_profile_picture", "image", Agent.id, Agent.agent_profile_picture),
        ("property_images.url", "image", PropertyImage.id, PropertyImage.url),
        ("property_images.thumbnail_url", "image", PropertyImage.id, PropertyImage.thumbnail_url),
        ("property_videos.thumbnail_url", "image", PropertyVideo.id, PropertyVideo.thumbnail_url),
        # Video sources are listed for information: the frontend's video loading is unchanged.
        ("property_videos.url", "video", PropertyVideo.id, PropertyVideo.url),
        ("property_videos.streaming_url", "video", PropertyVideo.id, PropertyVideo.streaming_url),
    ]


def audit(db, media_origins: Iterable[str] = ()) -> list[Finding]:
    """Every stored media URL the write-time rule would refuse. Runs SELECTs only."""
    origins = frozenset(media_origins)
    findings: list[Finding] = []
    for name, kind, id_col, url_col in _columns():
        for row_id, value in db.query(id_col, url_col).filter(url_col.isnot(None)).yield_per(1000):
            if value == "":
                continue
            problem = media_url_problem(value, origins)
            if problem is not None:
                findings.append(Finding(name, kind, str(row_id), _where(value), problem))
    return findings


def report(findings: list[Finding], *, list_rows: bool = False) -> str:
    if not findings:
        return "No stored media URL is outside /uploads/ or the configured MEDIA_ORIGINS."
    lines = [f"{len(findings)} stored media URL(s) would not be accepted today (nothing was changed):", ""]
    counts = Counter((f.column, f.kind, f.where) for f in findings)
    for (column, kind, where), n in sorted(counts.items()):
        lines.append(f"  {n:6d}  {column:34s} {kind:5s}  {where}")
    if list_rows:
        lines.append("")
        lines.extend(f"  {f.column}  id={f.row_id}  {f.where}  — {f.problem}" for f in findings)
    lines += [
        "",
        "Images among these show a placeholder in the app unless they are on the page's or the",
        "API's own origin. Re-upload them, or — only if the origin is genuinely ours — add it to",
        "MEDIA_ORIGINS (backends) and VITE_MEDIA_ORIGINS (frontend build).",
    ]
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="List stored media URLs today's rule would refuse (read only).")
    parser.add_argument("--list", action="store_true", help="also print every affected row id")
    args = parser.parse_args(argv)
    try:
        from PE.weespas.core.config import settings
        from PE.weespas.core.database import SessionLocal
        db = SessionLocal()
    except Exception as exc:  # configuration / connection problems
        print(f"audit_media_urls: could not start: {exc}", file=sys.stderr)
        return 2
    try:
        findings = audit(db, settings.media_origins_set)
    finally:
        db.rollback()  # nothing was written; make that explicit
        db.close()
    print(report(findings, list_rows=args.list))
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
