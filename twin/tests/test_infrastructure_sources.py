"""The M10 candidate-source catalogue (twin/infrastructure_contract.py SOURCE_CATALOGUE) and the source pathways of each
family — no database. Every field of every candidate source is either evidence-backed (a bracketed reference to a
document of this repository) or explicitly marked NOT VERIFIED / UNAVAILABLE / PARTNER-DEPENDENT; nothing is ingestible;
bridges have two independently governed pathways. Nothing here was checked online."""
from __future__ import annotations

import re

import pytest

from PE.twin import infrastructure_contract as C

from .conftest import REPO

REQUIRED = {"SRC-OSM-INF", "SRC-OSM-FAC", "SRC-KRB", "SRC-KENHA", "SRC-KURA", "SRC-KERRA", "SRC-COUNTY-INFRA", "SRC-RAIL-BRIDGE",
            "SRC-NWHSA", "SRC-WRA", "SRC-AQUASTAT", "SRC-KPLC", "SRC-KETRACO", "SRC-COUNTY-WSS", "SRC-WTP-OPERATORS",
            "SRC-KMHFR", "SRC-MOH-REGISTERS", "SRC-MOE-REGISTERS", "SRC-MICROSOFT", "SRC-GOOGLE"}
_EVIDENCE = re.compile(r"\[(03 §[A-I]|ADR-00\d\d|06 §|04 §|23 §|0027)[^\]]*\]")
_URL = re.compile(r"https?://\S+")


def _evidence_or_marker(value: str) -> bool:
    return isinstance(value, str) and value.strip() != "" and (value.startswith(C.MARKERS) or bool(_EVIDENCE.search(value)))


def test_every_candidate_source_is_catalogued():
    assert REQUIRED <= set(C.SOURCE_CATALOGUE)


@pytest.mark.parametrize("sid", sorted(C.SOURCE_CATALOGUE))
def test_every_field_of_every_source_is_evidence_backed_or_explicitly_marked(sid):
    entry = C.SOURCE_CATALOGUE[sid]
    missing = [f for f in C.SOURCE_FIELDS if f not in entry]
    assert not missing, (sid, missing)
    unmarked = {f: entry[f] for f in C.SOURCE_FIELDS if not _evidence_or_marker(entry[f])}
    assert not unmarked, (sid, unmarked)
    assert entry["ingestion_permitted"] is False and entry["evidence_kind"] in C.EVIDENCE_KINDS
    assert set(entry["families"]) <= set(C.FAMILIES)


def test_100_percent_of_fields_are_populated_or_marked_and_no_url_is_invented():
    total = sum(len(C.SOURCE_FIELDS) for _ in C.SOURCE_CATALOGUE)
    ok = sum(_evidence_or_marker(e[f]) for e in C.SOURCE_CATALOGUE.values() for f in C.SOURCE_FIELDS)
    assert ok == total == len(C.SOURCE_CATALOGUE) * 19
    # every URL in the catalogue is one document 03 already records — none is invented here
    doc03 = (REPO / "docs/insar-city-digital-twin/03-data-source-catalogue.md").read_text(encoding="utf-8")
    for sid, e in C.SOURCE_CATALOGUE.items():
        for url in _URL.findall(" ".join(str(v) for v in e.values())):
            assert url.rstrip(").,;") in doc03, (sid, url)
    # a "NOT ACQUIRED" acquisition date for every infrastructure source: nothing was downloaded
    assert all(e["acquisition_date"].startswith(("NOT ACQUIRED", "NOT VERIFIED", "UNAVAILABLE")) for e in C.SOURCE_CATALOGUE.values())


def test_every_family_has_named_sources_and_bridges_have_two_independent_pathways():
    for fam in C.FAMILIES:
        assert C.family_sources(fam), fam
    bridge = C.PATHWAYS["bridge"]
    assert set(bridge) == {"observed_feature_candidate", "authoritative_register"}
    assert bridge["observed_feature_candidate"] == ("SRC-OSM-INF",)
    assert {"SRC-KENHA", "SRC-KURA", "SRC-KERRA", "SRC-COUNTY-INFRA", "SRC-RAIL-BRIDGE"} <= set(bridge["authoritative_register"])
    # the OSM pathway is blocked (ADR-0008, Owner authorisation); the register pathway is partner-dependent
    assert C.SOURCE_CATALOGUE["SRC-OSM-INF"]["acquisition_possible"].startswith("BLOCKED")
    assert all(C.SOURCE_CATALOGUE[s]["acquisition_possible"].startswith(("PARTNER-DEPENDENT", "NOT VERIFIED"))
               for s in bridge["authoritative_register"])
    # an observed feature is never a structural register record
    assert C.BRIDGE_EVIDENCE == {"authoritative_register": "structural_register_record",
                                 "observed_feature_candidate": "observed_feature_candidate"}
    assert set(C.BRIDGE_SUBTYPES.values()) == {"road", "railway", "pedestrian", "culvert", "other"}
    # building footprints and map services are no infrastructure source
    assert C.SOURCE_CATALOGUE["SRC-MICROSOFT"]["families"] == () and C.SOURCE_CATALOGUE["SRC-GOOGLE"]["families"] == ()
    assert "not a permission" in C.SOURCE_CATALOGUE["SRC-MICROSOFT"]["permitted_uses"]
    assert "scraping" in C.SOURCE_CATALOGUE["SRC-GOOGLE"]["acquisition_method"]


def test_the_explanation_of_a_family_without_data_names_its_pathways_and_never_says_no_infrastructure():
    for fam in C.FAMILIES:
        for iso in C.COUNTIES:
            d = C.default_state(fam, iso)
            assert "never 'no infrastructure'" in d["explanation"] and d["pathways"], (fam, iso)
    assert set(C.default_state("bridge", "KE-31")["pathways"]) == {"observed_feature_candidate", "authoritative_register"}


def test_document_03_lists_the_catalogue():
    doc03 = (REPO / "docs/insar-city-digital-twin/03-data-source-catalogue.md").read_text(encoding="utf-8")
    for sid in C.SOURCE_CATALOGUE:
        assert f"| {sid} |" in doc03, sid
