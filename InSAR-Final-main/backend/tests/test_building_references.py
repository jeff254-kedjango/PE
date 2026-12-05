"""M5.2 Workstream 2 — InSAR building records and the permanent building identity (`wsp_id`).

scripts/building_references.py exports one reference per building of the ACTIVE generation, applies
the twin's result into a side-file outside the sealed generation, and app/main.py serves `wsp_id`
additively. Asserted here: the bundle contract (shape, SHA-256, ids, generation, every point inside
its footprint), apply (linked only, refusals that write nothing, idempotence), and the API (wsp_id for
linked buildings only, every existing field and the binary bundle unchanged, a map of another
generation never used)."""
from __future__ import annotations

import hashlib
import importlib
import json
import re
import stat

import pyarrow.parquet as pq
import pytest
import shapely

from scripts import building_references as br
from scripts import datasets

from ._dataset_helpers import TEMPLATE_AOIS, make_generation, template  # noqa: F401 (template is a fixture)

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CANONICAL = re.compile(r"^wsp:[a-z_]+:[0-7][0-9A-HJKMNP-TV-Z]{25}$")
OTHER_GENERATION = "gen-20200101T000000000000Z-abcdef"


def wsp(i: int) -> str:
    """A canonical building identifier, distinct per i."""
    tail = "".join(_CROCKFORD[(i >> s) & 31] for s in (15, 10, 5, 0))
    return "wsp:building:01HZX3KQ8RM5T7V9W2Y4A6" + tail


def _sha(doc: dict, key: str) -> str:
    """The twin's canonical hash, written out independently of the module under test."""
    body = {k: v for k, v in doc.items() if k != key}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def result_doc(entries, generation_id, *, source_id="insar.building_id", dry_run=False) -> dict:
    """A `pe-identity-reference-result/1` as the twin writes it (twin/identity/references.py)."""
    results = [{"action": "link", "wsp_id": None, **e} for e in entries]
    counts: dict = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    doc = {"format": "pe-identity-reference-result/1", "bundle_sha256": "0" * 64, "source_id": source_id,
           "source_version": generation_id, "producer": "insar", "dry_run": dry_run, "replace": False,
           "references": len(results), "counts": counts, "changed": 0, "results": results}
    doc["result_sha256"] = _sha(doc, "result_sha256")
    return doc


@pytest.fixture(scope="module")
def shared(tmp_path_factory, template):
    """ONE data directory with an active 2-AOI generation for the whole module (never mutated: the
    identity side-file is removed around every test)."""
    d = tmp_path_factory.mktemp("identity-data")
    gen = make_generation(d, template, activate=True)
    return d, gen


@pytest.fixture
def data(shared):
    d, gen = shared

    def clean():
        for p in (d / br.IDENTITY_DIR).glob("*") if (d / br.IDENTITY_DIR).exists() else ():
            p.unlink()
    clean()
    yield d, gen
    clean()


def _generation_files(gen):
    return sorted((str(p.relative_to(gen)), p.stat().st_size, p.stat().st_mtime_ns) for p in gen.rglob("*") if p.is_file())


def _footprints(gen) -> dict:
    out = {}
    for code in TEMPLATE_AOIS:
        t = pq.read_table(gen / "parquet" / "buildings" / f"aoi={code}" / "data.parquet",
                          columns=["building_id", "geom_wkb"]).to_pydict()
        for bid, wkb in zip(t["building_id"], t["geom_wkb"]):
            out[(code, int(bid))] = shapely.from_wkb(wkb)
    return out


# ---- export --------------------------------------------------------------------------------------

def test_export_bundle_contract(data):
    d, gen = data
    before = _generation_files(gen)
    doc, stats = br.export_bundle(d)

    assert set(doc) == {"format", "source_id", "producer", "source_version", "actor", "references", "bundle_sha256"}
    assert doc["format"] == "pe-identity-reference-bundle/1"
    assert (doc["source_id"], doc["producer"]) == ("insar.building_id", "insar")
    assert doc["source_version"] == gen.name == datasets.read_pointer(d)["generation_id"]
    assert doc["actor"].strip()
    assert doc["bundle_sha256"] == _sha(doc, "bundle_sha256")

    footprints = _footprints(gen)
    refs = doc["references"]
    assert stats["point_method"] == "ST_PointOnSurface"
    assert stats["references"] == len(refs) and stats["generation_id"] == gen.name
    assert len(refs) + stats["skipped_no_interior_point"] + stats["skipped_unexportable_id"] == len(footprints)
    assert len(refs) > 0 and {r["external_id"].split(":")[1] for r in refs} == set(TEMPLATE_AOIS)
    keys = []
    for r in refs:
        assert set(r) == {"external_id", "action", "lon", "lat"} and r["action"] == "link"
        m = re.fullmatch(r"insar:([a-z0-9_]+):building:(0|[1-9][0-9]*)", r["external_id"])
        assert m, r["external_id"]
        key = (m.group(1), int(m.group(2)))
        keys.append(key)
        assert isinstance(r["lon"], float) and isinstance(r["lat"], float)
        assert round(r["lon"], 7) == r["lon"] and round(r["lat"], 7) == r["lat"]
        # the exported (rounded) point lies INSIDE this building's own footprint
        assert footprints[key].contains(shapely.Point(r["lon"], r["lat"])), r["external_id"]
    assert keys == sorted(keys) and len(set(keys)) == len(keys)        # deterministic order, each id once
    assert _generation_files(gen) == before                             # the sealed generation is untouched

    again, _ = br.export_bundle(d)
    assert again == doc                                                 # deterministic


def test_export_refuses_without_an_active_generation(tmp_path):
    with pytest.raises(br.Refused):
        br.export_bundle(tmp_path)
    out = tmp_path / "bundle.json"
    assert br.main(["--data-dir", str(tmp_path), "export", "--out", str(out)]) == 1
    assert not out.exists()


def test_cli_export_writes_a_private_file(data, tmp_path, capsys):
    d, gen = data
    out = tmp_path / "bundle.json"
    out.write_text("stale")
    out.chmod(0o644)
    assert br.main(["--data-dir", str(d), "export", "--out", str(out)]) == 0
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    doc = json.loads(out.read_text())
    assert doc["bundle_sha256"] == _sha(doc, "bundle_sha256") and doc["source_version"] == gen.name
    summary = json.loads(capsys.readouterr().out)
    assert summary["references"] == len(doc["references"]) and summary["bundle_sha256"] == doc["bundle_sha256"]


# ---- apply ---------------------------------------------------------------------------------------

def _mixed_entries(d):
    """Every outcome class over the first buildings of the exported bundle, plus ids this generation
    does not have."""
    refs = br.export_bundle(d)[0]["references"]
    ids = [r["external_id"] for r in refs[:12]]
    entries = [
        {"external_id": ids[0], "status": "linked", "wsp_id": wsp(0)},
        {"external_id": ids[1], "status": "already_linked", "wsp_id": wsp(1)},
        {"external_id": ids[2], "status": "refreshed", "wsp_id": wsp(2)},
        {"external_id": ids[3], "status": "relinked", "wsp_id": wsp(3)},
        {"external_id": ids[4], "status": "linked", "wsp_id": wsp(0)},              # two records, one building
        {"external_id": ids[5], "status": "unresolved", "reason": "the point lies in no active building footprint"},
        {"external_id": ids[6], "status": "ambiguous", "candidates": [wsp(7), wsp(8)]},
        {"external_id": ids[7], "status": "conflict", "open_reference": wsp(9), "requested": wsp(10)},
        {"external_id": ids[8], "status": "invalid", "reason": "…"},
        {"external_id": ids[9], "status": "linked", "wsp_id": "wsp:building:01hzx3kq8rm5t7v9w2y4a60000"},  # not canonical
        {"external_id": ids[10], "status": "linked", "wsp_id": None},
        {"external_id": ids[11], "action": "unlink", "status": "not_linked"},
        {"external_id": "insar:huruma:building:99999999", "status": "linked", "wsp_id": wsp(11)},   # no such building
        {"external_id": "insar:nowhere:building:0", "status": "linked", "wsp_id": wsp(12)},         # no such AOI
        {"external_id": "insar:huruma:building:007", "status": "linked", "wsp_id": wsp(13)},        # not a native id
    ]
    return ids, entries


def _key(external_id: str) -> str:
    _, aoi, _, n = external_id.split(":")
    return f"{aoi}:{n}"


def test_apply_writes_linked_entries_only(data):
    d, gen = data
    before = _generation_files(gen)
    ids, entries = _mixed_entries(d)
    doc = result_doc(entries, gen.name)
    summary = br.apply_result(doc, d)

    path = d / "identity" / f"{gen.name}.json"
    assert summary["out"] == str(path) and path.parent != gen and gen not in path.parents
    m = json.loads(path.read_text())
    assert set(m) == {"format", "generation_id", "result_sha256", "links", "counts"}
    assert m["format"] == "pe-insar-identity-map/1" and m["generation_id"] == gen.name
    assert m["result_sha256"] == doc["result_sha256"]
    assert m["links"] == {_key(ids[0]): wsp(0), _key(ids[1]): wsp(1), _key(ids[2]): wsp(2), _key(ids[3]): wsp(3),
                          _key(ids[4]): wsp(0)}
    assert all(_CANONICAL.match(v) for v in m["links"].values())
    assert m["counts"] == {"linked": 2, "already_linked": 1, "refreshed": 1, "relinked": 1, "unresolved": 1,
                           "ambiguous": 1, "conflict": 1, "invalid": 3, "not_linked": 1}
    # a conflict's open reference, an ambiguous candidate, a requested building: none of them is a link
    assert not {wsp(i) for i in (7, 8, 9, 10, 11, 12, 13)} & set(m["links"].values())
    assert summary["links"] == 5 and summary["rejected_non_canonical_wsp_id"] == 2
    assert summary["skipped_unknown_buildings"] == 3 and summary["entries"] == len(entries)
    assert not list(path.parent.glob(".*"))                             # no temporary file left behind
    assert _generation_files(gen) == before                             # the sealed generation is untouched

    links, why = br.load_identity_map(d, gen.name)
    assert why is None and len(links) == 5
    aoi, n = _key(ids[0]).split(":")
    assert links[(aoi, int(n))] == wsp(0)


def test_apply_twice_produces_the_same_file(data):
    d, gen = data
    doc = result_doc(_mixed_entries(d)[1], gen.name)
    first = br.apply_result(doc, d)
    path = d / "identity" / f"{gen.name}.json"
    raw, mtime = path.read_bytes(), path.stat().st_mtime_ns
    second = br.apply_result(doc, d)
    assert path.read_bytes() == raw and path.stat().st_mtime_ns == mtime
    assert first["file_changed"] is True and second["file_changed"] is False
    assert {k: v for k, v in second.items() if k != "file_changed"} == {k: v for k, v in first.items() if k != "file_changed"}


def _refused(d, gen, doc):
    with pytest.raises(br.Refused):
        br.apply_result(doc, d)
    assert not (d / "identity" / f"{gen.name}.json").exists()
    assert not list((d / "identity").glob("*")) if (d / "identity").exists() else True


def test_apply_refuses_another_generation(data):
    d, gen = data
    ids, _ = _mixed_entries(d)
    _refused(d, gen, result_doc([{"external_id": ids[0], "status": "linked", "wsp_id": wsp(0)}], OTHER_GENERATION))
    _refused(d, gen, result_doc([{"external_id": ids[0], "status": "linked", "wsp_id": wsp(0)}], "UNKNOWN"))


def test_apply_refuses_tampered_wrong_source_dry_run_and_malformed(data):
    d, gen = data
    ids, _ = _mixed_entries(d)
    one = [{"external_id": ids[0], "status": "linked", "wsp_id": wsp(0)}]

    doc = result_doc(one, gen.name)
    doc["results"][0]["wsp_id"] = wsp(1)                                # edited after the twin wrote it
    _refused(d, gen, doc)
    doc = result_doc(one, gen.name)
    doc["source_version"] = gen.name + "x"
    _refused(d, gen, doc)
    _refused(d, gen, {k: v for k, v in result_doc(one, gen.name).items() if k != "result_sha256"})
    for source in ("commerce.shop", "weespas.property", None):
        _refused(d, gen, result_doc(one, gen.name, source_id=source))
    _refused(d, gen, result_doc(one, gen.name, dry_run=True))
    doc = result_doc(one, gen.name)
    doc["format"] = "pe-identity-reference-bundle/1"
    doc["result_sha256"] = _sha(doc, "result_sha256")
    _refused(d, gen, doc)
    _refused(d, gen, result_doc(one + [{"external_id": ids[1], "status": "nearest", "wsp_id": wsp(1)}], gen.name))
    _refused(d, gen, result_doc(one + one, gen.name))


def test_cli_apply(data, tmp_path, capsys):
    d, gen = data
    ids, entries = _mixed_entries(d)
    good = tmp_path / "result.json"
    good.write_text(json.dumps(result_doc(entries, gen.name)))
    bad = tmp_path / "tampered.json"
    doc = result_doc(entries, gen.name)
    doc["results"][5]["status"] = "linked"
    doc["results"][5]["wsp_id"] = wsp(20)
    bad.write_text(json.dumps(doc))

    assert br.main(["--data-dir", str(d), "apply", str(bad)]) == 1
    assert br.main(["--data-dir", str(d), "apply", str(tmp_path / "absent.json")]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "ERROR" in captured.err
    assert not (d / "identity" / f"{gen.name}.json").exists()

    assert br.main(["--data-dir", str(d), "apply", str(good)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["links"] == 5 and summary["generation_id"] == gen.name
    assert len(json.loads((d / "identity" / f"{gen.name}.json").read_text())["links"]) == 5


@pytest.mark.parametrize("content, why", [
    (b"{not json", "not valid JSON"),
    (b"[]", "not a pe-insar-identity-map/1"),
    (json.dumps({"format": "pe-insar-identity-map/1", "generation_id": OTHER_GENERATION, "result_sha256": "0" * 64,
                 "links": {"huruma:0": wsp(0)}, "counts": {}}).encode(), "another generation"),
    (b'{"format":"pe-insar-identity-map/1","generation_id":"GEN","links":{"huruma:0":"wsp:building:nope"}}', "malformed"),
    (b'{"format":"pe-insar-identity-map/1","generation_id":"GEN","links":{"huruma-0":"WSP"}}', "malformed"),
])
def test_unusable_map_is_no_identities(data, content, why):
    d, gen = data
    (d / "identity").mkdir(exist_ok=True)
    (d / "identity" / f"{gen.name}.json").write_bytes(
        content.replace(b'"GEN"', json.dumps(gen.name).encode()).replace(b'"WSP"', json.dumps(wsp(0)).encode()))
    links, note = br.load_identity_map(d, gen.name)
    assert links == {} and why in note


def test_absent_map_is_no_identities(data):
    d, gen = data
    assert br.load_identity_map(d, gen.name) == ({}, "no identity map")
    assert br.load_identity_map(d, "../../etc")[0] == {}                # never a path outside data/identity


# ---- API -----------------------------------------------------------------------------------------

def _client(monkeypatch, d):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))
    for var in ("INSAR_ENV", "INSAR_JWT_PUBLIC_KEY", "INSAR_JWT_PUBLIC_KEY_PATH", "REDIS_URL"):
        monkeypatch.delenv(var, raising=False)
    from app import config, main
    importlib.reload(config)
    importlib.reload(main)
    return TestClient(main.app)


def _snapshot(client) -> dict:
    """Every building response of both AOIs (raw bytes), the bundles and the dataset state."""
    out = {"health": client.get("/health/dataset").json()}
    for a in client.get("/aois").json():
        code, (minlon, minlat, maxlon, maxlat) = a["aoi_code"], a["bbox"]
        q = f"aoi={code}&minlon={minlon}&minlat={minlat}&maxlon={maxlon}&maxlat={maxlat}&limit=20000"
        r = client.get(f"/buildings?{q}")
        assert r.status_code == 200
        buildings = sorted(r.json(), key=lambda b: b["building_id"])
        ts = client.get(f"/buildings/{buildings[0]['building_id']}/timeseries?aoi={code}")
        assert ts.status_code == 200
        at = client.get(f"/buildings/at-date?{q}&obs_date={ts.json()['series'][-1]['date']}")
        assert at.status_code == 200
        bundle = client.get(f"/aoi/{code}/bundle")
        assert bundle.status_code == 200
        out[code] = {"buildings": buildings, "at_date": sorted(at.json(), key=lambda b: b["building_id"]),
                     "timeseries": {b["building_id"]: client.get(f"/buildings/{b['building_id']}/timeseries?aoi={code}").json()
                                    for b in buildings[:3]},
                     "bundle": bundle.content, "etag": bundle.headers["etag"]}
    return out


def _decode_bundle(payload: bytes):
    import struct
    import numpy as np
    (hlen,) = struct.unpack("<I", payload[:4])
    header = json.loads(payload[4:4 + hlen])
    body = payload[4 + hlen:]
    return header, {a["name"]: np.frombuffer(body[a["offset"]:a["offset"] + a["length"]], dtype="<" + a["dtype"])
                    for a in header["arrays"]}


def _without_wsp(rows):
    if isinstance(rows, dict):
        return json.dumps({k: v for k, v in rows.items() if k != "wsp_id"}, sort_keys=True)
    return [json.dumps({k: v for k, v in r.items() if k != "wsp_id"}, sort_keys=True) for r in rows]


def test_api_serves_wsp_id_additively_and_changes_nothing_else(data, monkeypatch):
    d, gen = data
    with _client(monkeypatch, d) as client:
        base = _snapshot(client)
    assert base["health"]["identity_links"] == 0 and base["health"]["data_ready"]
    for code in TEMPLATE_AOIS:
        assert all("wsp_id" in b and b["wsp_id"] is None for b in base[code]["buildings"])
        assert all(b["wsp_id"] is None for b in base[code]["at_date"])
        assert all(t["wsp_id"] is None for t in base[code]["timeseries"].values())

    # link the first two buildings of every AOI (to ONE building identity each pair differs), leave the third unresolved
    entries, expect = [], {}
    for i, code in enumerate(TEMPLATE_AOIS):
        b = [x["building_id"] for x in base[code]["buildings"][:3]]
        entries += [{"external_id": f"insar:{code}:building:{b[0]}", "status": "linked", "wsp_id": wsp(100 + i)},
                    {"external_id": f"insar:{code}:building:{b[1]}", "status": "already_linked", "wsp_id": wsp(200 + i)},
                    {"external_id": f"insar:{code}:building:{b[2]}", "status": "unresolved"}]
        expect[code] = {b[0]: wsp(100 + i), b[1]: wsp(200 + i)}
    br.apply_result(result_doc(entries, gen.name), d)

    with _client(monkeypatch, d) as client:
        linked = _snapshot(client)
    assert linked["health"]["identity_links"] == 2 * len(TEMPLATE_AOIS)
    assert {k: v for k, v in linked["health"].items() if k not in ("identity_links", "startup_ms", "startup_validation")} \
        == {k: v for k, v in base["health"].items() if k not in ("identity_links", "startup_ms", "startup_validation")}
    for code in TEMPLATE_AOIS:
        for kind in ("buildings", "at_date"):
            got = {b["building_id"]: b["wsp_id"] for b in linked[code][kind]}
            assert {k: v for k, v in got.items() if v is not None} == expect[code]     # linked → wsp_id, others null
            # every existing field and value — geometry, measurements — is identical with and without a map
            assert _without_wsp(linked[code][kind]) == _without_wsp(base[code][kind])
        for bid, ts in linked[code]["timeseries"].items():
            assert ts["wsp_id"] == expect[code].get(bid)
            assert ts["building_id"] == bid                                            # the native id is unchanged
            assert _without_wsp(ts) == _without_wsp(base[code]["timeseries"][bid])
        # The risk-map bundle carries the canonical identity since 2026-12-05 (it was keyed by building_id only):
        # with the map, ONLY its identity changes — every other array and header field is byte-identical — and
        # the ETag changes with it, so a client never keeps a bundle without the identities.
        h0, a0 = _decode_bundle(base[code]["bundle"])
        h1, a1 = _decode_bundle(linked[code]["bundle"])
        assert {k: v for k, v in h0.items() if k not in ("identity", "arrays")} \
            == {k: v for k, v in h1.items() if k not in ("identity", "arrays")}
        assert set(a0) == set(a1) and all(a0[n].tobytes() == a1[n].tobytes() for n in a0 if n != "wsp_index")
        assert (a0["wsp_index"] == -1).all() and h0["identity"]["wsp_ids"] == [] and h0["identity"]["linked"] == 0
        got = {int(bid): h1["identity"]["wsp_ids"][k] for bid, k in zip(a1["building_id"], a1["wsp_index"]) if k >= 0}
        assert got == expect[code] and h1["identity"]["lifecycle_checked"] is False
        assert h1["identity"]["unresolved"] == len(a1["building_id"]) - 2
        assert linked[code]["etag"] != base[code]["etag"]


def test_api_ignores_a_map_of_another_generation_and_a_corrupt_map(data, monkeypatch, capsys):
    d, gen = data
    with _client(monkeypatch, d) as client:
        first = client.get("/aois").json()[0]
        code, (minlon, minlat, maxlon, maxlat) = first["aoi_code"], first["bbox"]
        url = f"/buildings?aoi={code}&minlon={minlon}&minlat={minlat}&maxlon={maxlon}&maxlat={maxlat}&limit=5"
        bid = client.get(url).json()[0]["building_id"]
    foreign = {"format": "pe-insar-identity-map/1", "generation_id": OTHER_GENERATION, "result_sha256": "0" * 64,
               "links": {f"{code}:{bid}": wsp(1)}, "counts": {"linked": 1}}
    (d / "identity").mkdir(exist_ok=True)
    for content in (json.dumps(foreign).encode(), b"\x00garbage"):
        # under the active generation's own file name, and (for the first) also under its own name
        (d / "identity" / f"{gen.name}.json").write_bytes(content)
        (d / "identity" / f"{OTHER_GENERATION}.json").write_bytes(json.dumps(foreign).encode())
        capsys.readouterr()
        with _client(monkeypatch, d) as client:                                        # startup does not fail
            assert client.get("/health/dataset").json()["identity_links"] == 0
            assert all(b["wsp_id"] is None for b in client.get(url).json())
            assert client.get(f"/buildings/{bid}/timeseries?aoi={code}").json()["wsp_id"] is None
        assert "building identities: 0 linked (" in capsys.readouterr().out            # one line says why


def test_links_do_not_survive_a_new_generation(tmp_path, template, monkeypatch):
    """building_id is generation-scoped: after another generation is activated the old map is never
    used, and the old result is refused."""
    d = tmp_path / "data"
    d.mkdir()
    old = make_generation(d, template, activate=True)
    ref = br.export_bundle(d)[0]["references"][0]
    doc = result_doc([{"external_id": ref["external_id"], "status": "linked", "wsp_id": wsp(1)}], old.name)
    assert br.apply_result(doc, d)["links"] == 1

    new = make_generation(d, template, activate=True)
    assert new.name != old.name and br.export_bundle(d)[0]["source_version"] == new.name
    with pytest.raises(br.Refused):
        br.apply_result(doc, d)
    assert not (d / "identity" / f"{new.name}.json").exists()
    assert (d / "identity" / f"{old.name}.json").exists()                              # kept for a rollback
    with _client(monkeypatch, d) as client:
        state = client.get("/health/dataset").json()
        assert state["loaded_generation_id"] == new.name and state["identity_links"] == 0
        _, aoi, _, n = ref["external_id"].split(":")
        assert client.get(f"/buildings/{n}/timeseries?aoi={aoi}").json()["wsp_id"] is None
