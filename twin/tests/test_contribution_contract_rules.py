"""M7 — rules of the CSV contract (16-m7-csv-data-contribution.md §5, §6) that no other test pinned.

The contract is unchanged; these tests state what it already says, case by case, where test_contribution_contract.py
and test_contributions.py proved a rule on one example only (or on none): every binary signature, the delimiter and
quoting edge cases, header normalisation without aliases, the number and time grammar, formula-like text in every
free-text column, the required columns and the row-level reason codes of each purpose, the row bound of an observation
file — and, on a disposable PostgreSQL + PostGIS database through the API and the worker: a byte-order mark end to end,
every supported CRS with its transformation, an ENDED building identity, and two identical submissions filed at the
same moment.

One defect was found while writing them and is fixed in contract.py (2026-12-06): numbers and the CRS code were
matched with `\\d`, which also matches the digits of other scripts — "١٢" was read as 12.0 and "EPSG:٤٣٢٦" as
EPSG:4326. A plain decimal and an accepted CRS are ASCII.

SYNTHETIC inputs only (twin/tests/fixtures/contributions/README.md; contribution_support.py).
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import threading

import pytest
from sqlalchemy import text

from PE.twin.contributions import contract as C
from PE.twin.contributions import service as S
from PE.twin.identity import lifecycle as LC

from .api_support import keys  # noqa: F401
from .contribution_support import (ENGINEER, SURVEYOR, capi, capi_no_worker, contributor_engine, fixture, label_declaration,  # noqa: F401
                                   observation_declaration, sha)
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401

NOW = dt.datetime(2026, 12, 4, 12, 0, tzinfo=dt.timezone.utc)
RID = "m4run-0123456789abcdef"
LABEL_HEADER = b"a_footprint_id,b_footprint_id,label,labelled_by,labelled_at,evidence_ref\n"
LABEL_ROW = b"fa,fb,same,labeller-01,2026-10-10T09:15:00+03:00,synthetic\n"
OBS_COLUMNS = ("record_id", "quantity", "value", "value_text", "unit", "observed_at", "x", "y", "method", "uncertainty",
               "uncertainty_kind", "position_accuracy_m", "position_accuracy_basis", "wsp_id", "equipment", "equipment_serial",
               "calibration_ref", "calibration_date")
OBS_ROW = {"record_id": "SYN-R1", "quantity": "settlement_reference", "value": "1.0", "unit": "mm",
           "observed_at": "2026-10-10T09:15:00+03:00", "x": "36.8219", "y": "-1.2921", "method": "synthetic fixture"}


def read(content: bytes, purpose: str = C.MATCH_LABELS):
    reasons = C.Reasons()
    return C.read_csv(content, purpose, reasons), reasons


def codes(reasons: C.Reasons) -> list[str]:
    return [r["code"] for r in reasons.items]


def obs_csv(*rows: dict, columns=OBS_COLUMNS) -> bytes:
    out = io.StringIO(newline="")
    w = csv.writer(out, lineterminator="\n")
    w.writerow(columns)
    for row in rows:
        w.writerow([{**OBS_ROW, **row}.get(c, "") for c in columns])
    return out.getvalue().encode("utf-8")


def observe(*rows: dict, crs: str = "EPSG:4326"):
    """(records, [(row, column, code)]) of an observation file with the given cells over a valid synthetic row."""
    reasons = C.Reasons()
    parsed = C.read_csv(obs_csv(*rows), C.FIELD_OBSERVATIONS, reasons)
    assert parsed is not None, codes(reasons)
    records = C.check_observation_rows(parsed, observation_declaration(crs=crs), reasons, now=NOW)
    return records, [(r["row"], r["column"], r["code"]) for r in reasons.items]


# ---- the file: what is not CSV, delimiter, quoting, header --------------------------------------------------------------
@pytest.mark.parametrize("magic", C._BINARY_MAGIC, ids=lambda m: m[:8].hex())
def test_every_binary_signature_is_rejected_whatever_follows_it(magic):
    """zip / xlsx, PDF, PNG, GIF, JPEG, ELF, PE, gzip, OLE2 (.xls), Parquet, SQLite — each named in §5.1."""
    for tail in (b"", b"\n" + LABEL_HEADER + LABEL_ROW, b" a,b\n1,2\n"):
        parsed, reasons = read(magic + tail)
        assert parsed is None and codes(reasons) == ["not_csv"] and reasons.status == "rejected", (magic, tail)
    assert len(C._BINARY_MAGIC) == 11


@pytest.mark.parametrize("separator", [b"\t", b";", b"|"])
def test_only_the_comma_separates_fields(separator):
    """A file separated by anything else reads as ONE unknown column (and so lacks every required one): rejected."""
    parsed, reasons = read(LABEL_HEADER.replace(b",", separator) + LABEL_ROW.replace(b",", separator))
    assert parsed is None and reasons.status == "rejected"
    assert codes(reasons) == ["unknown_column"] + ["missing_column"] * 6


def test_quoting_is_strict_and_a_quoted_field_is_read_as_written():
    ok = LABEL_HEADER + b'fa,fb,same,labeller-01,2026-10-10T09:15:00+03:00,"imagery 2026, ""north"" side"\n'
    parsed, reasons = read(ok)
    assert not reasons and parsed.rows[0][1]["evidence_ref"] == 'imagery 2026, "north" side'
    parsed, reasons = read((LABEL_HEADER + LABEL_ROW).replace(b"\n", b"\r\n"))                  # CRLF line ends are CSV
    assert not reasons and parsed.report["rows"] == 1 and parsed.report["transformations"] == []
    for bad in (LABEL_HEADER + b'"fa"x,fb,same,labeller-01,2026-10-10T09:15:00+03:00,synthetic\n',     # text after a closing quote
                LABEL_HEADER + b'fa,fb,same,labeller-01,2026-10-10T09:15:00+03:00,"never closed\n',    # a quote that never closes
                LABEL_HEADER + LABEL_ROW + b'fc,fd,same,labeller-01,2026-10-10T09:15:00+03:00,"x" y\n'):
        parsed, reasons = read(bad)
        assert parsed is None and codes(reasons) == ["csv_syntax"] and reasons.status == "rejected", bad
        assert reasons.items[0]["row"] is not None


def test_header_names_are_trimmed_and_lower_cased_and_no_other_alias_exists():
    parsed, reasons = read(b" A_Footprint_ID ,B_FOOTPRINT_ID,Label,labelled_by ,labelled_at,evidence_ref\n" + LABEL_ROW)
    assert not reasons and parsed.header == ["a_footprint_id", "b_footprint_id", "label", "labelled_by", "labelled_at", "evidence_ref"]
    assert parsed.report["transformations"] == [{"what": "header_names_trimmed_and_lower_cased", "applies_to": "parsed copy"}]
    for alias in (b"labeled_by", b"labelled-by", b"labelledby", b"labelled by", b"\"labelled_by \"\"x\"\"\""):
        parsed, reasons = read(LABEL_HEADER.replace(b"labelled_by", alias) + LABEL_ROW)
        assert parsed is None and codes(reasons) == ["unknown_column", "missing_column"], alias
        assert reasons.items[1]["column"] == "labelled_by" and reasons.items[0]["row"] == 1
    # surrounding blanks of a CELL are ignored for reading — and reported; the value itself is not otherwise changed
    parsed, reasons = read(LABEL_HEADER + b" fa ,fb,same,labeller-01,2026-10-10T09:15:00+03:00, two  words \n")
    assert not reasons and parsed.rows[0][1]["a_footprint_id"] == "fa" and parsed.rows[0][1]["evidence_ref"] == "two  words"
    assert parsed.report["transformations"] == [{"what": "surrounding_blanks_of_cells_ignored", "applies_to": "parsed copy"}]


@pytest.mark.parametrize("purpose,column", [(p, c) for p in (C.MATCH_LABELS, C.FIELD_OBSERVATIONS) for c in C.COLUMNS[p]["required"]])
def test_each_required_column_of_each_purpose_is_required(purpose, column):
    spec = C.COLUMNS[purpose]
    header = [c for c in (*spec["required"], *spec["optional"]) if c != column]
    parsed, reasons = read((",".join(header) + "\n" + ",".join("x" for _ in header) + "\n").encode(), purpose)
    assert parsed is None and reasons.status == "rejected"
    assert [(r["code"], r["column"], r["row"]) for r in reasons.items] == [("missing_column", column, 1)]


@pytest.mark.parametrize("purpose", [C.MATCH_LABELS, C.FIELD_OBSERVATIONS])
def test_the_optional_columns_may_be_absent_and_a_column_of_the_other_purpose_is_unknown(purpose):
    spec = C.COLUMNS[purpose]
    other = C.COLUMNS[C.FIELD_OBSERVATIONS if purpose == C.MATCH_LABELS else C.MATCH_LABELS]
    parsed, reasons = read((",".join(spec["required"]) + "\n" + ",".join("x" for _ in spec["required"]) + "\n").encode(), purpose)
    assert not reasons and parsed.header == list(spec["required"])
    foreign = next(c for c in other["required"] if c not in spec["required"] and c not in spec["optional"])
    parsed, reasons = read((",".join((*spec["required"], foreign)) + "\n" + ",".join("x" for _ in range(len(spec["required"]) + 1))
                            + "\n").encode(), purpose)
    assert parsed is None and [(r["code"], r["column"]) for r in reasons.items] == [("unknown_column", foreign)]


def test_an_observation_file_has_its_own_row_bound(monkeypatch):
    monkeypatch.setattr(C, "MAX_ROWS", 3)
    rows = [{"record_id": f"SYN-{i}"} for i in range(4)]
    parsed, reasons = read(obs_csv(*rows), C.FIELD_OBSERVATIONS)
    assert parsed is None and codes(reasons) == ["too_many_rows"] and reasons.status == "rejected"
    parsed, reasons = read(obs_csv(*rows[:3]), C.FIELD_OBSERVATIONS)
    assert not reasons and parsed.report["rows"] == 3
    assert (C.MAX_BYTES, C.MAX_LABEL_ROWS, C.MAX_CELL_CHARS, C.MAX_REASONS) == (5 * 1024 * 1024, 5_000, 1_000, 200)


# ---- numbers and times ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("written,value", [("-3.2", -3.2), ("1e-3", 0.001), ("+2", 2.0), (".5", 0.5), ("5.", 5.0), ("0", 0.0),
                                           ("1E5", 100000.0), ("-0.0", 0.0)])
def test_a_plain_decimal_is_a_number(written, value):
    records, why = observe({"value": written})
    assert why == [] and records[0]["value"] == value


@pytest.mark.parametrize("written", ["NaN", "nan", "Infinity", "-inf", "1e999", "1,000", "1 000", "1,5", "1_000", "0x10", "--1",
                                     "1.2.3", "NA", "null", "None", "-", "n/a", "١٢", "１２.５", "12mm", "1e", "e5"])
def test_what_is_not_a_plain_finite_decimal_is_not_a_number_and_is_never_read_as_missing(written):
    """No NaN / Infinity, no thousands separator, no decimal comma; NA / null / - are VALUES (and not numbers); the
    digits of other scripts are not plain decimals (the defect fixed on 2026-12-06)."""
    for column in ("value", "x", "y"):
        records, why = observe({column: written})
        assert records == [] and why == [(2, column, "invalid_number" if column == "value" else "invalid_coordinate")], (column, why)
    records, why = observe({"uncertainty": written, "uncertainty_kind": "1sigma"})
    assert records == [] and why == [(2, "uncertainty", "invalid_number")]
    records, why = observe({"position_accuracy_m": written, "position_accuracy_basis": "synthetic"})
    assert records == [] and why == [(2, "position_accuracy_m", "invalid_number")]


def test_an_empty_cell_is_the_only_missing_value():
    records, why = observe({"value": "", "value_text": "NA", "unit": "1"})            # the WORD is a text value
    assert why == [] and (records[0]["value"], records[0]["value_text"]) == (None, "NA")
    records, why = observe({"value": "", "value_text": ""})
    assert records == [] and why == [(2, "value", "missing_value")]
    records, why = observe({"uncertainty": "", "uncertainty_kind": ""}, {"record_id": "SYN-R2", "position_accuracy_m": ""})
    assert why == [] and [(r["uncertainty"], r["uncertainty_kind"], r["position_accuracy_m"], r["position_accuracy_basis"])
                          for r in records] == [(None, "unknown", None, "not_assessed")] * 2     # unknown — never zero


@pytest.mark.parametrize("written,utc", [
    ("2026-10-10T09:15:00+03:00", "2026-10-10T06:15:00+00:00"), ("2026-10-10T09:15:00Z", "2026-10-10T09:15:00+00:00"),
    ("2026-10-10T09:15:00+00:00", "2026-10-10T09:15:00+00:00"), ("2026-10-10 09:15:00+03:00", "2026-10-10T06:15:00+00:00"),
    ("2026-10-10T09:15+03:00", "2026-10-10T06:15:00+00:00"),
    # inside the declared period BY THE DATE AS WRITTEN (the offset the file states), §5.1
    ("2026-10-31T23:59:00-11:00", "2026-11-01T10:59:00+00:00"), ("2026-10-01T00:00:00+14:00", "2026-09-30T10:00:00+00:00")])
def test_a_time_is_an_iso_8601_date_and_time_with_an_offset_and_is_stored_in_utc(written, utc):
    records, why = observe({"observed_at": written})
    assert why == [] and records[0]["observed_at"].isoformat() == utc


@pytest.mark.parametrize("written,code", [
    ("2026-10-10T09:15:00", "timestamp_without_timezone"), ("2026-10-10 09:15", "timestamp_without_timezone"),
    ("2026-10-10", "invalid_timestamp"), ("10/10/2026 09:15", "invalid_timestamp"), ("10 Oct 2026 09:15 +03:00", "invalid_timestamp"),
    ("2026-10-10T25:00:00+03:00", "invalid_timestamp"), ("2026-13-10T09:15:00+03:00", "invalid_timestamp"),
    ("2026-02-30T09:15:00+03:00", "invalid_timestamp"), ("1760000000", "invalid_timestamp"), ("now", "invalid_timestamp"),
    ("٢٠٢٦-١٠-١٠T09:15:00+03:00", "invalid_timestamp"),
    ("2026-12-31T09:15:00+03:00", "timestamp_in_future"), ("2026-12-04T12:06:00+00:00", "timestamp_in_future"),
    ("2026-09-30T23:59:00+03:00", "outside_collection_period"), ("2026-11-01T00:00:00+03:00", "outside_collection_period"),
    ("", "missing_value")])
def test_a_time_that_is_not_one_is_a_reason_on_its_row(written, code):
    for check in ("observation", "label"):
        if check == "observation":
            records, why = observe({"observed_at": written})
            assert records == [] and why == [(2, "observed_at", code)], why
        else:
            reasons = C.Reasons()
            parsed = C.read_csv(LABEL_HEADER + LABEL_ROW.replace(b"2026-10-10T09:15:00+03:00", written.encode()), C.MATCH_LABELS, reasons)
            records = C.check_label_rows(parsed, label_declaration(RID), reasons, now=NOW)
            assert records == [] and [(r["row"], r["column"], r["code"]) for r in reasons.items] == [(2, "labelled_at", code)]


# ---- text that a spreadsheet would run ------------------------------------------------------------------------------
@pytest.mark.parametrize("start", ["=", "+", "-", "@"])
def test_formula_like_text_is_refused_in_every_free_text_column(start):
    value = f"{start}HYPERLINK(\"http://example.invalid\")"
    for column in ("value_text", "method", "equipment", "equipment_serial", "calibration_ref"):
        row = {column: value, **({"value": "", "unit": "1"} if column == "value_text" else {})}
        records, why = observe(row)
        assert records == [] and why == [(2, column, "formula_like_value")], (column, why)
    records, why = observe({"position_accuracy_m": "0.5", "position_accuracy_basis": value})
    assert records == [] and why == [(2, "position_accuracy_basis", "formula_like_value")]
    reasons = C.Reasons()
    parsed = C.read_csv(LABEL_HEADER + LABEL_ROW.replace(b"synthetic", b'"' + value.replace('"', '""').encode() + b'"'), C.MATCH_LABELS, reasons)
    assert C.check_label_rows(parsed, label_declaration(RID), reasons, now=NOW) == []
    assert [(r["column"], r["code"]) for r in reasons.items] == [("evidence_ref", "formula_like_value")]
    assert all(value not in r["message"] or ("'" + value[:20]) in r["message"] for r in reasons.items)      # never echoed raw
    # identifiers: a formula is not an identifier of anything
    for column, code in (("record_id", "invalid_record_id"), ("quantity", "invalid_quantity")):
        records, why = observe({column: f"{start}1"})
        assert records == [] and why == [(2, column, code)]
    # … while a NUMBER may of course carry a sign
    records, why = observe({"value": "-3.2"}, {"record_id": "SYN-R2", "value": "+3.2"})
    assert why == [] and [r["value"] for r in records] == [-3.2, 3.2]


# ---- the rows of each purpose ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("cells,expected", [
    ({"x": "east"}, ("x", "invalid_coordinate")), ({"x": ""}, ("x", "missing_value")), ({"y": ""}, ("y", "missing_value")),
    ({"record_id": ""}, ("record_id", "missing_value")), ({"record_id": "has space"}, ("record_id", "invalid_record_id")),
    ({"record_id": "x" * 81}, ("record_id", "invalid_record_id")), ({"quantity": ""}, ("quantity", "missing_value")),
    ({"quantity": "Settlement Reference"}, ("quantity", "invalid_quantity")), ({"unit": ""}, ("unit", "missing_value")),
    ({"unit": "inch"}, ("unit", "unsupported_unit")), ({"unit": "MM"}, ("unit", "unsupported_unit")),
    ({"value": "", "value_text": "cracked", "unit": "mm"}, ("unit", "unit_without_number")),
    ({"value_text": "x" * 301}, ("value_text", "value_too_long")), ({"method": ""}, ("method", "missing_value")),
    ({"method": "m" * 301}, ("method", "value_too_long")),
    ({"uncertainty": "0.5"}, ("uncertainty", "incomplete_uncertainty")), ({"uncertainty_kind": "1sigma"}, ("uncertainty", "incomplete_uncertainty")),
    ({"uncertainty": "0.5", "uncertainty_kind": "3sigma"}, ("uncertainty_kind", "invalid_uncertainty_kind")),
    ({"uncertainty": "-0.5", "uncertainty_kind": "1sigma"}, ("uncertainty", "invalid_number")),
    ({"position_accuracy_m": "0.5"}, ("position_accuracy_m", "incomplete_position_accuracy")),
    ({"position_accuracy_basis": "RTK"}, ("position_accuracy_m", "incomplete_position_accuracy")),
    ({"position_accuracy_m": "-1", "position_accuracy_basis": "RTK"}, ("position_accuracy_m", "invalid_number")),
    ({"position_accuracy_m": "0.5", "position_accuracy_basis": "not_assessed"}, ("position_accuracy_basis", "invalid_position_accuracy_basis")),
    ({"calibration_date": "01/09/2026"}, ("calibration_date", "invalid_date")), ({"calibration_date": "2026-02-30"}, ("calibration_date", "invalid_date")),
    ({"wsp_id": "building-17"}, ("wsp_id", "invalid_wsp_id")), ({"wsp_id": "wsp:building:not-a-ulid"}, ("wsp_id", "invalid_wsp_id")),
    ({"x": "181", "y": "0"}, ("x", "coordinate_out_of_range")), ({"x": "36.8", "y": "-90.5"}, ("x", "coordinate_out_of_range")),
])
def test_each_observation_rule_is_a_reason_with_its_row_and_column(cells, expected):
    records, why = observe(OBS_ROW, {"record_id": "SYN-R2", **cells})                # line 2 is valid; line 3 is not
    assert [r["line"] for r in records] == [2] and why == [(3, *expected)], why


@pytest.mark.parametrize("change,expected", [
    ({0: b""}, ("a_footprint_id", "missing_value")), ({1: b"=fb"}, ("b_footprint_id", "invalid_footprint_id")),
    ({2: b"SAME"}, ("label", "invalid_label")), ({2: b"partial"}, ("label", "invalid_label")), ({2: b""}, ("label", "missing_value")),
    ({3: b""}, ("labelled_by", "missing_value")), ({3: b"+254700000000"}, ("labelled_by", "invalid_labeller")),
    ({3: b"l" * 65}, ("labelled_by", "invalid_labeller")), ({5: b""}, ("evidence_ref", "missing_value")),
    ({5: b"e" * 301}, ("evidence_ref", "value_too_long")), ({6: b"=pair"}, ("pair_id", "invalid_pair_id")),
    ({7: b"Nairobi County"}, ("county_key", "invalid_county_key")),
])
def test_each_label_rule_is_a_reason_with_its_row_and_column(change, expected):
    header = LABEL_HEADER.rstrip(b"\n") + b",pair_id,county_key\n"
    good = LABEL_ROW.rstrip(b"\n").split(b",") + [b"", b""]
    bad = [b"fc", b"fd", *good[2:]]
    for i, v in change.items():
        bad[i] = v
    reasons = C.Reasons()
    parsed = C.read_csv(header + b",".join(good) + b"\n" + b",".join(bad) + b"\n", C.MATCH_LABELS, reasons)
    records = C.check_label_rows(parsed, label_declaration(RID), reasons, now=NOW)
    assert [r["line"] for r in records] == [2] and [(r["row"], r["column"], r["code"]) for r in reasons.items] == [(3, *expected)]
    assert reasons.status == "quarantined"


@pytest.mark.parametrize("crs", ["EPSG:٤٣٢٦", "EPSG:４３２６", "EPSG:04326", "EPSG:4326.0", "EPSG:+4326", "urn:ogc:def:crs:EPSG::4326", "CRS84"])
def test_a_crs_is_one_of_the_accepted_spellings_exactly(crs):
    reasons = C.Reasons()
    assert C.check_declaration(observation_declaration(crs=crs), reasons, today=NOW.date()) is None
    assert codes(reasons) == ["unsupported_crs"] and reasons.status == "rejected" and C.parse_crs(crs) is None
    assert [C.parse_crs(f"EPSG:{c}") for c in C.ACCEPTED_EPSG] == list(C.ACCEPTED_EPSG)


# ---- with the database: the API, both credentials, the worker ---------------------------------------------------------
def test_a_byte_order_mark_is_accepted_reported_and_the_original_bytes_keep_it(capi):
    content = fixture("field_observations_with_byte_order_mark.csv")
    assert content.startswith(b"\xef\xbb\xbf")
    resp = capi.submit(content, observation_declaration(dataset_key="synthetic-bom"), sha256=sha(content))
    assert resp.status_code == 201, resp.text
    out = resp.json()
    v = out["dataset_version"]
    assert [t["what"] for t in v["transformations"]][:2] == ["utf8_byte_order_mark_ignored", "header_names_trimmed_and_lower_cased"]
    assert all(t["applies_to"] == "parsed copy" for t in v["transformations"]) and out["report"]["file"]["byte_order_mark"] is True
    assert out["original"]["sha256"] == sha(content) and out["original"]["bytes"] == len(content)
    stored = S.original(capi.worker_engine, out["submission_uid"])
    assert stored["content"] == content and stored["verified"]                    # byte for byte, the mark included
    manifest = capi.ops.scalar("SELECT manifest FROM dataset_generation WHERE generation_uid = CAST(:g AS uuid)", g=v["generation_uid"])
    assert manifest["transformations"] == v["transformations"] and manifest["original"]["sha256"] == sha(content)
    # UTF-16 with its own mark is not UTF-8: rejected, nothing registered
    utf16 = capi.submit(content[3:].decode("utf-8").encode("utf-16"), observation_declaration(dataset_key="synthetic-bom-16"))
    assert utf16.status_code == 422 and utf16.json()["error"]["code"] == "contribution_rejected"
    assert {r["code"] for r in utf16.json()["error"]["details"]["submission"]["reasons"]} == {"not_utf8"}
    assert capi.ops.scalar("SELECT count(*) FROM contribution_dataset_version") == 1


def test_every_supported_crs_is_accepted_and_transformed_to_the_same_place(capi):
    """One SYNTHETIC position, written in each of the five accepted CRS (the coordinates computed by PostGIS itself),
    arrives at the same EPSG:4326 point; the declared CRS and the transformation are on record; the file's own
    coordinates stay in the original bytes."""
    lon, lat = 36.8219, -1.2921
    seen = {}
    for epsg in C.ACCEPTED_EPSG:
        x, y = capi.ops.rows("SELECT ST_X(g), ST_Y(g) FROM (SELECT ST_Transform(ST_SetSRID(ST_MakePoint(:lon, :lat), 4326), :s) AS g) t",
                             lon=lon, lat=lat, s=epsg)[0]
        content = obs_csv({"record_id": f"SYN-CRS-{epsg}", "x": repr(float(x)), "y": repr(float(y))})
        resp = capi.submit(content, observation_declaration(crs=f"EPSG:{epsg}", dataset_key=f"synthetic-crs-{epsg}"))
        assert resp.status_code == 201, (epsg, resp.text)
        v = resp.json()["dataset_version"]
        t = [(t["what"], t["from"], t["to"], t["records"]) for t in v["transformations"]]
        assert t == ([] if epsg == 4326 else [("coordinates_transformed", f"EPSG:{epsg}", "EPSG:4326", 1)]), (epsg, t)
        got = capi.ops.rows("""SELECT ST_X(o.geom), ST_Y(o.geom), ST_SRID(o.geom), p.crs, p.quality ->> 'declared_crs',
                                      ST_Distance(o.geom::geography, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography)
                                 FROM observation o JOIN provenance p USING (provenance_uid)
                                WHERE o.provenance_uid = CAST(:p AS uuid)""", p=v["available_to"]["provenance_uid"], lon=lon, lat=lat)
        assert len(got) == 1 and got[0][2:5] == (4326, "EPSG:4326", f"EPSG:{epsg}"), (epsg, got)
        assert got[0][5] < 0.01, (epsg, got)                                    # within a centimetre of where it was written
        seen[epsg] = (x, y)
        assert repr(float(x)).encode() in S.original(capi.worker_engine, resp.json()["submission_uid"])["content"]
    assert seen[4326] == (lon, lat) and 200_000 < seen[32737][0] < 300_000 and seen[32736][0] > 900_000     # really different numbers
    assert capi.ops.scalar("SELECT count(*) FROM observation") == len(C.ACCEPTED_EPSG)
    # the same numbers under ANOTHER declared CRS are not silently accepted: UTM metres declared as degrees
    wrong = capi.submit(obs_csv({"record_id": "SYN-CRS-X", "x": repr(float(seen[32737][0])), "y": repr(float(seen[32737][1]))}),
                        observation_declaration(dataset_key="synthetic-crs-wrong"))
    assert wrong.status_code == 422 and {r["code"] for r in wrong.json()["error"]["details"]["submission"]["reasons"]} == {"coordinate_out_of_range"}
    assert capi.ops.scalar("SELECT count(*) FROM observation") == len(C.ACCEPTED_EPSG)


def test_an_ended_building_identity_gets_the_same_answer_as_an_unknown_one(capi):
    """§5.4: a wsp_id must name an ACTIVE building; unknown, ended and not-a-building get ONE answer."""
    ops_ = capi.ops
    active, ended = ops_.admit(ops_.candidate("FAR")), ops_.admit(ops_.candidate("DUP"))
    LC.retire(capi.worker_engine, ended.wsp_id, actor="test", reason="synthetic: the identity ended")
    assert ops_.scalar("SELECT status FROM asset WHERE wsp_id = :w", w=ended.wsp_id) != "active"
    answers = set()
    for wsp in (ended.wsp_id, "wsp:building:01H" + "Z" * 23):
        resp = capi.submit(obs_csv({"wsp_id": wsp}), observation_declaration(dataset_key="synthetic-ended"))
        assert resp.status_code == 422 and resp.json()["error"]["code"] == "contribution_quarantined", resp.text
        reasons = resp.json()["error"]["details"]["submission"]["reasons"]
        assert [(r["row"], r["column"], r["code"]) for r in reasons] == [(2, "wsp_id", "wsp_id_not_usable")]
        answers.add(reasons[0]["message"])
    assert answers == {"wsp_id does not name an active building identity"}        # nothing says WHICH of the reasons it was
    assert ops_.scalar("SELECT count(*) FROM observation") == 0
    ok = capi.submit(obs_csv({"wsp_id": active.wsp_id}), observation_declaration(dataset_key="synthetic-ended"))
    assert ok.status_code == 201 and ops_.scalar("SELECT count(*) FROM observation o JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w",
                                                 w=active.wsp_id) == 1


def test_two_identical_submissions_filed_at_the_same_moment_are_one_submission(capi_no_worker):
    """Retry safety under concurrency: the same contributor, declaration and bytes from several connections at once is
    ONE row — every caller gets the same submission, exactly one of them as the first."""
    a = capi_no_worker
    content, decl = b"record_id\nSYN-1\n", observation_declaration(dataset_key="synthetic-concurrent")
    engine = contributor_engine(a.ops.db)
    n, barrier, results, errors = 8, threading.Barrier(8), [], []

    def one(who: str):
        try:
            barrier.wait(timeout=30)
            results.append((who, S.submit(engine, contributor_subject=who, contributor_role="user", authorization_evidence={"test": True},
                                          declaration=decl, content=content, filename="c.csv", content_type="text/csv",
                                          declared_sha256=None, request_id="req-concurrent-01")))
        except Exception as exc:                 # noqa: BLE001
            errors.append(exc)
    threads = [threading.Thread(target=one, args=(ENGINEER if i < n - 2 else SURVEYOR,)) for i in range(n)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
    finally:
        engine.dispose()
    assert errors == [] and len(results) == n
    mine, theirs = [r for w, r in results if w == ENGINEER], [r for w, r in results if w == SURVEYOR]
    assert len({r["submission_uid"] for r in mine}) == 1 and len({r["submission_uid"] for r in theirs}) == 1
    assert mine[0]["submission_uid"] != theirs[0]["submission_uid"]
    assert sorted(r["replay"] for r in mine) == [False] + [True] * (n - 3) and sorted(r["replay"] for r in theirs) == [False, True]
    assert a.ops.rows("SELECT contributor_subject, count(*) FROM contribution_submission GROUP BY 1 ORDER BY 1") == [(ENGINEER, 1), (SURVEYOR, 1)]
    assert a.ops.scalar("SELECT count(*) FROM contribution_original") == 2
    with a.ops.db.worker().connect() as c:
        assert c.execute(text("SELECT count(*) FROM contribution_submission s JOIN contribution_original o USING (submission_uid) "
                              "WHERE o.sha256 = s.original_sha256")).scalar() == 2
