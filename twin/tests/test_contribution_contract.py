"""M7 — the CSV contract (twin/contributions/contract.py): everything that is decided without a database.

SYNTHETIC inputs only (twin/tests/fixtures/contributions/README.md). A file that is rejected or quarantined here never
reaches a transaction that could register anything.
"""
from __future__ import annotations

import datetime as dt

import pytest

from PE.twin.contributions import contract as C
from PE.twin.contributions.__main__ import main as cli

from .contribution_support import fixture, label_csv, label_declaration, observation_declaration

NOW = dt.datetime(2026, 12, 4, 12, 0, tzinfo=dt.timezone.utc)
RID = "m4run-0123456789abcdef"


def codes(reasons: C.Reasons) -> list[str]:
    return [r["code"] for r in reasons.items]


def read(content: bytes, purpose: str = C.FIELD_OBSERVATIONS):
    reasons = C.Reasons()
    return C.read_csv(content, purpose, reasons), reasons


def declared(declaration: dict):
    reasons = C.Reasons()
    return C.check_declaration(declaration, reasons, today=NOW.date()), reasons


def test_the_contract_names_two_purposes_with_versioned_schema_ids_and_its_limits(capsys):
    d = C.describe()
    assert set(d["purposes"]) == {"match_reference_labels", "field_observations"}
    assert d["purposes"]["match_reference_labels"]["schema_id"] == "weespas.contribution.match-labels.csv/1"
    assert d["purposes"]["field_observations"]["schema_id"] == "weespas.contribution.field-observations.csv/1"
    assert d["purposes"]["match_reference_labels"]["label_roles"] == ["calibration", "evaluation"]
    assert d["purposes"]["field_observations"]["crs"] == ["EPSG:4326", "EPSG:4210", "EPSG:32736", "EPSG:32737", "EPSG:21037"]
    assert d["limits"]["max_bytes"] == 5 * 1024 * 1024 and d["limits"]["max_rows"] == 50_000 and d["limits"]["max_label_rows"] == 5_000
    assert d["purposes"]["match_reference_labels"]["label_set_purpose"] == {"calibration": "calibration",
                                                                           "evaluation": "independent_evaluation"}
    assert cli(["contract"]) == 0 and '"validator_version": "pe-contribution-validator/1"' in capsys.readouterr().out


@pytest.mark.parametrize("given,stored", [
    ("../../etc/passwd", "passwd"), ("..\\..\\windows\\system32\\labels.csv", "labels.csv"), ("/abs/olute/labels v2.csv", "labels_v2.csv"),
    ("", "contribution.csv"), (None, "contribution.csv"), (".hidden", "hidden"), ("..", "contribution.csv"),
    ("a" * 300 + ".csv", "a" * 120), ("nul\x00byte;rm -rf $HOME.csv", "nul_byte_rm_-rf__HOME.csv")])
def test_a_file_name_is_a_display_name_never_a_path(given, stored):
    assert C.sanitize_filename(given) == stored


def test_a_value_quoted_in_a_message_cannot_run_as_a_formula_or_break_a_line():
    assert C.safe_echo("=HYPERLINK(\"http://x\")") == "'=HYPERLINK(\"http://x\")"
    assert C.safe_echo("+1") == "'+1" and C.safe_echo("-1") == "'-1" and C.safe_echo("@SUM(A1)") == "'@SUM(A1)"
    assert C.safe_echo("ok\nsecond line\x1b[31m") == "ok�second line�[31m"
    assert len(C.safe_echo("x" * 500)) == 80


def test_the_same_submission_has_one_key_and_any_difference_has_another():
    base = ("subject", "match_reference_labels", "set-a", "d" * 64, "c" * 64)
    key = C.submission_key(*base)
    assert key == C.submission_key(*base) and len(key) == 64
    for i in range(5):
        other = list(base)
        other[i] = other[i] + "x"
        assert C.submission_key(*other) != key
    assert C.submission_key("a", "b|1:c", "d", "e", "f") != C.submission_key("a|1:b", "c", "d", "e", "f")     # no splicing
    assert C.declaration_sha256({"a": 1, "b": 2}) == C.declaration_sha256({"b": 2, "a": 1})


# ---- the file ----------------------------------------------------------------------------------------------------------
def test_a_valid_file_is_read_and_its_bytes_are_never_what_is_normalised():
    content = fixture("field_observations_valid_v1.csv")
    parsed, reasons = read(content)
    assert not reasons and parsed.report["rows"] == 4 and parsed.report["transformations"] == []
    assert parsed.rows[0][0] == 2 and parsed.rows[0][1]["record_id"] == "SYN-0001" and parsed.rows[2][1]["uncertainty"] is None
    bom = fixture("field_observations_with_byte_order_mark.csv")
    parsed, reasons = read(bom)
    assert not reasons and parsed.report["byte_order_mark"] is True and parsed.header[0] == "record_id"
    assert [t["what"] for t in parsed.report["transformations"]] == ["utf8_byte_order_mark_ignored",
                                                                    "header_names_trimmed_and_lower_cased"]
    assert all(t["applies_to"] == "parsed copy" for t in parsed.report["transformations"])
    assert bom.startswith(b"\xef\xbb\xbf")                       # the original is what it was


@pytest.mark.parametrize("name,purpose,code", [
    ("match_labels_missing_column.csv", C.MATCH_LABELS, "missing_column"),
    ("match_labels_semicolon_separated.csv", C.MATCH_LABELS, "unknown_column"),
    ("match_labels_spreadsheet.xlsx.csv", C.MATCH_LABELS, "not_csv"),
    ("match_labels_latin1.csv", C.MATCH_LABELS, "not_utf8")])
def test_a_file_that_is_not_the_contract_is_rejected_with_a_reason(name, purpose, code):
    parsed, reasons = read(fixture(name), purpose)
    assert parsed is None and reasons.status == "rejected" and code in codes(reasons)
    assert all(set(r) == {"code", "message", "row", "column"} for r in reasons.items)


def test_malformed_content_is_rejected_whatever_it_claims_to_be(monkeypatch):
    header = b"a_footprint_id,b_footprint_id,label,labelled_by,labelled_at,evidence_ref\n"
    row = b"fa,fb,same,labeller-01,2026-10-10T09:15:00+03:00,synthetic\n"
    cases = {
        b"": "empty_file", b"  \n\n": "empty_file", header: "no_records",
        b"\x00" + header + row: "not_csv", b"%PDF-1.7 synthetic": "not_csv", b"\x1f\x8b\x08synthetic": "not_csv",
        (header + row).decode().encode("utf-16"): "not_utf8",
        header + b'fa,fb,same,"labeller-01,2026-10-10T09:15:00+03:00,synthetic\n': "csv_syntax",
        header + b"fa,fb,same\n": "wrong_field_count",
        header + b"fa,fb,same,labeller-01,2026-10-10T09:15:00+03:00," + b"x" * 1001 + b"\n": "cell_too_long",
        header.replace(b"label,", b"label,label,") + row: "duplicate_column",
        header.replace(b"evidence_ref", b"evidence_ref,owner_phone") + row: "unknown_column",
        header.replace(b"label,", b",") + row: "empty_column_name",
        header + b"fa,fb,same,labeller-01,2026-10-10T09:15:00+03:00,synth\x07etic\n": "not_csv"}
    for content, code in cases.items():
        parsed, reasons = read(content, C.MATCH_LABELS)
        assert parsed is None and reasons.status == "rejected" and code in codes(reasons), (content[:40], codes(reasons))
    monkeypatch.setattr(C, "MAX_LABEL_ROWS", 3)                 # label files have a bound of their own (see contract.py)
    parsed, reasons = read(header + row * 4, C.MATCH_LABELS)
    assert parsed is None and codes(reasons) == ["too_many_rows"]
    parsed, reasons = read(header + row * 3 + b"\n\n", C.MATCH_LABELS)
    assert not reasons and parsed.report["rows"] == 3 and parsed.report["blank_lines_ignored"] == 2


def test_reasons_are_bounded_and_the_total_is_still_reported():
    header = "a_footprint_id,b_footprint_id,label,labelled_by,labelled_at,evidence_ref\n"
    content = (header + "fa,fb,same\n" * 500).encode()
    parsed, reasons = read(content, C.MATCH_LABELS)
    assert parsed is None and reasons.total == 500 and len(reasons.items) == C.MAX_REASONS


# ---- the declaration ---------------------------------------------------------------------------------------------------
def test_a_complete_declaration_is_accepted_for_each_purpose():
    for d in (label_declaration(RID), label_declaration(RID, role="calibration"), observation_declaration(),
              observation_declaration(crs="EPSG:21037", credential_ref="SYNTHETIC-REG-1", notes="synthetic"),
              label_declaration(RID, evidence_class="real_world", reference_class="independent_reference",
                                independence_statement="labelled from imagery without sight of the matcher (synthetic statement)")):
        got, reasons = declared(d)
        assert got == d and not reasons, codes(reasons)


@pytest.mark.parametrize("change,code", [
    ({"purpose": "training_data"}, "unknown_purpose"),
    ({"schema_id": "weespas.contribution.match-labels.csv/2"}, "schema_mismatch"),
    ({"dataset_key": "Has Spaces"}, "invalid_dataset_key"), ({"dataset_key": "../x"}, "invalid_dataset_key"),
    ({"title": ""}, "invalid_title"), ({"evidence_class": "measured"}, "invalid_evidence_class"),
    ({"source": None}, "missing_source"), ({"source": {"name": "x"}}, "missing_provenance"),
    ({"source": {"name": "n n", "organisation": "o o", "method": "m m", "licence": ""}}, "missing_provenance"),
    ({"collected_from": "2026-11-01", "collected_to": "2026-10-01"}, "invalid_collection_period"),
    ({"collected_from": "10/01/2026"}, "invalid_collection_period"), ({"collected_to": "2027-01-01"}, "collection_period_in_future"),
    ({"processing_run_id": "run 1"}, "invalid_processing_run_id"), ({"label_role": "both"}, "invalid_label_role"),
    ({"label_role": None}, "invalid_label_role"), ({"reference_class": "review_queue"}, "invalid_reference_class"),
    ({"reference_class": "independent_reference"}, "evidence_class_mismatch"),
    ({"evidence_class": "real_world"}, "evidence_class_mismatch"),
    ({"evidence_class": "real_world", "reference_class": "independent_reference"}, "missing_independence_statement"),
    ({"sampling_design": "stratified"}, "invalid_sampling_design"), ({"approved": True}, "unknown_declaration_field"),
    ({"crs": "EPSG:4326"}, "unknown_declaration_field")])
def test_a_label_declaration_that_is_incomplete_or_inconsistent_is_rejected(change, code):
    got, reasons = declared(label_declaration(RID, **change))
    assert got is None and reasons.status == "rejected" and code in codes(reasons), codes(reasons)
    assert all(r["column"].startswith("declaration") for r in reasons.items)


@pytest.mark.parametrize("crs", ["EPSG:3857", "EPSG:99999", "EPSG:0", "WGS84", "4326", "", None, 4326, "epsg:4326", "EPSG:4326 "])
def test_an_unknown_or_unsupported_crs_is_rejected(crs):
    got, reasons = declared(observation_declaration(crs=crs))
    assert got is None and codes(reasons) == ["unsupported_crs"]


def test_a_declaration_that_is_not_an_object_is_rejected():
    for bad in (None, [], "purpose=field_observations", 7):
        got, reasons = declared(bad)
        assert got is None and codes(reasons) == ["invalid_declaration"]
    for purpose in (["field_observations"], {"a": 1}, 7, None):                  # a purpose of another type is not a crash
        got, reasons = declared({**observation_declaration(), "purpose": purpose})
        assert got is None and codes(reasons) == ["unknown_purpose"]


# ---- label records -----------------------------------------------------------------------------------------------------
def label_records(content: bytes, **change):
    reasons = C.Reasons()
    parsed = C.read_csv(content, C.MATCH_LABELS, reasons)
    assert parsed is not None, codes(reasons)
    return C.check_label_rows(parsed, label_declaration(RID, **change), reasons, now=NOW), reasons, parsed


def test_label_rows_become_records_with_the_pair_in_the_order_the_table_requires():
    records, reasons, parsed = label_records(label_csv([("fp-b", "fp-a", "same"), ("fp-c", "fp-d", "different")]))
    assert not reasons and [(r["a_footprint_id"], r["b_footprint_id"], r["label"]) for r in records] == [
        ("fp-a", "fp-b", "same"), ("fp-c", "fp-d", "different")]
    assert records[0]["labelled_at"] == dt.datetime(2026, 10, 10, 6, 15, tzinfo=dt.timezone.utc) and records[0]["line"] == 2
    assert parsed.report["transformations"] == [{"what": "pair_order_normalised_to_a_less_than_b", "records": 1,
                                                 "applies_to": "registered labels (match_label requires a < b)"}]


def test_invalid_label_rows_are_reasons_with_row_and_column_and_none_becomes_a_record():
    t, e = "2026-10-10T09:15:00+03:00", "synthetic"
    rows = [("fa", "fb", "cannot_tell", "labeller-01", t, e),                      # 2 a label the table cannot hold
            ("fa", "fc", "same", "Jane Doe <jane@example.invalid>", t, e),         # 3 a person, not an identifier
            ("fa", "fd", "same", "labeller-01", "2026-10-10T09:15:00", e),         # 4 no offset
            ("fa", "fe", "same", "labeller-01", "2026-12-31T09:15:00+03:00", e),   # 5 the future
            ("fa", "ff", "same", "labeller-01", "2026-09-30T09:15:00+03:00", e),   # 6 before the declared period
            ("fa", "fg", "same", "labeller-01", t, "=cmd|' /C calc'!A0"),          # 7 a formula
            ("fa", "fa", "same", "labeller-01", t, e),                             # 8 one footprint twice
            ("fh", "fi", "same", "labeller-01", t, e),                             # 9 fine
            ("fi", "fh", "different", "labeller-01", t, e),                        # 10 the pair of line 9 again
            ("", "fj", "", "labeller-01", "10 Oct 2026", ""),                      # 11 missing and unreadable
            ("=fa", "fk", "same", "labeller-01", "2026-10-10", e)]                 # 12 not an identifier; a bare date
    records, reasons, _ = label_records(label_csv(rows))
    assert [r["line"] for r in records] == [9] and reasons.status == "quarantined"
    got = {(r["row"], r["column"], r["code"]) for r in reasons.items}
    assert got == {(2, "label", "invalid_label"), (3, "labelled_by", "invalid_labeller"), (4, "labelled_at", "timestamp_without_timezone"),
                   (5, "labelled_at", "timestamp_in_future"), (6, "labelled_at", "outside_collection_period"),
                   (7, "evidence_ref", "formula_like_value"), (8, "b_footprint_id", "same_footprint"),
                   (10, "a_footprint_id", "duplicate_pair"), (11, "a_footprint_id", "missing_value"), (11, "label", "missing_value"),
                   (11, "labelled_at", "invalid_timestamp"), (11, "evidence_ref", "missing_value"),
                   (12, "a_footprint_id", "invalid_footprint_id"), (12, "labelled_at", "invalid_timestamp")}
    assert not any("jane@" in r["message"] or r["message"].lstrip().startswith("=") for r in reasons.items)   # nothing echoed raw


# ---- observation records -----------------------------------------------------------------------------------------------
def observation_records(content: bytes, **change):
    reasons = C.Reasons()
    parsed = C.read_csv(content, C.FIELD_OBSERVATIONS, reasons)
    assert parsed is not None, codes(reasons)
    return C.check_observation_rows(parsed, observation_declaration(**change), reasons, now=NOW), reasons


def test_observation_rows_become_records_with_units_times_and_explicit_unknowns():
    records, reasons = observation_records(fixture("field_observations_valid_v1.csv"))
    assert not reasons and len(records) == 4
    a, c, d = records[0], records[2], records[3]
    assert (a["value"], a["unit"], a["uncertainty"], a["uncertainty_kind"], a["position_accuracy_m"]) == (-3.2, "mm", 0.5, "1sigma", 0.02)
    assert a["observed_at"] == dt.datetime(2026, 10, 10, 6, 15, tzinfo=dt.timezone.utc) and a["calibration_date"] == dt.date(2026, 9, 1)
    assert (c["uncertainty"], c["uncertainty_kind"], c["position_accuracy_m"], c["position_accuracy_basis"]) == (None, "unknown", None,
                                                                                                             "not_assessed")
    assert (d["value"], d["value_text"], d["unit"]) == (None, "synthetic: no visible cracking", "1")


def test_invalid_values_units_and_duplicates_are_quarantine_reasons():
    records, reasons = observation_records(fixture("field_observations_invalid_values.csv"))
    assert records == [] and reasons.status == "quarantined"
    got = {(r["row"], r["column"], r["code"]) for r in reasons.items}
    assert got == {(2, "value", "invalid_number"), (3, "value", "invalid_number"), (4, "unit", "unsupported_unit"),
                   (5, "record_id", "duplicate_record"), (6, "observed_at", "timestamp_without_timezone"),
                   (7, "uncertainty", "incomplete_uncertainty"), (8, "value_text", "formula_like_value"), (9, "value", "missing_value"),
                   (10, "value", "invalid_number")}
    assert not any("=HYPERLINK" in r["message"] and "'=HYPERLINK" not in r["message"] for r in reasons.items)


def test_coordinates_outside_the_range_of_the_declared_crs_are_reasons():
    records, reasons = observation_records(fixture("field_observations_outside_extent.csv"))
    assert [r["record_id"] for r in records] == ["SYN-X001", "SYN-X003", "SYN-X004"]    # in range; the extent is the database's check
    assert [(r["row"], r["code"]) for r in reasons.items] == [(3, "coordinate_out_of_range")]
    # degrees declared as metres, and metres declared as degrees
    _, reasons = observation_records(fixture("field_observations_utm37s.csv"), crs="EPSG:4326")
    assert codes(reasons) == ["coordinate_out_of_range"] * 2
    records, reasons = observation_records(fixture("field_observations_utm37s.csv"), crs="EPSG:32737")
    assert not reasons and (records[0]["x"], records[0]["y"]) == (257800.0, 9857100.0)
    _, reasons = observation_records(fixture("field_observations_valid_v1.csv"), crs="EPSG:32737")
    assert set(codes(reasons)) == {"coordinate_out_of_range"} and reasons.total == 4
