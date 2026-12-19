"""List stored media URLs that today's rule would not accept — READ ONLY.

A client-supplied media URL is only stored if it is a relative ``/uploads/...`` path or on a
configured ``MEDIA_ORIGINS`` origin (core/media_policy.py), and the frontend only LOADS an
image from its own origin, the API origin or a configured media origin. Rows written before
that rule — through the API when ``media_urls`` / ``avatar_url`` / ``banner_url`` accepted any
string, by a seed script, or by hand — are deliberately left untouched: nothing is rewritten
or deleted. Their images simply show the placeholder in the app.

This script reports those rows so an operator can decide what to do with them: re-upload the
media, or add its origin to MEDIA_ORIGINS / VITE_MEDIA_ORIGINS if it is genuinely ours. It
issues SELECTs only and never commits.

    PYTHONPATH=<parent of PE> python -m PE.commerce.scripts.audit_media_urls [--list]

Exit status: 0 = nothing found, 1 = at least one disallowed URL, 2 = could not run.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from typing import Iterable, NamedTuple, Optional
from urllib.parse import urlsplit

from PE.commerce.core.media_policy import media_url_problem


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


def _listing_media(db):
    """(row id, url) for every entry of every listing's media_urls JSON array."""
    import json

    from PE.commerce.models.listing import Listing

    for row_id, raw in db.query(Listing.id, Listing.media_urls).filter(Listing.media_urls.isnot(None)).yield_per(1000):
        try:
            decoded = json.loads(raw)
        except (TypeError, ValueError):
            yield row_id, None
            continue
        for entry in decoded if isinstance(decoded, list) else [None]:
            yield row_id, entry


def audit(db, media_origins: Iterable[str] = ()) -> list[Finding]:
    """Every stored media URL the write-time rule would refuse. Runs SELECTs only."""
    from PE.commerce.models.seller import Shop

    origins = frozenset(media_origins)
    findings: list[Finding] = []

    def check(column: str, kind: str, row_id, value) -> None:
        if value == "":
            return
        problem = media_url_problem(value, origins)
        if problem is not None:
            where = _where(value) if isinstance(value, str) else "(not a string)"
            findings.append(Finding(column, kind, str(row_id), where, problem))

    for name, col in (("shops.avatar_url", Shop.avatar_url), ("shops.banner_url", Shop.banner_url)):
        for row_id, value in db.query(Shop.id, col).filter(col.isnot(None)).yield_per(1000):
            check(name, "image", row_id, value)
    # the storefront hero slides: a JSON array of {kind, url, alt} (an unreadable value is reported as such)
    for row_id, raw in db.query(Shop.id, Shop.hero_media).filter(Shop.hero_media.isnot(None)).yield_per(1000):
        try:
            slides = json.loads(raw)
        except (ValueError, TypeError):
            slides = None
        for slide in slides if isinstance(slides, list) else [None]:
            kind = slide.get("kind") if isinstance(slide, dict) and slide.get("kind") in ("image", "video") else "media"
            check("shops.hero_media[].url", kind, row_id, slide.get("url") if isinstance(slide, dict) else None)
    for row_id, value in _listing_media(db):
        # media_urls mixes images and the optional video; the path tells them apart.
        kind = "video" if isinstance(value, str) and "/videos/" in value.lower() else "media"
        check("listings.media_urls[]", kind, row_id, value)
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
        from PE.commerce.core.config import settings
        from PE.commerce.core.database import SessionLocal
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
