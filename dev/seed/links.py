"""Phase "links" (Commerce virtualenv): the seeded shops become LINKED to development buildings — by the REAL
reference workflow, never by the seeder.

    1. Commerce exports the shop references      python -m PE.commerce.scripts.building_references export
       (services/building_identity.export_bundle: shop id, stored point, source_state) — on the references purpose
       credential where one is configured (OD-28);
    2. the bundle is narrowed to the SEEDED shops (the ones recorded in synthetic_provenance): the seeder never sends
       a shop it did not create into a round. Nothing else of the bundle changes; its hash is recomputed with
       Commerce's own function;
    3. the Twin resolves it                      python -m PE.twin.identity link-references   (twin_worker)
       (twin/identity/references.py: a point inside EXACTLY ONE active building footprint is `linked`; no footprint →
       `unresolved`; several → `ambiguous`; there is no nearest-building rule — proximity never links);
    4. Commerce applies the `pe-identity-reference-result/1`
                                                 python -m PE.commerce.scripts.building_references apply
       (services/building_identity.apply_result: the existing acceptance path — a first link of a shop needs no
       reviewer; a change to an ESTABLISHED building would be reported for a designated reviewer and is never forced
       here; no reviewer is designated and no Owner decision is created by the seeder).

What the seeder itself writes: for every seeded shop the workflow linked to a DEVELOPMENT identity (the twin says so:
origin `simulated`, the development attribute naming the shop's own placement candidate) one ``synthetic_provenance``
row of kind ``shop_building_link`` — the label that this link is development data. ``shops.wsp_id`` and
``shops.building_identity_status`` are written by step 4 alone.

A rerun is a new round: the twin answers `already_linked`, Commerce stores nothing new (apply_result is idempotent).
"""
from __future__ import annotations

import json
import os
import subprocess  # nosec B404 — the two services' own command lines, list argv
import sys
import time
from pathlib import Path

from PE.dev.seed import safety
from PE.dev.seed.config import COUNTIES

ENTITY = "building_links"
REPO = Path(__file__).resolve().parents[2]


def _import_root() -> str:
    import PE
    return str(Path(list(PE.__path__)[0]).parent)


def _twin_python(env) -> str:
    return env.twin_python or str(REPO / ".ci-work" / "venvs" / "twin" / "bin" / "python")


def _base_env() -> dict:
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "PGPASSFILE", "TMPDIR", "PE_TMP")
    out = {k: os.environ[k] for k in keep if os.environ.get(k)}
    out.update(PYTHONPATH=_import_root(), PYTHONDONTWRITEBYTECODE="1")
    return out


def commerce_cli_env(env) -> dict:
    """Commerce settings for the building_references command line — development, inert providers."""
    out = _base_env()
    out.update(DATABASE_URL=env.commerce_url, COMMERCE_ENV="development", DATABASE_SCHEMA_STARTUP="verify",
               SESSION_AUTHORITY_MODE="disabled", PAYMENT_RAIL="stub", ETIMS_ENABLED="false",
               REDIS_URL=safety.redis_url_checked(env.redis_url) or "redis://127.0.0.1:9/3")
    if env.commerce_references_url:
        ref = safety.parse_target("commerce", env.commerce_references_url)
        app = safety.parse_target("commerce", env.commerce_url)
        if (ref.host, ref.port, ref.database) != (app.host, app.port, app.database):
            raise safety.Refused("the Commerce references URL must name the same database as the Commerce target")
        safety.refuse_for_apply(ref, env)
        out["COMMERCE_REFERENCES_DATABASE_URL"] = env.commerce_references_url
    return out


def _run(cmd, env, timeout=6 * 3600):
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, check=False)  # nosec B603


def _json_tail(text: str) -> dict:
    """The JSON document a command printed (it may be preceded by log lines)."""
    start = text.find("{")
    try:
        return json.loads(text[start:]) if start >= 0 else {}
    except ValueError:
        return {}


def execute(env, layout, m, *, dev, plan_path: str, run_id: str, log=print) -> dict:
    from PE.dev.seed import identities
    from PE.dev.seed.commerce import configure_commerce_env, shop_id
    started = time.monotonic()
    safety.refuse_production()
    configure_commerce_env(env)                          # Commerce settings are read at import: development, inert
    from PE.commerce.services import building_identity as BI   # its formats and hash only; the CLI does the work
    safety.install_network_guard()
    identities.check_target(env)                         # the twin write target: marker, opt-in, login, same database
    tenv = {**_base_env(), **identities.twin_env(env)}
    cenv = commerce_cli_env(env)
    m.start()
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    by_g = {s["g"]: s for s in plan["shops"]}
    sids = {g: shop_id(*layout.shop_of(g)) for g in by_g}
    county_of = {sids[g]: by_g[g]["county"] for g in by_g}
    for county in COUNTIES:
        n = sum(1 for c in county_of.values() if c == county)
        m.set_plan(ENTITY, county, n, n)

    def shop_rows() -> dict:
        out, keys = {}, list(sids.values())
        for lo in range(0, len(keys), 5000):
            for r in dev.read("SELECT id, location_status, wsp_id, building_identity_status FROM shops "
                              "WHERE id = ANY(:ids)", {"ids": keys[lo:lo + 5000]}):
                out[r[0]] = r
        return out

    seeded = set()
    keys = list(sids.values())
    for lo in range(0, len(keys), 5000):
        seeded |= {r[0] for r in dev.read("SELECT entity_id FROM synthetic_provenance WHERE entity_kind = 'shop' "
                                          "AND entity_id = ANY(:ids)", {"ids": keys[lo:lo + 5000]})}
    before = shop_rows()
    work = Path(m.path).parent / "reference-round"
    work.mkdir(parents=True, exist_ok=True)
    os.chmod(work, 0o700)
    exported, bundle_path, result_path = work / "bundle-exported.json", work / "bundle.json", work / "result.json"
    timings: dict = {}
    py = sys.executable

    # 1. Commerce exports
    t0 = time.monotonic()
    r = _run([py, "-m", "PE.commerce.scripts.building_references", "export", "--out", str(exported)], cenv)
    timings["export_s"] = round(time.monotonic() - t0, 2)
    if r.returncode != 0:
        raise RuntimeError(f"building_references export failed ({r.returncode}): {r.stderr[-1500:]}")
    export_summary = _json_tail(r.stdout)
    # 2. only the seeded shops go into the round
    doc = json.loads(exported.read_text(encoding="utf-8"))
    if doc.get("format") != BI.BUNDLE_FORMAT or doc.get("bundle_sha256") != BI.body_sha256(doc, "bundle_sha256"):
        raise RuntimeError("the exported bundle does not verify")
    total = len(doc["references"])
    doc["references"] = [x for x in doc["references"] if x["external_id"] in seeded]
    doc["actor"] = BI.EXPORT_ACTOR + " (pe-dev-seed: seeded shops only)"
    doc["bundle_sha256"] = BI.body_sha256(doc, "bundle_sha256")
    BI.write_private(bundle_path, doc)
    exported.unlink()
    # 3. the Twin resolves
    t0 = time.monotonic()
    r = _run([_twin_python(env), "-m", "PE.twin.identity", "link-references", str(bundle_path), "--out",
              str(result_path)], tenv)
    timings["twin_resolve_s"] = round(time.monotonic() - t0, 2)
    if r.returncode != 0:
        raise RuntimeError(f"twin link-references failed ({r.returncode}): {r.stderr[-1500:]}")
    twin_summary = _json_tail(r.stdout)
    # 4. Commerce applies (0 = complete, 3 = partial: a shop's point changed after the export — never forced)
    t0 = time.monotonic()
    r = _run([py, "-m", "PE.commerce.scripts.building_references", "apply", str(result_path)], cenv)
    timings["apply_s"] = round(time.monotonic() - t0, 2)
    if r.returncode not in (0, 3):
        raise RuntimeError(f"building_references apply failed ({r.returncode}): {r.stderr[-1500:]}")
    apply_summary = _json_tail(r.stdout)

    # what the workflow established — read back, and checked against the twin (read-only)
    after = shop_rows()
    linked = {sid: row[2] for sid, row in after.items() if row[3] == BI.LINKED and row[2]}
    development = _development_identities(env, sorted(set(linked.values())))
    placed = {}
    for lo in range(0, len(keys), 5000):
        for row in dev.read("SELECT shop_id, candidate_id FROM dev_shop_placements WHERE shop_id = ANY(:ids)",
                            {"ids": keys[lo:lo + 5000]}):
            placed[row[0]] = row[1]
    dev_links, not_development, other_building = [], 0, 0
    for sid, wsp in linked.items():
        cand = development.get(wsp)
        if cand is None:
            not_development += 1                         # linked, but not to a development identity: never labelled one
            continue
        if placed.get(sid) != cand:
            other_building += 1                          # a development building, but not the one it was placed in
        dev_links.append(sid)
    inserted = dev.provenance("shop_building_link", dev_links)
    dev_set = set(dev_links)
    for sid in sids.values():
        county, row = county_of[sid], after.get(sid)
        if row is None:
            m.count(ENTITY, county, "skipped", reason="shop not available")
        elif sid in dev_set:
            was = before.get(sid)
            m.count(ENTITY, county, "already_present" if was is not None and was[3] == BI.LINKED and was[2] == row[2]
                    else "created")
        elif sid not in seeded:
            m.count(ENTITY, county, "skipped", reason="shop carries no seed provenance (not sent into the round)")
        else:
            m.count(ENTITY, county, "blocked", reason=f"not linked by the workflow: {row[3] or 'unchecked'}",
                    example=sid)
    by_status: dict = {}
    for row in after.values():
        by_status[row[3] or "unchecked"] = by_status.get(row[3] or "unchecked", 0) + 1
    buildings: dict = {}
    for sid in dev_links:
        buildings.setdefault(linked[sid], []).append(sid)
    biz = {}
    for lo in range(0, len(keys), 5000):
        for row in dev.read("SELECT id, business_id FROM shops WHERE id = ANY(:ids)", {"ids": keys[lo:lo + 5000]}):
            biz[row[0]] = row[1]
    multi = [v for v in buildings.values() if len(v) > 1]
    m.note("reference_round", {
        "workflow": "commerce export → twin link-references → commerce apply (pe-identity-reference-result/1)",
        "exported_references": total, "sent_seeded_references": len(doc["references"]),
        "export": {k: export_summary.get(k) for k in ("references", "skipped_unexportable", "source_id")},
        "twin": {k: twin_summary.get(k) for k in ("references", "counts", "changed", "dry_run", "result_sha256")},
        "apply": {k: apply_summary.get(k) for k in ("status", "applied_entries", "counts", "changed", "unchanged",
                                                    "skipped_stale", "skipped_unknown_shops", "review_required",
                                                    "reviews_opened", "rejected_non_canonical_wsp_id")},
        "apply_exit": r.returncode, "timings": timings,
        "references_credential": "commerce_references (purpose credential)" if env.commerce_references_url
        else "DATABASE_URL (development fallback of tenancy.purpose_session)"})
    m.note("development_links", {
        "label": "development link — a seeded shop linked by the reference workflow to a DEVELOPMENT building "
                 "identity (twin origin simulated; not a real-data admission); never a genuine linked shop",
        "seeded_shops": len(sids), "shops_by_building_identity_status": dict(sorted(by_status.items())),
        "linked_to_development_identity": len(dev_links), "linked_to_other_identity": not_development,
        "linked_to_a_development_building_other_than_its_placement": other_building,
        "provenance_rows_inserted": inserted,
        "buildings_with_linked_shops": len(buildings), "buildings_with_several_shops": len(multi),
        "buildings_with_several_businesses": sum(1 for v in multi if len({biz.get(s) for s in v}) > 1),
        "max_shops_in_one_building": max((len(v) for v in buildings.values()), default=0),
        "shops_wsp_id_written_by": "services/building_identity.apply_result (the reference workflow) only"})
    from PE.dev.seed import verify
    m.note("placement_verification", verify.placements(env, dev, layout, plan_path))
    m.note("links_seconds", round(time.monotonic() - started, 1))
    m.note("tripwire", safety.TRIPWIRE.report())
    m.finish()
    log(f"links: {len(dev_links)} of {len(sids)} seeded shops linked to development identities "
        f"({len(multi)} buildings with several shops)")
    return m.data


def _development_identities(env, wsp_ids: list) -> dict:
    """wsp_id → the M4 candidate_id its DEVELOPMENT identity stands for (read-only on the twin). An identity that is
    not simulated, or carries no development attribute, is not in the result."""
    out: dict = {}
    if not wsp_ids:
        return out
    from sqlalchemy import text
    with safety.ReadOnly(safety.parse_target("twin", env.twin_url)) as tw:
        for lo in range(0, len(wsp_ids), 2000):
            rows = tw.conn.execute(text(
                "SELECT s.wsp_id, x.value ->> 'candidate_id' FROM asset s JOIN attribute_assertion x "
                "ON x.asset_uid = s.asset_uid AND x.attribute = 'development_m4_candidate' AND x.superseded_at IS NULL "
                "WHERE s.wsp_id = ANY(:ids) AND s.kind = 'building' AND s.origin_class = 'simulated' "
                "AND s.status = 'active'"), {"ids": wsp_ids[lo:lo + 2000]}).all()
            for wsp, cand in rows:
                out.setdefault(wsp, cand)
    return out
