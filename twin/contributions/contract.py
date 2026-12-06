"""The M7 CSV contract: what a contributed file and its declaration must be — checked here WITHOUT a database.

Everything in this module is a pure function of the declaration and the bytes. What needs the registry (does the
footprint exist in the run, does the point lie where the twin works, is the pair already in a label set of the other
role) is checked by service.py, in the transaction that would register the dataset.

Two outcomes that are not acceptance, kept apart on purpose:

    rejected      the declaration or the file cannot be read as the declared contract at all (not UTF-8, not CSV, a
                  missing or unknown column, a checksum that does not match, an unknown purpose). Reason level FILE.
    quarantined   the file reads as the contract and at least one record is not acceptable (a value, a unit, a
                  coordinate, a duplicate, a reference). Reason level RECORD. Nothing from it is registered — a file is
                  accepted whole or not at all; rows are never dropped, repaired or guessed.

A reason is {"code", "message", "row", "column"}: `code` is stable and machine-readable, `message` is for a person,
`row` is the line of the file (the header is line 1) or null for the file / declaration, `column` is the column or
the declaration field. A value of the file that is quoted in a message goes through `safe_echo` first: cut, control
characters removed, and prefixed with an apostrophe when a spreadsheet would read it as a formula.

The limits below are ENGINEERING bounds of this slice (they keep one submission inside one request and one
transaction); they are not product limits and no acceptance threshold is derived from them.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import math
import re
from dataclasses import dataclass, field
from typing import Optional

from PE.twin.identity import keys as K

VALIDATOR_VERSION = "pe-contribution-validator/1"
MAX_BYTES = 5 * 1024 * 1024          # the original file (twin 0016 enforces the same bound on the stored bytes)
MAX_ROWS = 50_000                    # data rows of one file
# … and of one LABEL file: every label takes a transaction-scoped advisory lock in the separation rule of twin 0015
# (trg_match_label_separation), and one registration is one transaction — PostgreSQL's default lock table holds
# 6 400 locks (max_locks_per_transaction 64 × max_connections 100).
MAX_LABEL_ROWS = 5_000
MAX_CELL_CHARS = 1_000               # characters of one cell
MAX_REASONS = 200                    # reasons kept per submission (the total is always reported)
MAX_DECLARATION_CHARS = 6_000        # the declaration, as JSON (it travels base64url-encoded in one request header)

MATCH_LABELS = "match_reference_labels"
FIELD_OBSERVATIONS = "field_observations"
SCHEMA_IDS = {MATCH_LABELS: "weespas.contribution.match-labels.csv/1",
              FIELD_OBSERVATIONS: "weespas.contribution.field-observations.csv/1"}
LABEL_ROLES = ("calibration", "evaluation")
# What a role is called where the evaluation path reads it: match_label_set.purpose (twin 0015).
LABEL_SET_PURPOSE = {"calibration": "calibration", "evaluation": "independent_evaluation"}
# match_label.label (twin 0007). `partial` and `cannot_tell` of the ground-truth plan have no column there yet: a
# file that carries them is quarantined, never coerced into one of these.
LABELS = ("same", "different", "split", "merge", "not_a_building")
# What a contributor may DECLARE about a label set. `independent_reference` is a claim: it is recorded with the
# submission and never, by itself, makes the labels an independent reference. What is STORED on the label set is
# STORED_REFERENCE_CLASS — `contributor_declared` for real evidence (twin 0017): unverified, not approved, not
# real-world accuracy evidence, not a basis for promoting a matcher configuration. Nothing in this slice verifies a
# declaration (D-3 is deferred; ADC-11).
REFERENCE_CLASSES = ("independent_reference", "artificial_test_fixture")
STORED_REFERENCE_CLASS = {"independent_reference": "contributor_declared", "artificial_test_fixture": "artificial_test_fixture"}
REFERENCE_AUTHORITY = {"contributor_declared": "contributor_declared_unverified", "artificial_test_fixture": "synthetic_fixture"}
REFERENCE_AUTHORITY_NOTE = ("independence is the contributor's declaration: not verified, not approved; the labels are not "
                            "real-world accuracy evidence and cannot support the promotion of a matcher configuration")
EVIDENCE_CLASSES = ("real_world", "synthetic_fixture")
# ADR-0002: storage is EPSG:4326; partner data arrives in WGS 84 / UTM 37S or 36S and in Arc 1960 (4210 / 21037).
# EPSG:3857 is a display CRS and is not accepted for measurements.
ACCEPTED_EPSG = (4326, 4210, 32736, 32737, 21037)
GEOGRAPHIC_EPSG = (4326, 4210)
# The extent the twin works in — the Kenya bounding box of the inventory checks (twin/inventory/reports.py:
# centroid_outside_kenya_bbox): west, south, east, north in EPSG:4326.
KENYA_BBOX = (33.0, -5.0, 42.0, 5.0)
UNITS = ("mm", "cm", "m", "mm/yr", "deg", "1")       # "1": dimensionless / categorical (04 §6)
UNCERTAINTY_KINDS = ("1sigma", "2sigma", "range")

LABEL_COLUMNS = {"required": ("a_footprint_id", "b_footprint_id", "label", "labelled_by", "labelled_at", "evidence_ref"),
                 "optional": ("pair_id", "county_key")}
OBSERVATION_COLUMNS = {"required": ("record_id", "quantity", "unit", "observed_at", "x", "y", "method"),
                       "optional": ("value", "value_text", "uncertainty", "uncertainty_kind", "position_accuracy_m",
                                    "position_accuracy_basis", "wsp_id", "equipment", "equipment_serial",
                                    "calibration_ref", "calibration_date")}
COLUMNS = {MATCH_LABELS: LABEL_COLUMNS, FIELD_OBSERVATIONS: OBSERVATION_COLUMNS}

_DATASET_KEY = re.compile(r"^[a-z][a-z0-9_.-]{2,63}\Z")
_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:+-]{0,79}\Z")             # a record identifier of a contributed file
# A footprint or pair identifier is the SOURCE's (osm:way/15, a plus code, a hash): any printable text of one line that
# is not a formula. Whether it names a footprint is decided by the registry, not by its spelling.
_REFERENCE = re.compile(r"^[^\s=+\-@][^\x00-\x1f\x7f]{0,299}\Z")
_PSEUDONYM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")          # a labeller: an identifier, never a name
_QUANTITY = re.compile(r"^[a-z][a-z0-9_]{0,62}\Z")                       # observation.quantity (twin 0002)
_COUNTY = re.compile(r"^[a-z][a-z0-9_]{0,39}\Z")
_HEX64 = re.compile(r"^[0-9a-f]{64}\Z")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
# What a file that is not text starts with: zip (xlsx, ods, docx), PDF, PNG, GIF, JPEG, ELF, PE, gzip, OLE2 (xls),
# Parquet, SQLite.
_BINARY_MAGIC = (b"PK\x03\x04", b"%PDF", b"\x89PNG", b"GIF8", b"\xff\xd8\xff", b"\x7fELF", b"MZ", b"\x1f\x8b",
                 b"\xd0\xcf\x11\xe0", b"PAR1", b"SQLite format 3")
_COMMON = {"purpose", "schema_id", "dataset_key", "title", "evidence_class", "source", "collected_from", "collected_to",
           "notes"}
_DECLARATION_FIELDS = {
    MATCH_LABELS: _COMMON | {"processing_run_id", "label_role", "reference_class", "independence_statement",
                             "sampling_design"},
    FIELD_OBSERVATIONS: _COMMON | {"crs", "credential_ref"}}
_SOURCE_FIELDS = {"name", "organisation", "method", "licence", "reference"}


def safe_echo(value, limit: int = 80) -> str:
    """A value of the file as it may appear in a message or a report: bounded, on one line, and never a formula."""
    text = "".join(ch if ch.isprintable() else "\ufffd" for ch in str(value))[:limit]
    return "'" + text if text.startswith(_FORMULA_START) else text


def sanitize_filename(name: Optional[str]) -> str:
    """A display name for the original file. The last path component only, no character that means anything to a
    file system or a shell; it is never used to read or write a file."""
    base = re.split(r"[\\/]", name or "")[-1]
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base).lstrip("._-")[:120]
    return base or "contribution.csv"


def canonical(doc) -> str:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def declaration_sha256(declaration: dict) -> str:
    return sha256_hex(canonical(declaration).encode("utf-8"))


def submission_key(subject: str, purpose: str, dataset_key: str, declaration_hash: str, content_hash: str) -> str:
    """The identity of a submission. The same contributor sending the same bytes with the same declaration for the
    same purpose and dataset is the SAME submission; anything else is another one. Length-prefixed: no two different
    tuples can spell the same string."""
    parts = (subject, purpose, dataset_key, declaration_hash, content_hash)
    return sha256_hex("|".join(f"{len(p)}:{p}" for p in parts).encode("utf-8"))


@dataclass
class Reasons:
    level: str = "record"                      # the worst level seen: "file" (rejected) or "record" (quarantined)
    items: list = field(default_factory=list)
    total: int = 0

    def add(self, code: str, message: str, *, row: Optional[int] = None, column: Optional[str] = None,
            file_level: bool = False) -> None:
        self.total += 1
        if file_level:
            self.level = "file"
        if len(self.items) < MAX_REASONS:
            self.items.append({"code": code, "message": message, "row": row, "column": column})

    def __bool__(self) -> bool:
        return self.total > 0

    @property
    def status(self) -> str:
        return "rejected" if self.level == "file" else "quarantined"


def _text(value, lo: int, hi: int) -> bool:
    return isinstance(value, str) and lo <= len(value.strip()) and len(value) <= hi and not _has_control(value)


def _has_control(value: str) -> bool:
    return any(ord(ch) < 32 and ch not in "\t\n\r" or ord(ch) == 127 for ch in value)


def _date(value) -> Optional[dt.date]:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def parse_crs(value) -> Optional[int]:
    """EPSG:<code> of an accepted CRS, or None. The spelling is exact — `EPSG:` and the code as listed: a pattern of
    digits read with int() also took the digits of other scripts ("EPSG:٤٣٢٦") and a padded code ("EPSG:04326")."""
    if not isinstance(value, str):
        return None
    return next((code for code in ACCEPTED_EPSG if value == f"EPSG:{code}"), None)


def check_declaration(declaration, reasons: Reasons, *, today: Optional[dt.date] = None) -> Optional[dict]:
    """The declaration, checked. Every problem is a FILE-level reason (the submission is rejected). Returns the
    declaration when it is usable, else None."""
    today = today or dt.datetime.now(dt.timezone.utc).date()
    before = reasons.total

    def bad(code: str, message: str, column: str) -> None:
        reasons.add(code, message, column=f"declaration.{column}", file_level=True)

    if not isinstance(declaration, dict):
        reasons.add("invalid_declaration", "The declaration is a JSON object", column="declaration", file_level=True)
        return None
    purpose = declaration.get("purpose")
    if not isinstance(purpose, str) or purpose not in SCHEMA_IDS:
        bad("unknown_purpose", f"purpose is one of {', '.join(SCHEMA_IDS)}", "purpose")
        return None
    if declaration.get("schema_id") != SCHEMA_IDS[purpose]:
        bad("schema_mismatch", f"schema_id for {purpose} is {SCHEMA_IDS[purpose]}", "schema_id")
    for extra in sorted(set(declaration) - _DECLARATION_FIELDS[purpose]):
        bad("unknown_declaration_field", f"{safe_echo(extra, 40)} is not a field of this declaration", safe_echo(extra, 40))
    if not (isinstance(declaration.get("dataset_key"), str) and _DATASET_KEY.fullmatch(declaration["dataset_key"])):
        bad("invalid_dataset_key", "dataset_key is 3 to 64 characters: a lower-case letter, then letters, digits, . _ -",
            "dataset_key")
    if not _text(declaration.get("title"), 3, 200):
        bad("invalid_title", "title is 3 to 200 characters", "title")
    if declaration.get("evidence_class") not in EVIDENCE_CLASSES:
        bad("invalid_evidence_class", f"evidence_class is one of {', '.join(EVIDENCE_CLASSES)}", "evidence_class")
    if "notes" in declaration and not _text(declaration["notes"], 0, 1000):
        bad("invalid_notes", "notes is text of at most 1000 characters", "notes")
    source = declaration.get("source")
    if not isinstance(source, dict):
        bad("missing_source", "source is an object: name, organisation, method, licence (and optionally reference)", "source")
    else:
        for extra in sorted(set(source) - _SOURCE_FIELDS):
            bad("unknown_declaration_field", f"{safe_echo(extra, 40)} is not a field of source", f"source.{safe_echo(extra, 40)}")
        for key in ("name", "organisation", "method", "licence"):
            if not _text(source.get(key), 2, 300):
                bad("missing_provenance", f"source.{key} is required (2 to 300 characters): where the data comes from, "
                                          "who holds it, how it was produced and under which licence", f"source.{key}")
        if "reference" in source and not _text(source["reference"], 0, 300):
            bad("invalid_source_reference", "source.reference is text of at most 300 characters", "source.reference")
    lo, hi = _date(declaration.get("collected_from")), _date(declaration.get("collected_to"))
    if lo is None or hi is None:
        bad("invalid_collection_period", "collected_from and collected_to are dates (YYYY-MM-DD)", "collected_from")
    elif lo > hi:
        bad("invalid_collection_period", "collected_from is not after collected_to", "collected_from")
    elif hi > today:
        bad("collection_period_in_future", "collected_to is not in the future", "collected_to")

    if purpose == MATCH_LABELS:
        rid = declaration.get("processing_run_id")
        if not (isinstance(rid, str) and K.PROCESSING_RUN_ID_RE.fullmatch(rid)):
            bad("invalid_processing_run_id", "processing_run_id names the imported M4 run whose footprints are labelled "
                                             "(m4run-<16 hex>)", "processing_run_id")
        if declaration.get("label_role") not in LABEL_ROLES:
            bad("invalid_label_role", f"label_role is one of {', '.join(LABEL_ROLES)}: a label set is used to calibrate "
                                      "or to evaluate, never both", "label_role")
        ref = declaration.get("reference_class")
        if ref not in REFERENCE_CLASSES:
            bad("invalid_reference_class", f"reference_class is one of {', '.join(REFERENCE_CLASSES)}", "reference_class")
        elif (ref == "artificial_test_fixture") != (declaration.get("evidence_class") == "synthetic_fixture"):
            bad("evidence_class_mismatch", "an artificial_test_fixture label set is a synthetic_fixture, and only that",
                "reference_class")
        elif ref == "independent_reference" and not _text(declaration.get("independence_statement"), 3, 1000):
            bad("missing_independence_statement", "an independent_reference says how the labels were made without sight of "
                                                  "the matcher's or M4's decision (independence_statement)",
                "independence_statement")
        if "independence_statement" in declaration and not _text(declaration["independence_statement"], 0, 1000):
            bad("invalid_independence_statement", "independence_statement is text of at most 1000 characters",
                "independence_statement")
        design = declaration.get("sampling_design", {})
        if not isinstance(design, dict) or len(canonical(design)) > 2000:
            bad("invalid_sampling_design", "sampling_design is an object of at most 2000 characters", "sampling_design")
    else:
        if parse_crs(declaration.get("crs")) is None:
            bad("unsupported_crs", "crs is one of " + ", ".join(f"EPSG:{c}" for c in ACCEPTED_EPSG)
                + " — the CRS the x and y columns are in", "crs")
        if "credential_ref" in declaration and not _text(declaration["credential_ref"], 1, 200):
            bad("invalid_credential_ref", "credential_ref is text of 1 to 200 characters", "credential_ref")
    return declaration if reasons.total == before else None


@dataclass
class Parsed:
    header: list
    rows: list                      # [(line number, {column: stripped text or None})]
    report: dict


def read_csv(content: bytes, purpose: str, reasons: Reasons) -> Optional[Parsed]:
    """The file as rows of the purpose's columns — or None with FILE-level reasons. The bytes are never changed: what
    is normalised for reading (a byte-order mark, the case and surrounding blanks of header names, surrounding blanks
    of a cell) is listed in report['transformations'] and applies to the parsed copy only."""
    def reject(code: str, message: str, row: Optional[int] = None, column: Optional[str] = None) -> None:
        reasons.add(code, message, row=row, column=column, file_level=True)

    spec = COLUMNS[purpose]
    max_rows = MAX_LABEL_ROWS if purpose == MATCH_LABELS else MAX_ROWS
    report = {"bytes": len(content), "encoding": "utf-8", "transformations": [], "blank_lines_ignored": 0, "rows": 0}
    if not content.strip():
        return reject("empty_file", "The file is empty")
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        return reject("not_utf8", "The file is UTF-16; save it as UTF-8")
    if content.startswith(_BINARY_MAGIC) or b"\x00" in content:
        return reject("not_csv", "The content is not text: a CSV file encoded as UTF-8 is expected (not a spreadsheet, "
                                 "an archive or a binary file)")
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        return reject("not_utf8", f"The file is not valid UTF-8 (byte offset {exc.start})")
    if text.startswith("\ufeff"):
        text = text[1:]
        report["byte_order_mark"] = True
        report["transformations"].append({"what": "utf8_byte_order_mark_ignored", "applies_to": "parsed copy"})
    if any(_has_control(line) for line in text.splitlines()):
        return reject("not_csv", "The file contains control characters")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=",", quotechar='"', strict=True)
    try:
        raw_header = next(reader)
    except (StopIteration, csv.Error):
        return reject("missing_header", "The first line is the header: the column names, separated by commas", row=1)
    header = [h.strip().lower() for h in raw_header]
    if header != raw_header:
        report["transformations"].append({"what": "header_names_trimmed_and_lower_cased", "applies_to": "parsed copy"})
    seen = set()
    for name in header:
        if not name:
            reject("empty_column_name", "A column has no name", row=1)
        elif name in seen:
            reject("duplicate_column", f"Column {safe_echo(name, 40)} appears more than once", row=1, column=safe_echo(name, 40))
        elif name not in spec["required"] and name not in spec["optional"]:
            reject("unknown_column", f"Column {safe_echo(name, 40)} is not part of {SCHEMA_IDS[purpose]} (a semicolon- or "
                                     "tab-separated file reads as one unknown column)", row=1, column=safe_echo(name, 40))
        seen.add(name)
    for name in spec["required"]:
        if name not in seen:
            reject("missing_column", f"Required column {name} is missing", row=1, column=name)
    if reasons.level == "file":
        return None
    rows, trimmed = [], False
    try:
        for cells in reader:
            line = reader.line_num
            if not cells or all(not c.strip() for c in cells):
                report["blank_lines_ignored"] += 1
                continue
            if len(rows) >= max_rows:
                return reject("too_many_rows", f"The file has more than {max_rows} data rows; split it into several datasets")
            if len(cells) != len(header):
                reject("wrong_field_count", f"Line {line} has {len(cells)} fields; the header has {len(header)}", row=line)
                continue
            if any(len(c) > MAX_CELL_CHARS for c in cells):
                reject("cell_too_long", f"A cell of line {line} is longer than {MAX_CELL_CHARS} characters", row=line)
                continue
            trimmed = trimmed or any(c != c.strip() for c in cells)
            rows.append((line, {h: (c.strip() or None) for h, c in zip(header, cells)}))
    except csv.Error as exc:
        return reject("csv_syntax", f"The file is not well-formed CSV near line {reader.line_num}: {safe_echo(exc)}",
                      row=reader.line_num)
    if reasons.level == "file":
        return None
    if not rows:
        return reject("no_records", "The file has a header and no data row")
    if trimmed:
        report["transformations"].append({"what": "surrounding_blanks_of_cells_ignored", "applies_to": "parsed copy"})
    report["rows"], report["columns"] = len(rows), header
    return Parsed(header, rows, report)


def _timestamp(value: str) -> tuple[Optional[dt.datetime], Optional[str]]:
    try:
        ts = dt.datetime.fromisoformat(value)
    except ValueError:
        return None, "invalid_timestamp"
    if "T" not in value.upper() and " " not in value:
        return None, "invalid_timestamp"                  # a bare date is not an instant
    if ts.tzinfo is None:
        return None, "timestamp_without_timezone"
    return ts, None


def _number(value: str) -> Optional[float]:
    # [0-9], not \d: \d matches the digits of every script and float() reads them ("١٢", "１２.５") — a plain decimal is ASCII
    if not re.fullmatch(r"[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?", value):
        return None                                        # no NaN, no Infinity, no thousands separator, no decimal comma
    out = float(value)
    return out if math.isfinite(out) else None


def _free_text(value: Optional[str], hi: int) -> Optional[str]:
    """Why a free-text cell cannot be stored (None: it can)."""
    if value is None:
        return "missing_value"
    if len(value) > hi:
        return "value_too_long"
    if value.startswith(_FORMULA_START):
        return "formula_like_value"
    return None


_MESSAGES = {
    "missing_value": "a value is required",
    "value_too_long": "the value is too long",
    "formula_like_value": "text does not start with = + - or @ (a spreadsheet would run it as a formula)",
    "invalid_timestamp": "an ISO-8601 date and time with a UTC offset is expected (2026-11-30T09:15:00+03:00)",
    "timestamp_without_timezone": "the time has no UTC offset (write 2026-11-30T09:15:00+03:00 or …Z)",
    "timestamp_in_future": "the time is in the future",
    "outside_collection_period": "the time is outside the declared collection period (collected_from … collected_to)",
}


def _period(declaration: dict) -> tuple[dt.date, dt.date]:
    return dt.date.fromisoformat(declaration["collected_from"]), dt.date.fromisoformat(declaration["collected_to"])


def _when(value: Optional[str], column: str, line: int, declaration: dict, reasons: Reasons, now: dt.datetime):
    if value is None:
        reasons.add("missing_value", f"{column}: {_MESSAGES['missing_value']}", row=line, column=column)
        return None
    ts, problem = _timestamp(value)
    if ts is not None:
        lo, hi = _period(declaration)
        if ts > now + dt.timedelta(minutes=5):
            problem = "timestamp_in_future"
        elif not lo <= ts.date() <= hi:                 # the date as written, in the offset the file states
            problem = "outside_collection_period"
    if problem:
        reasons.add(problem, f"{column} {safe_echo(value, 40)}: {_MESSAGES[problem]}", row=line, column=column)
        return None
    return ts.astimezone(dt.timezone.utc)


def check_label_rows(parsed: Parsed, declaration: dict, reasons: Reasons, *, now: Optional[dt.datetime] = None) -> list[dict]:
    """The rows of a match-label file as records of match_label. A pair is stored with a_footprint_id <
    b_footprint_id (the table's rule): a row that names it the other way round is the same pair, and the swap is
    reported. One label per pair: a pair that appears twice is a reason, whatever its two labels say."""
    now = now or dt.datetime.now(dt.timezone.utc)
    out, seen, swapped = [], {}, 0
    for line, row in parsed.rows:
        before = reasons.total

        def bad(code: str, column: str, message: Optional[str] = None) -> None:
            reasons.add(code, message or f"{column}: {_MESSAGES.get(code, code)}", row=line, column=column)

        ids = {}
        for column in ("a_footprint_id", "b_footprint_id"):
            value = row[column]
            if value is None:
                bad("missing_value", column)
            elif not _REFERENCE.fullmatch(value):
                bad("invalid_footprint_id", column, f"{column} {safe_echo(value, 40)} is not a footprint identifier")
            else:
                ids[column] = value
        label = row["label"]
        if label is None:
            bad("missing_value", "label")
        elif label not in LABELS:
            bad("invalid_label", "label", f"label {safe_echo(label, 40)} is not one of {', '.join(LABELS)} "
                                          "(a pair that cannot be told is left out, never coerced)")
        who = row["labelled_by"]
        if who is None:
            bad("missing_value", "labelled_by")
        elif not _PSEUDONYM.fullmatch(who):
            bad("invalid_labeller", "labelled_by", "labelled_by is a labeller identifier (letters, digits, . _ : -; at most "
                                                   "64) — never a name, an e-mail address or a phone number")
        when = _when(row["labelled_at"], "labelled_at", line, declaration, reasons, now)
        problem = _free_text(row["evidence_ref"], 300)
        if problem:
            bad(problem, "evidence_ref")
        pair_id, county = row.get("pair_id"), row.get("county_key")
        if pair_id is not None and not _REFERENCE.fullmatch(pair_id):
            bad("invalid_pair_id", "pair_id", f"pair_id {safe_echo(pair_id, 40)} is not a pair identifier")
        if county is not None and not _COUNTY.fullmatch(county):
            bad("invalid_county_key", "county_key", f"county_key {safe_echo(county, 40)} is not a county key")
        if len(ids) == 2:
            a, b = ids["a_footprint_id"], ids["b_footprint_id"]
            if a == b:
                bad("same_footprint", "b_footprint_id", "a pair names two different footprints")
            else:
                if a > b:
                    a, b, swapped = b, a, swapped + 1
                    ids["swapped"] = True
                if (a, b) in seen:
                    bad("duplicate_pair", "a_footprint_id", f"the pair of line {line} is already labelled on line {seen[(a, b)]}: "
                                                            "one adjudicated label per pair")
                else:
                    seen[(a, b)] = line
                ids = {"a_footprint_id": a, "b_footprint_id": b, "swapped": bool(ids.get("swapped"))}
        if reasons.total == before:
            out.append({"line": line, **ids, "label": label, "labelled_by": who, "labelled_at": when,
                        "evidence_ref": row["evidence_ref"], "pair_id": pair_id, "county_key": county})
    if swapped:
        parsed.report["transformations"].append({"what": "pair_order_normalised_to_a_less_than_b", "records": swapped,
                                                 "applies_to": "registered labels (match_label requires a < b)"})
    return out


def check_observation_rows(parsed: Parsed, declaration: dict, reasons: Reasons, *,
                           now: Optional[dt.datetime] = None) -> list[dict]:
    """The rows of a field-observation file as records of `observation` (+ `field_observation_detail`). Coordinates
    are checked here for being numbers inside the range of the declared CRS; whether they lie where the twin works is
    checked after the transformation to EPSG:4326, by the database."""
    now = now or dt.datetime.now(dt.timezone.utc)
    epsg = parse_crs(declaration["crs"])
    out, seen = [], {}
    for line, row in parsed.rows:
        before = reasons.total

        def bad(code: str, column: str, message: Optional[str] = None) -> None:
            reasons.add(code, message or f"{column}: {_MESSAGES.get(code, code)}", row=line, column=column)

        rec = {"line": line}
        rid = row["record_id"]
        if rid is None:
            bad("missing_value", "record_id")
        elif not _TOKEN.fullmatch(rid):
            bad("invalid_record_id", "record_id", "record_id is 1 to 80 characters: letters, digits, . _ : + -")
        elif rid in seen:
            bad("duplicate_record", "record_id", f"record_id {safe_echo(rid, 40)} is already used on line {seen[rid]}")
        else:
            seen[rid] = line
        rec["record_id"] = rid
        quantity = row["quantity"]
        if quantity is None:
            bad("missing_value", "quantity")
        elif not _QUANTITY.fullmatch(quantity):
            bad("invalid_quantity", "quantity", "quantity is a lower-case name: a letter, then letters, digits and _")
        rec["quantity"] = quantity
        unit = row["unit"]
        if unit is None:
            bad("missing_value", "unit")
        elif unit not in UNITS:
            bad("unsupported_unit", "unit", f"unit {safe_echo(unit, 20)} is not one of {', '.join(UNITS)} "
                                            "(values are stored in the unit given, never converted)")
        rec["unit"] = unit
        value, value_text = row.get("value"), row.get("value_text")
        rec["value"], rec["value_text"] = None, value_text
        if value is None and value_text is None:
            bad("missing_value", "value", "value or value_text is required")
        if value is not None:
            rec["value"] = _number(value)
            if rec["value"] is None:
                bad("invalid_number", "value", f"value {safe_echo(value, 40)} is not a finite decimal number")
        if value_text is not None:
            problem = _free_text(value_text, 300)
            if problem:
                bad(problem, "value_text")
            if value is None and unit is not None and unit != "1":
                bad("unit_without_number", "unit", "a value given as text only has the unit 1 (dimensionless)")
        rec["observed_at"] = _when(row["observed_at"], "observed_at", line, declaration, reasons, now)
        xy = {}
        for column in ("x", "y"):
            raw = row[column]
            if raw is None:
                bad("missing_value", column)
                continue
            number = _number(raw)
            if number is None:
                bad("invalid_coordinate", column, f"{column} {safe_echo(raw, 40)} is not a finite decimal number")
            else:
                xy[column] = number
        if len(xy) == 2:
            x, y = xy["x"], xy["y"]
            if epsg in GEOGRAPHIC_EPSG:
                ok = -180 <= x <= 180 and -90 <= y <= 90
                hint = "x is the longitude (-180 … 180) and y the latitude (-90 … 90), in degrees"
            else:
                ok = 0 < x < 1_000_000 and 0 <= y <= 10_000_000
                hint = "x is the easting (0 … 1 000 000 m) and y the northing (0 … 10 000 000 m)"
            if not ok:
                bad("coordinate_out_of_range", "x", f"({safe_echo(row['x'], 20)}, {safe_echo(row['y'], 20)}) is outside EPSG:{epsg}: {hint}")
        rec["x"], rec["y"] = xy.get("x"), xy.get("y")
        problem = _free_text(row["method"], 300)
        if problem:
            bad(problem, "method")
        rec["method"] = row["method"]
        unc, kind = row.get("uncertainty"), row.get("uncertainty_kind")
        rec["uncertainty"], rec["uncertainty_kind"] = None, "unknown"
        if (unc is None) != (kind is None):
            bad("incomplete_uncertainty", "uncertainty", "uncertainty and uncertainty_kind are given together, or neither "
                                                         "(neither: the uncertainty is recorded as unknown)")
        elif unc is not None:
            number = _number(unc)
            if number is None or number < 0:
                bad("invalid_number", "uncertainty", f"uncertainty {safe_echo(unc, 40)} is not a non-negative number")
            if kind not in UNCERTAINTY_KINDS:
                bad("invalid_uncertainty_kind", "uncertainty_kind", f"uncertainty_kind is one of {', '.join(UNCERTAINTY_KINDS)}")
            rec["uncertainty"], rec["uncertainty_kind"] = number, kind
        acc, basis = row.get("position_accuracy_m"), row.get("position_accuracy_basis")
        rec["position_accuracy_m"], rec["position_accuracy_basis"] = None, "not_assessed"
        if (acc is None) != (basis is None):
            bad("incomplete_position_accuracy", "position_accuracy_m", "position_accuracy_m and position_accuracy_basis are "
                                                                       "given together, or neither (neither: not assessed)")
        elif acc is not None:
            number = _number(acc)
            if number is None or number < 0:
                bad("invalid_number", "position_accuracy_m", f"position_accuracy_m {safe_echo(acc, 40)} is not a non-negative number")
            problem = _free_text(basis, 200)
            if problem or basis == "not_assessed":
                bad(problem or "invalid_position_accuracy_basis", "position_accuracy_basis",
                    "position_accuracy_basis says how the accuracy is known")
            rec["position_accuracy_m"], rec["position_accuracy_basis"] = number, basis
        wsp = row.get("wsp_id")
        if wsp is not None and not K.WSP_ID_RE.fullmatch(wsp):
            bad("invalid_wsp_id", "wsp_id", "wsp_id is a permanent identifier (wsp:<kind>:<ULID>)")
        rec["wsp_id"] = wsp
        for column in ("equipment", "equipment_serial", "calibration_ref"):
            value = row.get(column)
            if value is not None and _free_text(value, 200):
                bad(_free_text(value, 200), column)
            rec[column] = value
        cal = row.get("calibration_date")
        rec["calibration_date"] = None
        if cal is not None:
            rec["calibration_date"] = _date(cal)
            if rec["calibration_date"] is None:
                bad("invalid_date", "calibration_date", "calibration_date is a date (YYYY-MM-DD)")
        if reasons.total == before:
            out.append(rec)
    return out


def describe() -> dict:
    """The contract, for a contributor (GET /v1/contributions/contract) and for the documentation."""
    return {
        "validator_version": VALIDATOR_VERSION,
        "format": {"media_type": "text/csv", "encoding": "UTF-8 (a byte-order mark is accepted)", "delimiter": ",",
                   "quote": '"', "header": "first line; names are compared trimmed and lower-cased; every column must be "
                                           "known and none may repeat",
                   "missing_value": "an empty cell; NA, null, NaN and similar words are values, and are not numbers"},
        "limits": {"max_bytes": MAX_BYTES, "max_rows": MAX_ROWS, "max_label_rows": MAX_LABEL_ROWS, "max_cell_characters": MAX_CELL_CHARS,
                   "max_reasons_reported": MAX_REASONS, "status": "engineering bounds of the M7 slice"},
        "declaration": {"common": sorted(_COMMON), "source": sorted(_SOURCE_FIELDS),
                        "evidence_class": list(EVIDENCE_CLASSES)},
        "purposes": {
            MATCH_LABELS: {
                "schema_id": SCHEMA_IDS[MATCH_LABELS], "columns": LABEL_COLUMNS,
                "declaration": sorted(_DECLARATION_FIELDS[MATCH_LABELS] - _COMMON),
                "labels": list(LABELS), "label_roles": list(LABEL_ROLES), "reference_classes": list(REFERENCE_CLASSES),
                "reference_class_is": "a DECLARATION. It is stored as " + ", ".join(f"{k} → {v}" for k, v in
                                                                                   STORED_REFERENCE_CLASS.items())
                                      + "; " + REFERENCE_AUTHORITY_NOTE,
                "label_set_purpose": LABEL_SET_PURPOSE,
                "downstream": "match_label_set (purpose) / match_label → twin.identity.evaluation (evaluate, calibrate) and "
                              "twin.identity.measure.match_quality — calibration and evaluation sets never share a pair"},
            FIELD_OBSERVATIONS: {
                "schema_id": SCHEMA_IDS[FIELD_OBSERVATIONS], "columns": OBSERVATION_COLUMNS,
                "declaration": sorted(_DECLARATION_FIELDS[FIELD_OBSERVATIONS] - _COMMON),
                "crs": [f"EPSG:{c}" for c in ACCEPTED_EPSG], "extent_epsg4326": list(KENYA_BBOX), "units": list(UNITS),
                "uncertainty_kinds": list(UNCERTAINTY_KINDS),
                "downstream": "observation (+ field_observation_detail, observation_review 'submitted') under a "
                              "provenance record of the dataset version — never an InSAR measurement"}},
    }
