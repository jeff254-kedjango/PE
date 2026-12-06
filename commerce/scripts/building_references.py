"""Exchange shop → building references with the twin (M5.2 Workstream 2; services/building_identity.py).

    PYTHONPATH=<parent of PE> python -m PE.commerce.scripts.building_references export --out BUNDLE.json
    #   … the twin's worker:  python -m PE.twin.identity link-references BUNDLE.json --out RESULT.json
    PYTHONPATH=<parent of PE> python -m PE.commerce.scripts.building_references apply RESULT.json

``export`` reads every shop (SELECT only, never commits) and writes one reference per shop — its native
id, its stored point (``link``; a shop without a point is an ``unlink``) and the location state the
reference is exported for (``source_state``) — as an owner-only (0600) file. ``apply`` stores each
shop's ``wsp_id`` and outcome from the twin's result in ONE transaction and prints a JSON summary. A
shop the twin could not link stays explicitly not linked; unknown shop ids are skipped and counted; a
second apply of the same result changes nothing. Commerce never writes to the twin and never invents a
``wsp_id``.

A result is applied to the shop state it was exported for, and to nothing else. An inconsistent
document (an outcome that does not answer its action, an entry that does not name its ``source_state``,
a wrong entry count, a bad hash, another source, a dry run) is refused whole: exit 2, nothing written.
An entry for a shop whose point changed after the export is STALE: it is refused for that shop —
nothing about the shop changes — and counted in the summary (``skipped_stale``, ``skipped_stale_shop_ids``)
while the current entries apply. Such an apply is PARTIAL, not a success: the summary says ``status: partial``
and the tool exits 3 (below). Run another round for the shops' current state.

M7 (WP-C7): ``apply`` never points a shop that already has a building at ANOTHER building — a building
merge, split or retirement in the registry is REPORTED for review (the summary's ``review_required`` /
``building_changes``) and no business is ever touched. The reported changes are read and settled here:

    … building_references reviews                              # the open reviews, as JSON (read-only)
    … building_references accept REVIEW_ID --actor "<person>"  # apply ONE reported change to ONE shop

WHO MAY ACCEPT (OD-30 — Owner direction of 2026-12-05): only a reviewer the Project Owner DESIGNATED, identified
by the subject WEESPAS verified — never by ``--actor`` and never by a role (staff, admin, a Commerce Manager):

    … building_references accept REVIEW_ID --actor "<person>" --token-file TOKEN_FILE

TOKEN_FILE ('-' = standard input; never a command-line argument) holds the Commerce token Weespas issued to the
reviewer's own signed-in account (GET /api/v1/commerce/session-token). It is verified as an API request is: the
RS256 signature with the public key, expiry, the commerce scope, then the Weespas session authority (the session
must be in force now). The verified subject must have a designation in force in ``building_reviewer_designations``.
Since the post-checkpoint hardening of 2026-12-06 the DATABASE enforces it too: the session authority returns a
`building_review` assertion for the reviewer's token, the acceptance presents it, and PostgreSQL refuses a review that
becomes accepted without a verified reviewer whose designation is in force (core/rls.py REVIEW_GUARD_DDL; the
authority's review key must be registered: ops/README.md, profile commerce-review).
Nobody is designated by default: every accept is refused — and the refusal is recorded in the review's business
log (``shop_building_review_refused``) — until the Owner designates someone. ``--actor`` remains a free-text label
(recorded, not verified); the database login and the OS account remain supporting evidence (``recorded_by``).
The WP-C7 contract defines no "reject" of a review (open → accepted | superseded); there is no reject command.

The Owner's designations are written with the MIGRATION credential (the runtime and service roles cannot write
them — ops/db/privileges.py COMMERCE.migration_only), append-only, in database time:

    COMMERCE_MIGRATION_DATABASE_URL=… python -m PE.commerce.scripts.building_references designate-reviewer \
        --subject <weespas sub> --designated-by "<who decided>" --approval-reference "<where it is recorded>"
    … withdraw-reviewer --subject <weespas sub> --designated-by "…" --approval-reference "…"
    … reviewers                                                 # the designation history (read-only)

Credentials (OD-28): export / apply / reviews / accept run on the references purpose credential
(COMMERCE_REFERENCES_DATABASE_URL → commerce_references: the shops' building reference, the review queue and the
identity log — nothing else); production without it refuses (exit 2). Development: DATABASE_URL.

Exit status: 0 = done (``apply``: every entry for a shop commerce has was applied — summary ``status: complete``);
2 = refused / could not run (nothing written); 3 = ``apply`` PARTIAL — the transaction committed, but at least
one requested change was NOT applied because it is stale (summary ``status: partial``, ``not_applied_stale`` /
``skipped_stale_shop_ids``): this is not a success — run another round (export → twin → apply).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional


EXIT_DONE, EXIT_REFUSED, EXIT_PARTIAL = 0, 2, 3
TOKEN_MAX = 16_384


def _read_token(path: str) -> str:
    """The reviewer's token from a file (or standard input for '-'); never from argv (process listings show it)."""
    if path == "-":
        data = sys.stdin.read(TOKEN_MAX + 1)
    else:
        with open(path, encoding="utf-8") as f:
            data = f.read(TOKEN_MAX + 1)
    if len(data) > TOKEN_MAX:
        raise ValueError("the token file is too large")
    return data.strip()


def _migration_engine(prefix: str):
    """The migration credential, as db_migrate uses it (SET ROLE owner on every connection)."""
    import os

    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import NullPool

    from PE.commerce.core.config import settings
    from PE.ops.db import privileges as P

    model = P.COMMERCE.with_prefix(prefix) if prefix else P.COMMERCE
    url = os.environ.get("COMMERCE_MIGRATION_DATABASE_URL", "").strip()
    if not url:
        if settings.is_production():
            raise RuntimeError("COMMERCE_MIGRATION_DATABASE_URL is not set: a reviewer designation is written with "
                               "the migration credential only")
        url = settings.database_url
    role = os.environ.get("COMMERCE_MIGRATION_SET_ROLE", "").strip() or (model.owner if settings.is_production() else "")
    engine = create_engine(url, poolclass=NullPool)
    if role:
        quoted = engine.dialect.identifier_preparer.quote(role)

        @event.listens_for(engine, "connect")
        def _assume_owner(dbapi_conn, _rec):
            cur = dbapi_conn.cursor()
            cur.execute(f"SET ROLE {quoted}")
            cur.close()
            dbapi_conn.commit()
    return engine


def _designation(args) -> dict:
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from PE.commerce.models.business import DESIGNATE, WITHDRAW, BuildingReviewerDesignation
    from PE.commerce.services import building_identity as bi
    from PE.commerce.services.reviewer_authority import SUBJECT_MAX

    engine = _migration_engine(args.prefix)
    try:
        with Session(bind=engine) as db:
            if args.command == "reviewers":
                rows = db.query(BuildingReviewerDesignation).order_by(BuildingReviewerDesignation.id).all()
                return {"designations": [{"id": r.id, "subject": r.subject, "action": r.action,
                                          "designated_by": r.designated_by, "approval_reference": r.approval_reference,
                                          "recorded_by": r.recorded_by,
                                          "recorded_at": r.recorded_at.isoformat() if r.recorded_at else None,
                                          "effective_from": r.effective_from.isoformat() if r.effective_from else None}
                                         for r in rows]}
            subject = (args.subject or "").strip()
            for value, what in ((subject, "--subject"), (args.designated_by, "--designated-by"),
                                (args.approval_reference, "--approval-reference")):
                if not isinstance(value, str) or not value.strip() or len(value) > SUBJECT_MAX \
                        or not value.strip().isprintable():
                    raise bi.Refused(f"{what} is required printable text")
            login = None
            if db.get_bind().dialect.name == "postgresql":
                login = str(db.execute(text("SELECT session_user")).scalar())
            row = BuildingReviewerDesignation(
                subject=subject, action=DESIGNATE if args.command == "designate-reviewer" else WITHDRAW,
                designated_by=" ".join(args.designated_by.split()), recorded_by=login,
                approval_reference=" ".join(args.approval_reference.split()))
            db.add(row)
            db.commit()
            return {"recorded": True, "id": row.id, "subject": row.subject, "action": row.action,
                    "approval_reference": row.approval_reference}
    finally:
        engine.dispose()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m PE.commerce.scripts.building_references",
                                     description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p_export = sub.add_parser("export", help="write the reference bundle for the twin")
    p_export.add_argument("--out", required=True, type=Path, help="bundle file to write (mode 0600)")
    p_apply = sub.add_parser("apply", help="store the wsp_ids of a twin result")
    p_apply.add_argument("result", type=Path, help="the twin's pe-identity-reference-result/1 file")
    sub.add_parser("reviews", help="list the building changes that were reported for review")
    p_accept = sub.add_parser("accept", help="apply one reported building change to its shop (designated reviewer)")
    p_accept.add_argument("review_id")
    p_accept.add_argument("--actor", required=True,
                          help="a label naming the person accepting it (recorded; NOT a verified identity)")
    p_accept.add_argument("--token-file", default=None,
                          help="file holding the reviewer's own Commerce token ('-' = stdin); its Weespas-verified "
                               "subject must be a reviewer the Project Owner designated")
    for name, text_ in (("designate-reviewer", "record the Owner's designation of a reviewer (migration credential)"),
                        ("withdraw-reviewer", "record the withdrawal of a designation (migration credential)")):
        p = sub.add_parser(name, help=text_)
        p.add_argument("--subject", required=True, help="the reviewer's Weespas subject (token sub)")
        p.add_argument("--designated-by", required=True, help="who decided (the Project Owner or their delegate)")
        p.add_argument("--approval-reference", required=True, help="where the Owner's decision is recorded")
        p.add_argument("--prefix", default="", help="role-name prefix (ops/db/privileges.py with_prefix)")
    p_list = sub.add_parser("reviewers", help="the reviewer designation history (migration credential)")
    p_list.add_argument("--prefix", default="", help="role-name prefix (ops/db/privileges.py with_prefix)")
    args = parser.parse_args(argv)

    if args.command in ("designate-reviewer", "withdraw-reviewer", "reviewers"):
        from PE.commerce.services import building_identity as bi
        try:
            summary = _designation(args)
        except bi.Refused as exc:
            print(f"building_references: refused: {exc}", file=sys.stderr)
            return EXIT_REFUSED
        except Exception as exc:                  # no migration credential, the guard, a database error
            detail = getattr(exc, "orig", None) or exc
            print(f"building_references: {args.command} failed: {type(detail).__name__}: {str(detail).strip()}",
                  file=sys.stderr)
            return EXIT_REFUSED
        print(json.dumps(summary, indent=1, sort_keys=True))
        return EXIT_DONE

    from PE.commerce.services import building_identity as bi

    doc = None
    if args.command == "apply":                  # refuse a bad document before opening the database
        try:
            doc = bi.load_result(args.result)
        except bi.Refused as exc:
            print(f"building_references: refused: {exc}", file=sys.stderr)
            return 2
    reviewer = None
    if args.command == "accept":
        # Identify the operator BEFORE the database is opened for the decision: Weespas verifies who it is.
        from PE.commerce.services import reviewer_authority as ra
        try:
            reviewer = ra.verify_reviewer_token(_read_token(args.token_file)) if args.token_file else None
        except (OSError, ValueError) as exc:
            reviewer = None
            print(f"building_references: the reviewer token could not be read: {type(exc).__name__}", file=sys.stderr)
        except ra.ReviewerRefused as exc:
            reviewer = None
            print(f"building_references: reviewer not verified: {exc.reason}", file=sys.stderr)
    try:
        from PE.commerce.core import tenancy
        ctx = tenancy.purpose_session("references", operation=f"building_references {args.command}")      # OD-28: commerce_references, never the runtime role
        db = ctx.__enter__()
    except Exception as exc:  # configuration / connection problems; production without the credential
        print(f"building_references: could not start: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    try:
        if args.command == "export":
            bundle, stats = bi.export_bundle(db)
            bi.write_private(args.out, bundle)
            summary = {"exported": True, "out": str(args.out), "source_id": bundle["source_id"],
                       "source_version": bundle["source_version"], "bundle_sha256": bundle["bundle_sha256"], **stats}
        elif args.command == "reviews":
            rows = bi.open_reviews(db)
            summary = {"open_reviews": len(rows), "reviews": rows}
        elif args.command == "accept":
            summary = bi.accept_review(db, args.review_id, actor=args.actor, reviewer=reviewer)
        else:
            summary = bi.apply_result(db, doc)
    except bi.Refused as exc:
        print(f"building_references: refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except Exception as exc:  # database problems: apply_result rolled back, nothing was stored
        detail = getattr(exc, "orig", None) or exc
        print(f"building_references: {args.command} failed: {type(detail).__name__}: {str(detail).strip()}",
              file=sys.stderr)
        return EXIT_REFUSED
    finally:
        db.rollback()  # export / reviews wrote nothing; apply / accept already committed or rolled back
        ctx.__exit__(None, None, None)
    print(json.dumps(summary, indent=1, sort_keys=True))
    if args.command == "apply" and summary.get("status") == bi.STATUS_PARTIAL:
        print(f"building_references: PARTIAL: {summary['not_applied_stale']} requested change(s) were NOT applied "
              "(stale: the shop's point changed after the export) — run another round", file=sys.stderr)
        return EXIT_PARTIAL
    return EXIT_DONE


if __name__ == "__main__":
    raise SystemExit(main())
