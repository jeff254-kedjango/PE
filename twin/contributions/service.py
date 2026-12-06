"""Filing, validating and registering a contributed CSV file (twin 0016).

Two steps, two credentials — the pattern of twin/identity/adjudication.py:

    submit()    files WHAT WAS RECEIVED: the declaration, who sent it and how that person was authenticated, and the
                original bytes with their SHA-256. It is all the API's contribution credential (twin_contributor) can
                do. Idempotent: the same contributor, purpose, dataset, declaration and bytes is the submission already
                on file (`replay: True`) — never a second row.
    process()   twin_worker judges ONE submission in ONE transaction: integrity (the stored bytes hash to the recorded
                value; a checksum the client declared is the same), the declaration, the file (contract.py), then
                everything that needs the registry. It records exactly one result:
                    accepted      and, in the same transaction, the dataset version with its generation, lineage and
                                  the rows of its purpose (labels or observations);
                    quarantined   records or references are not acceptable — reasons with row and column;
                    rejected      the file or the declaration is not the declared contract.
                A fault while registering rolls everything back: nothing of a failed submission exists, and no earlier
                version is touched. The fault is recorded (contribution_event 'processing_failed'); after
                MAX_ATTEMPTS the submission is quarantined instead of being tried for ever.

What registration writes (nothing new is invented — the existing generation / lineage / label / observation tables):

    both purposes        dataset_generation (source_system 'weespas_contribution', the manifest with the declaration,
                         the checksum, the validation summary and every transformation), publication_event
                         'registered' and 'activated', active_publication (the CURRENT version of the dataset),
                         processing_run + processing_input (the original file, by checksum), contribution_result,
                         contribution_dataset_version, contribution_event.
    match labels         match_label_set (reference_class `contributor_declared` — or `artificial_test_fixture` for a
                         fixture — NEVER the `independent_reference` a contributor declared: a declaration is recorded,
                         it is not a verification (twin 0017); `purpose` — calibration
                         or independent_evaluation, the column of twin 0015 that the evaluation path reads and whose
                         separation rule keeps the two apart; the role, the dataset version and the independence
                         statement in sampling_design) and match_label.
    field observations   provenance, observation, and — for a real field measurement — field_observation_detail and
                         observation_review 'submitted'. A synthetic fixture is recorded as 'simulated' (with a
                         simulation_run and no observer) under the same catalogued source.

Processing is serialised by one advisory lock: version numbers and the supersession of earlier records are decided
against a registry no other submission is changing. The calibration / evaluation separation is the database's own rule
(twin 0015); the validator asks it first, so that a contributor gets reasons with lines rather than one exception.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import time
import uuid
from typing import Optional

import psycopg2
from psycopg2.extras import execute_values

from . import contract as C

logger = logging.getLogger("twin.contributions")
SOURCE_SYSTEM = "weespas_contribution"
TOOL = "PE.twin.contributions"
MAX_ATTEMPTS = 3
_LOCK_KEY = 0x636F6E74          # "cont": one registration at a time
_SUBMISSION_COLUMNS = ("submission_uid", "contributor_subject", "contributor_role", "purpose", "dataset_key", "declaration",
                       "original_filename", "declared_content_type", "declared_sha256", "original_sha256", "original_bytes",
                       "submitted_at")
_SUBMISSION_SQL = """
    SELECT submission_uid::text, contributor_subject, contributor_role, purpose, dataset_key, declaration, original_filename,
           declared_content_type, declared_sha256, original_sha256, original_bytes, submitted_at
      FROM contribution_submission WHERE submission_uid = %s"""


class Fault(Exception):
    """Raised by tests to prove that a fault during registration leaves nothing behind."""


def _default(o):
    if isinstance(o, (dt.datetime, dt.date)):
        return o.isoformat()
    if isinstance(o, uuid.UUID):
        return str(o)
    raise TypeError(type(o).__name__)


def _json(doc) -> str:
    return json.dumps(doc, default=_default, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def subject_tag(subject: str) -> str:
    """Ten hex digits that stand for a contributor in identifiers other roles can read (a label set id, a scope)."""
    return hashlib.sha256(subject.encode("utf-8")).hexdigest()[:10]


# ---- submit (twin_contributor: INSERT on contribution_submission and contribution_original only; since twin 0022 it
#      reads nothing but the readiness records and — under row security — the verified caller's own submissions and
#      designation: no other contributor's row, no bytes, no registry table) ------------------------------------------
# Test harness only (twin/tests/conftest.py), as twin/identity/adjudication.py TEST_ASSERTION_SOURCE.
TEST_ASSERTION_SOURCE = None


class SubmissionNotAuthorised(RuntimeError):
    """The database refused the caller (twin 0021): no verified session, another account or role than the verified
    one, or an account that is not a designated data contributor."""


def submit(engine, *, contributor_subject: str, contributor_role: str, authorization_evidence: dict, declaration: dict,
           content: bytes, filename: Optional[str], content_type: str, declared_sha256: Optional[str],
           request_id: str, db_assertion: Optional[str] = None) -> dict:
    """File a submission. Returns {"submission_uid", "replay", "original_sha256"}. Nothing is validated here beyond
    what is needed to file it: the worker judges the content."""
    if not contributor_subject or not contributor_role:
        raise ValueError("a submission needs the authenticated contributor and role")
    if not isinstance(declaration, dict):
        raise ValueError("the declaration is an object")
    if len(content) > C.MAX_BYTES:
        raise ValueError(f"the file is larger than {C.MAX_BYTES} bytes")
    purpose, dataset_key = declaration.get("purpose"), declaration.get("dataset_key")
    purpose = purpose if isinstance(purpose, str) and 1 <= len(purpose) <= 80 else "(not declared)"
    dataset_key = dataset_key if isinstance(dataset_key, str) and 1 <= len(dataset_key) <= 80 else "(not declared)"
    sha, decl_sha = C.sha256_hex(content), C.declaration_sha256(declaration)
    key = C.submission_key(contributor_subject, purpose, dataset_key, decl_sha, sha)
    uid = str(uuid.uuid4())
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        try:
            if db_assertion is None and TEST_ASSERTION_SOURCE is not None:
                db_assertion = TEST_ASSERTION_SOURCE(contributor_subject, contributor_role)
            if db_assertion:
                # twin 0021: the database takes the contributor from this verified assertion, not from the row's values
                from PE.ops.db import assertions
                assertions.establish_cursor(cur, db_assertion, assertions.AUD_TWIN)
            cur.execute("""
                INSERT INTO contribution_submission (submission_uid, submission_key, contributor_subject, contributor_role,
                        authorization_evidence, purpose, dataset_key, declaration, declaration_sha256, original_filename,
                        declared_content_type, declared_sha256, original_sha256, original_bytes, request_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (submission_key) DO NOTHING RETURNING submission_uid::text""",
                        (uid, key, contributor_subject, contributor_role, _json(authorization_evidence), purpose, dataset_key,
                         _json(declaration), decl_sha, C.sanitize_filename(filename), (content_type or "")[:120],
                         None if declared_sha256 is None else declared_sha256[:128], sha, len(content), request_id[:64]))
            if cur.fetchone() is None:
                # The replay lookup. twin 0022: this credential reads contribution_submission under row security — only
                # the rows of the verified session of THIS transaction. The key is derived from the contributor, so the
                # row on file is the caller's own; one that is not visible is not theirs to learn about (fail closed).
                cur.execute("SELECT submission_uid::text FROM contribution_submission WHERE submission_key = %s", (key,))
                on_file = cur.fetchone()
                raw.rollback()
                if on_file is None:
                    raise SubmissionNotAuthorised("the submission on file under this key is not the verified caller's")
                return {"submission_uid": on_file[0], "replay": True, "original_sha256": sha}
            # no RETURNING and no ON CONFLICT: this credential cannot read the table it writes the bytes into
            cur.execute("INSERT INTO contribution_original (submission_uid, content, sha256) VALUES (%s, %s, %s)",
                        (uid, psycopg2.Binary(content), sha))
            raw.commit()
            return {"submission_uid": uid, "replay": False, "original_sha256": sha}
        except psycopg2.Error as exc:
            raw.rollback()
            if exc.pgcode in ("42501", "28000"):
                msg = (exc.diag.message_primary if getattr(exc, "diag", None) else None) or str(exc)
                raise SubmissionNotAuthorised(msg) from None
            raise
        except BaseException:
            raw.rollback()
            raise
    finally:
        raw.close()


# ---- process (twin_worker) -------------------------------------------------------------------------------------------
def _event(cur, uid: str, event: str, **detail) -> None:
    cur.execute("INSERT INTO contribution_event (submission_uid, event, detail) VALUES (%s, %s, %s)", (uid, event, _json(detail)))


def _result(cur, uid: str) -> Optional[dict]:
    cur.execute("SELECT status, processed_at FROM contribution_result WHERE submission_uid = %s", (uid,))
    row = cur.fetchone()
    return None if row is None else {"submission_uid": uid, "status": row[0], "processed_at": row[1], "already_processed": True}


def _record(cur, uid: str, reasons: C.Reasons, report: dict) -> dict:
    status = reasons.status if reasons else "accepted"
    by_code: dict = {}
    for r in reasons.items:
        by_code[r["code"]] = by_code.get(r["code"], 0) + 1
    report = {**report, "validator_version": C.VALIDATOR_VERSION, "reasons_total": reasons.total,
              "reasons_reported": len(reasons.items), "reasons_by_code_reported": by_code}
    cur.execute("INSERT INTO contribution_result (submission_uid, status, reasons, report, validator_version) "
                "VALUES (%s, %s, %s, %s, %s)", (uid, status, _json(reasons.items), _json(report), C.VALIDATOR_VERSION))
    if status != "accepted":
        _event(cur, uid, status, reasons_total=reasons.total, codes=sorted(by_code),
               consequence="nothing was registered; no operational table was written")
    return {"submission_uid": uid, "status": status, "reasons_total": reasons.total}


def process(engine, submission_uid: str, *, now: Optional[dt.datetime] = None, fault=None) -> dict:
    """Judge one submission and record the result. `fault` (tests only) is called just before the registration would
    commit."""
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        try:
            out = _process(cur, submission_uid, now or dt.datetime.now(dt.timezone.utc), fault)
            raw.commit()
            return out
        except Exception as exc:              # noqa: BLE001 — whatever it was, nothing of this submission may stay
            raw.rollback()
            logger.error("twin.contributions.processing_failed submission_uid=%s kind=%s", submission_uid, type(exc).__name__)
            return _failed(raw, submission_uid, exc)
    finally:
        raw.close()


def _failed(raw, uid: str, exc: Exception) -> dict:
    """The registration was rolled back. Say so durably; give up (quarantine) after MAX_ATTEMPTS."""
    cur = raw.cursor()
    try:
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_KEY,))
        done = _result(cur, uid)
        if done is not None:
            raw.rollback()
            return done
        cur.execute("SELECT count(*) FROM contribution_event WHERE submission_uid = %s AND event = 'processing_failed'", (uid,))
        attempt = cur.fetchone()[0] + 1
        _event(cur, uid, "processing_failed", attempt=attempt, error=type(exc).__name__,
               consequence="the registration was rolled back: nothing of this submission was written")
        out = {"submission_uid": uid, "status": "error", "error": type(exc).__name__, "attempt": attempt}
        if attempt >= MAX_ATTEMPTS:
            reasons = C.Reasons()
            reasons.add("processing_failure", f"The submission could not be processed after {attempt} attempts "
                                              f"({type(exc).__name__}); nothing was registered. Contact the platform team.")
            out = {**_record(cur, uid, reasons, {"processing_attempts": attempt}), "attempt": attempt}
        raw.commit()
        return out
    except BaseException:
        raw.rollback()
        raise


def _process(cur, uid: str, now: dt.datetime, fault) -> dict:
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_KEY,))
    done = _result(cur, uid)
    if done is not None:
        return done
    cur.execute(_SUBMISSION_SQL, (uid,))
    row = cur.fetchone()
    if row is None:
        raise LookupError("no such submission")
    s = dict(zip(_SUBMISSION_COLUMNS, row))
    reasons, report = C.Reasons(), {"purpose": s["purpose"], "dataset_key": s["dataset_key"]}

    # 1. integrity: the bytes on file are the bytes that were received, and the ones the client says it sent
    cur.execute("SELECT content, sha256 FROM contribution_original WHERE submission_uid = %s", (uid,))
    orig = cur.fetchone()
    content = None if orig is None else bytes(orig[0])
    if content is None:
        reasons.add("original_missing", "The original file was not stored with the submission", file_level=True)
    elif C.sha256_hex(content) != s["original_sha256"] or len(content) != s["original_bytes"]:
        reasons.add("integrity_failure", "The stored file does not match the checksum recorded when it was received",
                    file_level=True)
    else:
        declared = s["declared_sha256"]
        if declared is None:
            report["checksum"] = {"sha256": s["original_sha256"], "client_checksum": "not declared"}
        elif not C._HEX64.fullmatch(declared.strip().lower()):
            reasons.add("declared_checksum_malformed", "The declared checksum is not a SHA-256 (64 hexadecimal digits)",
                        column="Content-SHA256", file_level=True)
        elif declared.strip().lower() != s["original_sha256"]:
            reasons.add("checksum_mismatch", "The file received is not the file the declared SHA-256 describes: it was "
                                             "changed or cut on the way. Nothing was read from it.",
                        column="Content-SHA256", file_level=True)
        else:
            report["checksum"] = {"sha256": s["original_sha256"], "client_checksum": "verified"}
    if not reasons:
        _event(cur, uid, "integrity_verified", sha256=s["original_sha256"], bytes=s["original_bytes"],
               client_checksum=report["checksum"]["client_checksum"])

    # 2. the declaration, then the file as the declared contract
    declaration = C.check_declaration(s["declaration"], reasons, today=now.date())
    records, parsed = [], None
    if declaration is not None and not reasons:
        report["schema_id"] = C.SCHEMA_IDS[declaration["purpose"]]
        parsed = C.read_csv(content, declaration["purpose"], reasons)
        if parsed is not None:
            check = C.check_label_rows if declaration["purpose"] == C.MATCH_LABELS else C.check_observation_rows
            records = check(parsed, declaration, reasons, now=now)
            report["file"] = parsed.report
    elif declaration is None and content is not None:
        report["file"] = {"parsed": False, "why": "the declaration is not usable, so the file was not read"}

    # 3. everything that needs the registry
    context: dict = {}
    if not reasons:
        check_db = _check_labels if declaration["purpose"] == C.MATCH_LABELS else _check_observations
        context = check_db(cur, s, declaration, records, reasons)
    if reasons:
        return _record(cur, uid, reasons, report)

    # 4. accepted: one immutable dataset version, registered and made available — all or nothing
    report["records"] = len(records)
    out = _record(cur, uid, reasons, report)
    version = _register(cur, s, declaration, records, parsed, context, report, now)
    if fault is not None:
        fault()
    return {**out, **version}


# ---- registry checks -------------------------------------------------------------------------------------------------
def _check_labels(cur, s: dict, declaration: dict, records: list, reasons: C.Reasons) -> dict:
    rid = declaration["processing_run_id"]
    cur.execute("""SELECT r.run_no, r.evidence_class,
                          EXISTS (SELECT 1 FROM m4_import i WHERE i.run_no = r.run_no AND i.import_kind = 'evidence_load'
                                     AND i.completed_at IS NOT NULL)
                     FROM m4_run r WHERE r.processing_run_id = %s""", (rid,))
    run = cur.fetchone()
    if run is None:
        reasons.add("unknown_processing_run", f"No imported M4 run is called {rid}", column="declaration.processing_run_id")
        return {}
    run_no, evidence_class, complete = run
    if not complete:
        reasons.add("run_not_usable", f"The import of run {rid} is not complete: its footprints cannot be referred to yet",
                    column="declaration.processing_run_id")
        return {}
    if (evidence_class == "artificial_test_fixture") != (declaration["reference_class"] == "artificial_test_fixture"):
        reasons.add("reference_class_mismatch",
                    f"Run {rid} is {evidence_class}: an artificial run takes artificial_test_fixture labels only, and real "
                    "evidence never takes them", column="declaration.reference_class")
    a = [r["a_footprint_id"] for r in records]
    b = [r["b_footprint_id"] for r in records]
    cur.execute("""SELECT x.fid FROM unnest(%s::text[]) AS x(fid)
                    WHERE NOT EXISTS (SELECT 1 FROM m4_footprint_key k WHERE k.run_no = %s AND k.footprint_id = x.fid)""",
                (sorted(set(a) | set(b)), run_no))
    unknown = {r[0] for r in cur.fetchall()}
    for r in records:
        for column in ("a_footprint_id", "b_footprint_id"):
            if r[column] in unknown:
                # the column of the FILE: a pair is stored with a < b, which may not be the order it was written in
                written = column if not r["swapped"] else ("b_footprint_id" if column == "a_footprint_id" else "a_footprint_id")
                reasons.add("unknown_footprint", f"{written} {C.safe_echo(r[column], 60)} is not a footprint of run {rid}",
                            row=r["line"], column=written)
    # the pair M4 evaluated, when there is one (in either order), and the county the label is counted in
    cur.execute("""SELECT x.a, x.b, p.pair_id, p.county_key
                     FROM unnest(%s::text[], %s::text[]) AS x(a, b)
                     JOIN m4_match_pair p ON p.run_no = %s
                      AND ((p.a_footprint_id = x.a AND p.b_footprint_id = x.b) OR (p.a_footprint_id = x.b AND p.b_footprint_id = x.a))""",
                (a, b, run_no))
    pairs = {(r[0], r[1]): (r[2], r[3]) for r in cur.fetchall()}
    cur.execute("SELECT footprint_id, county_key FROM m4_source_footprint WHERE run_no = %s AND footprint_id = ANY(%s)",
                (run_no, sorted(set(a))))
    county_of = dict(cur.fetchall())
    for r in records:
        if r["a_footprint_id"] in unknown or r["b_footprint_id"] in unknown:
            continue
        pair_id, county = pairs.get((r["a_footprint_id"], r["b_footprint_id"]), (None, county_of.get(r["a_footprint_id"])))
        if r["pair_id"] is not None and r["pair_id"] != pair_id:
            reasons.add("pair_mismatch", f"pair_id {C.safe_echo(r['pair_id'], 60)} is not the pair M4 evaluated for these two "
                                         "footprints" + ("" if pair_id else " (M4 evaluated none: leave pair_id empty)"),
                        row=r["line"], column="pair_id")
        if r["county_key"] is not None and r["county_key"] != county:
            reasons.add("county_mismatch", f"county_key {C.safe_echo(r['county_key'], 40)} is not the county of this pair "
                                           f"in run {rid} ({county})", row=r["line"], column="county_key")
        r["pair_id"], r["county_key"] = pair_id, county
    # Calibration and independent evaluation never share a pair. The rule is the database's (twin 0015:
    # trg_match_label_separation — any label set that declares a purpose, of any run, whoever wrote it, whatever its
    # version); it is asked here first so that the contributor gets every such pair with its line, not one exception.
    cur.execute("""SELECT DISTINCT ON (x.a, x.b) x.a, x.b, twin_match_label_set_purpose(l.label_set_id)
                     FROM unnest(%s::text[], %s::text[]) AS x(a, b)
                     JOIN match_label l ON l.a_footprint_id = x.a AND l.b_footprint_id = x.b
                    WHERE twin_match_label_set_purpose(l.label_set_id) <> %s""",
                (a, b, C.LABEL_SET_PURPOSE[declaration["label_role"]]))
    held = {(r[0], r[1]): r[2] for r in cur.fetchall()}
    for r in records:
        other = held.get((r["a_footprint_id"], r["b_footprint_id"]))
        if other:
            reasons.add("role_leak", f"This pair is already labelled in a set declared for {other.replace('_', ' ')}: a pair "
                                     "is used to calibrate or to evaluate, never both", row=r["line"], column="a_footprint_id")
    return {"run_no": run_no, "run_evidence_class": evidence_class}


def _check_observations(cur, s: dict, declaration: dict, records: list, reasons: C.Reasons) -> dict:
    epsg = C.parse_crs(declaration["crs"])
    origin = "field_observation" if declaration["evidence_class"] == "real_world" else "simulated"
    context = {"origin": origin, "epsg": epsg, "transformations": []}
    if epsg == 4326:
        lonlat = {r["line"]: (r["x"], r["y"]) for r in records}
    else:
        cur.execute("SAVEPOINT crs")
        try:
            cur.execute("""SELECT t.i, ST_X(t.g), ST_Y(t.g)
                             FROM (SELECT u.i, ST_Transform(ST_SetSRID(ST_MakePoint(u.x, u.y), %s), 4326) AS g
                                     FROM unnest(%s::int[], %s::float8[], %s::float8[]) AS u(i, x, y)) t""",
                        (epsg, [r["line"] for r in records], [r["x"] for r in records], [r["y"] for r in records]))
            lonlat = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
            cur.execute("RELEASE SAVEPOINT crs")
        except psycopg2.Error:
            cur.execute("ROLLBACK TO SAVEPOINT crs")
            reasons.add("crs_transformation_failed", f"The coordinates could not be transformed from EPSG:{epsg} to EPSG:4326",
                        column="x")
            return context
        cur.execute("SELECT postgis_proj_version()")
        context["transformations"].append({
            "what": "coordinates_transformed", "from": f"EPSG:{epsg}", "to": "EPSG:4326", "records": len(records),
            "method": "PostGIS ST_Transform", "proj": cur.fetchone()[0],
            "applies_to": "registered geometry (storage CRS, ADR-0002); the coordinates as submitted stay in the original file"})
    west, south, east, north = C.KENYA_BBOX
    for r in records:
        lon, lat = lonlat[r["line"]]
        r["lon"], r["lat"] = lon, lat
        if not (west <= lon <= east and south <= lat <= north):
            reasons.add("outside_supported_extent",
                        f"({C.safe_echo(r['x'], 20)}, {C.safe_echo(r['y'], 20)}) in EPSG:{epsg} lies outside the extent the twin "
                        f"works in (longitude {west:g} … {east:g}, latitude {south:g} … {north:g}); check the CRS and the "
                        "order of x and y", row=r["line"], column="x")
    wanted = sorted({r["wsp_id"] for r in records if r["wsp_id"]})
    assets = {}
    if wanted:
        cur.execute("SELECT wsp_id, asset_uid::text FROM asset WHERE wsp_id = ANY(%s) AND kind = 'building' AND status = 'active'",
                    (wanted,))
        assets = dict(cur.fetchall())
    for r in records:
        r["asset_uid"] = assets.get(r["wsp_id"]) if r["wsp_id"] else None
        if r["wsp_id"] and r["asset_uid"] is None:
            # one answer for an unknown identifier, an ended identity and a record that is not a building
            reasons.add("wsp_id_not_usable", "wsp_id does not name an active building identity", row=r["line"], column="wsp_id")
    # a later version corrects earlier records of the SAME origin; a fixture never supersedes a measurement
    cur.execute("""SELECT DISTINCT p.origin_class::text FROM contribution_dataset_version v
                     JOIN provenance p ON p.provenance_uid = v.provenance_uid
                    WHERE v.contributor_subject = %s AND v.purpose = %s AND v.dataset_key = %s""",
                (s["contributor_subject"], s["purpose"], s["dataset_key"]))
    earlier = {r[0] for r in cur.fetchall()}
    if earlier - {origin}:
        reasons.add("evidence_class_changed", f"Earlier versions of {s['dataset_key']} are {', '.join(sorted(earlier))}: a "
                                              "dataset keeps its evidence class; use another dataset_key",
                    column="declaration.evidence_class")
    return context


# ---- registration ----------------------------------------------------------------------------------------------------
def _register(cur, s: dict, declaration: dict, records: list, parsed: C.Parsed, context: dict, report: dict,
              now: dt.datetime) -> dict:
    uid, purpose, key, subject = s["submission_uid"], declaration["purpose"], declaration["dataset_key"], s["contributor_subject"]
    labels = purpose == C.MATCH_LABELS
    cur.execute("""SELECT version_uid::text, version FROM contribution_dataset_version
                    WHERE contributor_subject = %s AND purpose = %s AND dataset_key = %s ORDER BY version DESC LIMIT 1""",
                (subject, purpose, key))
    prev = cur.fetchone()
    version, version_uid = (prev[1] + 1 if prev else 1), str(uuid.uuid4())
    scope = f"contribution:{purpose}:{subject_tag(subject)}:{key}"
    transformations = list(parsed.report["transformations"]) + list(context.get("transformations", []))
    synthetic = declaration["evidence_class"] == "synthetic_fixture"
    origin = "simulated" if synthetic else ("external_reference" if labels else "field_observation")
    manifest = {"schema_id": C.SCHEMA_IDS[purpose], "purpose": purpose, "dataset_key": key, "version": version,
                "version_uid": version_uid, "supersedes_version_uid": prev[0] if prev else None, "submission_uid": uid,
                "contributor": {"subject": subject, "role": s["contributor_role"]}, "declaration": declaration,
                "original": {"sha256": s["original_sha256"], "bytes": s["original_bytes"], "filename": s["original_filename"],
                             "stored_in": "contribution_original (verbatim)"},
                "validation": {"validator_version": C.VALIDATOR_VERSION, "status": "accepted", "records": len(records),
                               "checksum": report.get("checksum")},
                "transformations": transformations,
                "evidence": "SYNTHETIC engineering fixture — not a measurement and not ground truth" if synthetic
                            else "as declared by the contributor; unreviewed"}
    cur.execute("""INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256, manifest_schema_version,
                       created_at, producer, origin_summary, manifest)
                   VALUES (%s, %s, %s, 1, %s, %s, %s::data_origin[], %s) RETURNING generation_uid::text""",
                (SOURCE_SYSTEM, f"{purpose}:{uid}", C.sha256_hex(_json(manifest).encode("utf-8")), s["submitted_at"],
                 _json({"tool": TOOL, "validator_version": C.VALIDATOR_VERSION, "contributor_subject": subject}),
                 [origin], _json(manifest)))
    gen = cur.fetchone()[0]
    cur.execute("INSERT INTO publication_event (generation_uid, source_system, scope, action, reason) VALUES (%s, %s, 'generation', "
                "'registered', %s)", (gen, SOURCE_SYSTEM, f"accepted contribution {uid}: {key} v{version}, sha256 {s['original_sha256']}"))
    run_kind = "ingest" if labels else ("simulation" if synthetic else "field_collection")
    cur.execute("""INSERT INTO processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, parameters)
                   VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING run_uid::text""",
                (gen, scope, run_kind, TOOL, C.VALIDATOR_VERSION, C.SCHEMA_IDS[purpose],
                 _json({"dataset_key": key, "version": version, "records": len(records), "transformations": transformations})))
    run = cur.fetchone()[0]
    cur.execute("INSERT INTO processing_input (run_uid, input_path, sha256, bytes, role) VALUES (%s, %s, %s, %s, 'contributor_original')",
                (run, f"contribution_original/{uid}", s["original_sha256"], s["original_bytes"]))

    if labels:
        provenance_uid, role = None, declaration["label_role"]
        label_set_id = f"contrib.{key}.v{version}.{subject_tag(subject)}"
        # purpose: what the evaluation path (twin.identity.evaluation; twin 0015) reads to tell a calibration set from
        # an independent-evaluation set — and what its separation rule keeps apart
        cur.execute("""INSERT INTO match_label_set (label_set_id, run_no, reference_class, description, sampling_design, purpose)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (label_set_id, context["run_no"], C.STORED_REFERENCE_CLASS[declaration["reference_class"]],
                     f"{declaration['title']} — contributed dataset {key} v{version} ({role})",
                     _json({"declared": declaration.get("sampling_design", {}), "label_role": role,
                            "labelling_method": declaration["source"]["method"],
                            "declared_reference_class": declaration["reference_class"],
                            "independence_statement": declaration.get("independence_statement"),
                            "independence": "declared by the contributor; not verified and not approved (ADR-0014 ADC-11; D-3)",
                            "reference_authority": C.REFERENCE_AUTHORITY[C.STORED_REFERENCE_CLASS[declaration["reference_class"]]],
                            "contribution": {"version_uid": version_uid, "submission_uid": uid, "generation_uid": gen,
                                             "original_sha256": s["original_sha256"], "schema_id": C.SCHEMA_IDS[purpose]}}),
                     C.LABEL_SET_PURPOSE[role]))
    else:
        label_set_id, role = None, None
        provenance_uid = _provenance(cur, s, declaration, records, context, gen, run, scope, synthetic, version)
    cur.execute("""INSERT INTO contribution_dataset_version (version_uid, submission_uid, contributor_subject, purpose, schema_id,
                       dataset_key, version, supersedes_version_uid, original_sha256, generation_uid, provenance_uid, label_set_id,
                       label_role, records, transformations)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (version_uid, uid, subject, purpose, C.SCHEMA_IDS[purpose], key, version, prev[0] if prev else None,
                 s["original_sha256"], gen, provenance_uid, label_set_id, role, len(records), _json(transformations)))
    if labels:
        execute_values(cur, """INSERT INTO match_label (label_set_id, run_no, a_footprint_id, b_footprint_id, pair_id, county_key,
                                   label, labelled_by, evidence_ref, labelled_at) VALUES %s""",
                       [(label_set_id, context["run_no"], r["a_footprint_id"], r["b_footprint_id"], r["pair_id"], r["county_key"],
                         r["label"], r["labelled_by"], r["evidence_ref"], r["labelled_at"]) for r in records], page_size=1000)
        downstream = {"workflow": "matching evaluation and calibration (twin.identity.evaluation; measure.match_quality)",
                      "label_set_id": label_set_id, "label_role": role, "label_set_purpose": C.LABEL_SET_PURPOSE[role],
                      "declared_reference_class": declaration["reference_class"],
                      "reference_class": C.STORED_REFERENCE_CLASS[declaration["reference_class"]],
                      "reference_authority": C.REFERENCE_AUTHORITY[C.STORED_REFERENCE_CLASS[declaration["reference_class"]]],
                      "reference_authority_note": C.REFERENCE_AUTHORITY_NOTE,
                      "view": "v_contribution_label_set"}
    else:
        _observations(cur, s, declaration, records, context, provenance_uid, version_uid, synthetic)
        downstream = {"workflow": "field observations and reference measurements (observation; v_observation_evidence)",
                      "provenance_uid": provenance_uid, "origin_class": context["origin"]}
    cur.execute("INSERT INTO publication_event (generation_uid, source_system, scope, action, reason) VALUES (%s, %s, %s, 'activated', "
                "%s) RETURNING event_uid::text", (gen, SOURCE_SYSTEM, scope, f"{key} v{version} is the current version"))
    cur.execute("""INSERT INTO active_publication (source_system, scope, generation_uid, event_uid, activated_at)
                   VALUES (%s, %s, %s, %s, clock_timestamp())
                   ON CONFLICT (source_system, scope) DO UPDATE
                      SET generation_uid = EXCLUDED.generation_uid, event_uid = EXCLUDED.event_uid,
                          activated_at = EXCLUDED.activated_at""", (SOURCE_SYSTEM, scope, gen, cur.fetchone()[0]))
    _event(cur, uid, "accepted", records=len(records), validator_version=C.VALIDATOR_VERSION)
    _event(cur, uid, "registered", version_uid=version_uid, version=version, supersedes_version_uid=prev[0] if prev else None,
           generation_uid=gen, original_sha256=s["original_sha256"], transformations=transformations)
    _event(cur, uid, "made_available", **downstream)
    return {"version_uid": version_uid, "version": version, "generation_uid": gen, "label_set_id": label_set_id,
            "provenance_uid": provenance_uid, "records": len(records)}


def _provenance(cur, s: dict, declaration: dict, records: list, context: dict, gen: str, run: str, scope: str,
                synthetic: bool, version: int) -> str:
    source = declaration["source"]
    if synthetic:
        cur.execute("""INSERT INTO simulation_run (run_uid, generator, generator_version, random_seed, seed_derivation, scenario,
                           parameters, crs, units, missing_metadata)
                       VALUES (%s, %s, NULL, NULL, NULL, %s, %s, %s, %s, '{generator_version,random_seed,seed_derivation}')""",
                    (run, source["name"], declaration["title"], _json({"method": source["method"]}), declaration["crs"],
                     _json({q: sorted({r["unit"] for r in records if r["quantity"] == q}) for q in {r["quantity"] for r in records}})))
    limitations = (["SYNTHETIC engineering fixture: not a field measurement, not an InSAR measurement, not ground truth"]
                   if synthetic else
                   ["contributed by an authorised contributor and validated for structure only: unreviewed, never "
                    "automatically authoritative", "contributor credential: " + (declaration.get("credential_ref") or "not recorded")])
    cur.execute("""INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification,
                       source_ref, run_uid, run_kind, method, limitations, observed_range, crs, quality, review_state, access_class)
                   VALUES (%s, %s, 'field_observations', %s, %s::data_origin[], %s, %s, %s, %s, %s, %s, %s,
                           daterange(%s::date, (%s::date + 1), '[)'), 'EPSG:4326', %s, 'unreviewed', 'professional')
                   RETURNING provenance_uid::text""",
                (gen, scope, context["origin"], [context["origin"]],
                 # the catalogue's source of field observations; a fixture stands in for it and says so in its origin
                 "field.weespas_personnel",
                 "SYNTHETIC engineering fixture (simulated)" if synthetic else "field measurement as declared by the contributor",
                 (source.get("reference") or source["name"])[:500], run, "simulation" if synthetic else "field_collection",
                 source["method"], limitations, declaration["collected_from"], declaration["collected_to"],
                 _json({"declared_crs": declaration["crs"], "licence_declared": source["licence"], "organisation": source["organisation"],
                        "dataset_version": version, "transformations": context["transformations"]})))
    return cur.fetchone()[0]


def _observations(cur, s: dict, declaration: dict, records: list, context: dict, provenance_uid: str, version_uid: str,
                  synthetic: bool) -> None:
    key, subject = declaration["dataset_key"], s["contributor_subject"]
    # the latest record of each record_id in the earlier versions: this version's record supersedes it
    cur.execute("""SELECT o.source_record_key, o.observation_uid::text
                     FROM contribution_dataset_version v JOIN observation o ON o.provenance_uid = v.provenance_uid
                    WHERE v.contributor_subject = %s AND v.purpose = %s AND v.dataset_key = %s
                      AND NOT EXISTS (SELECT 1 FROM observation n WHERE n.supersedes_observation_uid = o.observation_uid)""",
                (subject, C.FIELD_OBSERVATIONS, key))
    earlier = dict(cur.fetchall())
    rows = []
    for r in records:
        r["observation_uid"] = str(uuid.uuid4())
        rows.append((r["observation_uid"], provenance_uid, context["origin"], r["record_id"],
                     f"contribution:{subject_tag(subject)}:{key}:{r['record_id']}", r["asset_uid"], r["quantity"], r["value"],
                     r["value_text"], r["unit"], r["uncertainty"], r["uncertainty_kind"], r["observed_at"], r["lon"], r["lat"],
                     r["position_accuracy_m"], r["position_accuracy_basis"], r["method"], earlier.get(r["record_id"])))
    execute_values(cur, """INSERT INTO observation (observation_uid, provenance_uid, origin_class, source_record_key, subject_ref,
                               asset_uid, quantity, value, value_text, unit, uncertainty, uncertainty_kind, observed_at, geom,
                               position_accuracy_m, position_accuracy_basis, method, supersedes_observation_uid) VALUES %s""",
                   rows, template="(%s, %s, %s::data_origin, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                                  "ST_SetSRID(ST_MakePoint(%s, %s), 4326), %s, %s, %s, %s)", page_size=1000)
    if not synthetic:
        credential = declaration.get("credential_ref")
        details = []
        for r in records:
            optional = {"credential_ref": credential, "equipment": r["equipment"], "equipment_serial": r["equipment_serial"],
                        "calibration_ref": r["calibration_ref"], "calibration_date": r["calibration_date"]}
            details.append((r["observation_uid"], subject, s["contributor_role"], credential, r["equipment"], r["equipment_serial"],
                            r["calibration_ref"], r["calibration_date"], r["method"],
                            _json([{"contribution_version_uid": version_uid, "original_sha256": s["original_sha256"], "line": r["line"]}]),
                            sorted(k for k, v in optional.items() if v is None)))
        execute_values(cur, """INSERT INTO field_observation_detail (observation_uid, observer_subject, observer_role, credential_ref,
                                   equipment, equipment_serial, calibration_ref, calibration_date, measurement_method, evidence,
                                   missing_metadata) VALUES %s""", details, page_size=1000)
    execute_values(cur, "INSERT INTO observation_review (observation_uid, state, decided_by, reason) VALUES %s",
                   [(r["observation_uid"], "submitted", TOOL, f"registered from contribution version {version_uid}; not reviewed")
                    for r in records], page_size=1000)


# ---- the worker loop (the pattern of adjudication.serve) -------------------------------------------------------------
def pending(conn, limit: int = 20) -> list[str]:
    """Submissions without a result, oldest first."""
    cur = conn.connection.cursor()
    cur.execute("""SELECT s.submission_uid::text FROM contribution_submission s
                    WHERE NOT EXISTS (SELECT 1 FROM contribution_result r WHERE r.submission_uid = s.submission_uid)
                    ORDER BY s.submitted_at, s.submission_uid LIMIT %s""", (limit,))
    return [r[0] for r in cur.fetchall()]


def process_pending(engine, *, limit: int = 20) -> list[dict]:
    with engine.connect() as conn:
        todo = pending(conn, limit)
        conn.rollback()
    out = []
    for uid in todo:
        try:
            out.append(process(engine, uid))
        except Exception as exc:              # noqa: BLE001 — the database is away: it stays pending, the others are tried
            logger.error("twin.contributions.worker_failed submission_uid=%s kind=%s", uid, type(exc).__name__)
            out.append({"submission_uid": uid, "status": "error", "error": type(exc).__name__})
    return out


def serve(engine, *, poll_s: float = 0.5, stop=None, log=None) -> None:
    """Process submissions as they arrive, until `stop()` is true. The worker side of the contribution path."""
    while not (stop and stop()):
        try:
            results = process_pending(engine)
        except Exception as exc:              # noqa: BLE001 — wait, do not die
            logger.error("twin.contributions.worker_pass_failed kind=%s", type(exc).__name__)
            results = []
        for res in results:
            if log:
                log(f"contribution {res['submission_uid']}: {res['status']}")
        time.sleep(poll_s)


def original(engine, submission_uid: str) -> Optional[dict]:
    """The original bytes of a submission, verified against the recorded checksum (twin_worker / backup only)."""
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        cur.execute("""SELECT o.content, s.original_sha256, s.original_filename FROM contribution_original o
                         JOIN contribution_submission s USING (submission_uid) WHERE o.submission_uid = %s""", (submission_uid,))
        row = cur.fetchone()
        raw.rollback()
    finally:
        raw.close()
    if row is None:
        return None
    content = bytes(row[0])
    return {"content": content, "sha256": row[1], "filename": row[2], "verified": C.sha256_hex(content) == row[1]}


# ---- reading (any role with SELECT; the API filters by the caller) ---------------------------------------------------
_VIEW = ("submission_uid", "purpose", "dataset_key", "original_filename", "original_sha256", "original_bytes", "submitted_at",
         "status", "reasons", "report", "validator_version", "processed_at", "version_uid", "version", "supersedes_version_uid",
         "schema_id", "generation_uid", "provenance_uid", "label_set_id", "label_role", "records", "transformations",
         "registered_at", "is_current")
_ONE_SQL = """
    SELECT submission_uid::text, purpose, dataset_key, original_filename, original_sha256, original_bytes, submitted_at, status,
           reasons, report, validator_version, processed_at, version_uid::text, version, supersedes_version_uid::text, schema_id,
           generation_uid::text, provenance_uid::text, label_set_id, label_role, records, transformations, registered_at, is_current
      FROM v_contribution_submission WHERE contributor_subject = %s AND submission_uid = %s"""
_LIST_SQL = """
    SELECT submission_uid::text, purpose, dataset_key, original_filename, original_sha256, original_bytes, submitted_at, status,
           reasons, report, validator_version, processed_at, version_uid::text, version, supersedes_version_uid::text, schema_id,
           generation_uid::text, provenance_uid::text, label_set_id, label_role, records, transformations, registered_at, is_current
      FROM v_contribution_submission WHERE contributor_subject = %s
     ORDER BY submitted_at DESC, submission_uid LIMIT %s"""


def _shape(row) -> dict:
    v = dict(zip(_VIEW, row))
    out = {"submission_uid": v["submission_uid"], "status": v["status"], "purpose": v["purpose"], "dataset_key": v["dataset_key"],
           "original": {"filename": v["original_filename"], "sha256": v["original_sha256"], "bytes": v["original_bytes"]},
           "submitted_at": v["submitted_at"], "processed_at": v["processed_at"], "validator_version": v["validator_version"],
           "reasons": v["reasons"] or [], "report": v["report"], "dataset_version": None}
    if v["version_uid"]:
        out["dataset_version"] = {
            "version_uid": v["version_uid"], "version": v["version"], "supersedes_version_uid": v["supersedes_version_uid"],
            "is_current": v["is_current"], "schema_id": v["schema_id"], "records": v["records"], "registered_at": v["registered_at"],
            "generation_uid": v["generation_uid"], "transformations": v["transformations"],
            "available_to": ({"workflow": "matching evaluation and calibration", "label_set_id": v["label_set_id"],
                              "label_role": v["label_role"], "reference_authority_note": C.REFERENCE_AUTHORITY_NOTE}
                             if v["label_set_id"] else
                             {"workflow": "field observations and reference measurements", "provenance_uid": v["provenance_uid"]})}
    return out


def submission(cur, submission_uid: str, *, subject: str) -> Optional[dict]:
    """A submission of `subject` with its result and history — None when it is not theirs (or does not exist)."""
    cur.execute(_ONE_SQL, (subject, submission_uid))
    row = cur.fetchone()
    if row is None:
        return None
    out = _shape(row)
    cur.execute("SELECT event, detail, at FROM contribution_event WHERE submission_uid = %s ORDER BY event_seq", (submission_uid,))
    out["events"] = [{"event": "submitted", "at": out["submitted_at"], "detail": {"sha256": out["original"]["sha256"]}}] + [
        {"event": e, "detail": d, "at": at} for e, d, at in cur.fetchall()]
    return out


def submissions(cur, *, subject: str, limit: int) -> list[dict]:
    cur.execute(_LIST_SQL, (subject, limit))
    return [_shape(r) for r in cur.fetchall()]


_LABEL_SET = ("label_set_id", "label_role", "purpose", "reference_class", "processing_run_id", "run_evidence_class", "contributor_subject",
              "dataset_key", "version", "version_uid", "supersedes_version_uid", "schema_id", "original_sha256", "generation_uid",
              "external_generation_id", "manifest_sha256", "contains_simulated", "records", "registered_at", "is_current",
              "declared_reference_class", "reference_authority")


def label_sets(cur, *, role: Optional[str] = None, current_only: bool = True, limit: int = 200) -> list[dict]:
    """The label sets accepted contributions registered — what the matching evaluation (role 'evaluation') and a
    calibration (role 'calibration') may read, each with its dataset version, contributor, checksum and lineage."""
    cur.execute("""
        SELECT label_set_id, label_role, purpose, reference_class, processing_run_id, run_evidence_class, contributor_subject, dataset_key,
               version, version_uid::text, supersedes_version_uid::text, schema_id, original_sha256, generation_uid::text,
               external_generation_id, manifest_sha256, contains_simulated, records, registered_at, is_current,
               declared_reference_class, reference_authority
          FROM v_contribution_label_set
         WHERE (%(role)s::text IS NULL OR label_role = %(role)s) AND (NOT %(current)s OR is_current)
         ORDER BY registered_at, label_set_id LIMIT %(limit)s""", {"role": role, "current": current_only, "limit": limit})
    return [dict(zip(_LABEL_SET, r)) for r in cur.fetchall()]
