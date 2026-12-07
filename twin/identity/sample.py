"""A deterministic, stratified SAMPLE of a complete M4 run, written as a run directory of its own so that it is
imported by exactly the same code as a full run.

    core      at least `candidates` candidate groups, drawn per stratum (county × source combination × M4 candidate
              status) by the smallest hash of (seed, candidate_id): every stratum with candidates is represented
    closure   every pair M4 evaluated that touches a core footprint is kept; the candidates at the other end of
              those pairs are added whole (context candidates), so every reference inside the sample resolves
    plus      a hash-drawn share of footprints excluded below the minimum area and of occurrences outside the
              processing extent, and every rejected record — so every disposition is represented

For the CORE candidates the members and the pair evidence are complete. A context candidate has all its members
but only the pairs whose two ends are in the sample; the number of pairs left out for that reason is recorded.
The sample has its own run identity (`<parent>+sample-<hash>`, subset_of = parent): importing it never passes for
an import of the inventory, and the database refuses to admit anything of a sample under a production policy.
The parent run directory is only read.
"""
from __future__ import annotations

import copy
import hashlib
import json
import shutil
from pathlib import Path

from ..inventory.engine import export_parquet
from .datasets import unsafe_file_columns
from .importer import Refused, _q, open_duck, read_manifest

METHOD = "pe-m5-sample/1"


def build_sample(run_dir: Path, out_dir: Path, *, candidates: int = 100_000, seed: str = "m5.1", min_per_stratum: int = 50,
                 excluded_per_source: int = 2_000, outside_per_source: int = 5_000, memory_limit: str = "2GB",
                 threads: int = 4, log=print) -> dict:
    run_dir, out_dir = Path(run_dir), Path(out_dir)
    manifest, msha = read_manifest(run_dir)
    if manifest.get("sample"):
        raise Refused("the run directory is itself a sample")
    if out_dir.exists() and any(out_dir.iterdir()):
        raise Refused(f"{out_dir} exists and is not empty")
    if run_dir.resolve() in out_dir.resolve().parents or out_dir.resolve() == run_dir.resolve():
        raise Refused("the sample must not be written inside the run directory")
    out_dir.mkdir(parents=True, exist_ok=True)
    parent = manifest["processing_run_id"]
    spec = {"method": METHOD, "seed": seed, "candidates": int(candidates), "min_per_stratum": int(min_per_stratum),
            "excluded_per_source": int(excluded_per_source), "outside_per_source": int(outside_per_source)}
    sample_id = f"{parent}+sample-" + hashlib.sha256(json.dumps({"parent": parent, "parent_manifest": msha, **spec},
                                                                sort_keys=True).encode()).hexdigest()[:12]
    con = open_duck(memory_limit, threads)
    con.execute(f"SET temp_directory = '{_q(out_dir / '.tmp')}'")
    r = _q(run_dir)
    h = f"md5('{_q(seed)}' || '|' || "          # deterministic order within a stratum
    try:
        con.execute(f"""CREATE TABLE cand AS SELECT candidate_id, county_key, candidate_status,
                               array_to_string(member_sources, '+') AS sources
                          FROM read_parquet('{r}/inventory/building_candidates/*.parquet')""")   # nosec B608  # DuckDB statement; only `r` is the run directory path with quotes doubled by _q, inside a string literal
        con.execute(f"CREATE TABLE mem AS SELECT candidate_id, footprint_id FROM read_parquet('{r}/inventory/candidate_members/*.parquet')")   # nosec B608  # DuckDB statement; only `r` is the run directory path with quotes doubled by _q, inside a string literal
        total = con.execute("SELECT count(*) FROM cand").fetchone()[0]
        con.execute(f"""CREATE TABLE core AS
            SELECT candidate_id, county_key, sources, candidate_status FROM (
                SELECT *, row_number() OVER (PARTITION BY county_key, sources, candidate_status ORDER BY {h}candidate_id), candidate_id) AS k,
                       count(*) OVER (PARTITION BY county_key, sources, candidate_status) AS n FROM cand)
             WHERE k <= least(n, greatest({int(min_per_stratum)}, ceil({int(candidates)} * n / {total}::DOUBLE)))""")   # nosec B608  # DuckDB statement; `h` is a digest of '<seed quoted by _q>' || …, the three numbers are int()/a count(*) result
        con.execute("CREATE TABLE core_fp AS SELECT footprint_id FROM mem SEMI JOIN core USING (candidate_id)")
        con.execute(f"""CREATE TABLE touch AS SELECT pair_id, a_footprint_id, b_footprint_id
                          FROM read_parquet('{r}/diagnostics/match_pairs/*.parquet') p
                         WHERE a_footprint_id IN (SELECT footprint_id FROM core_fp) OR b_footprint_id IN (SELECT footprint_id FROM core_fp)""")   # nosec B608  # DuckDB statement; only `r` is the run directory path with quotes doubled by _q, inside a string literal
        con.execute("""CREATE TABLE ctx AS SELECT DISTINCT m.candidate_id FROM mem m
                        WHERE m.footprint_id IN (SELECT a_footprint_id FROM touch UNION SELECT b_footprint_id FROM touch)
                          AND m.candidate_id NOT IN (SELECT candidate_id FROM core)""")
        con.execute("CREATE TABLE s_cand AS SELECT candidate_id FROM core UNION SELECT candidate_id FROM ctx")
        con.execute("CREATE TABLE s_fp AS SELECT footprint_id FROM mem SEMI JOIN s_cand USING (candidate_id)")
        con.execute(f"""INSERT INTO s_fp SELECT footprint_id FROM (
                            SELECT footprint_id, row_number() OVER (PARTITION BY source_key ORDER BY {h}footprint_id), footprint_id) AS k
                              FROM read_parquet('{r}/inventory/source_footprints/*/*.parquet') WHERE status = 'excluded')
                         WHERE k <= {int(excluded_per_source)}""")   # nosec B608  # DuckDB statement; `r` is the run directory path with quotes doubled by _q, `h` is a digest of '<seed quoted by _q>' || …, the limit is int()
        con.execute(f"""CREATE TABLE s_pair AS SELECT pair_id FROM read_parquet('{r}/diagnostics/match_pairs/*.parquet')
                         WHERE a_footprint_id IN (SELECT footprint_id FROM s_fp) AND b_footprint_id IN (SELECT footprint_id FROM s_fp)""")   # nosec B608  # DuckDB statement; only `r` is the run directory path with quotes doubled by _q, inside a string literal
        left_out = con.execute(f"""SELECT count(*) FROM read_parquet('{r}/diagnostics/match_pairs/*.parquet')
                                    WHERE (a_footprint_id IN (SELECT footprint_id FROM s_fp)) <> (b_footprint_id IN (SELECT footprint_id FROM s_fp))""").fetchone()[0]   # nosec B608  # DuckDB statement; only `r` is the run directory path with quotes doubled by _q, inside a string literal
        missed = con.execute("SELECT count(*) FROM touch WHERE pair_id NOT IN (SELECT pair_id FROM s_pair)").fetchone()[0]
        if missed:
            raise Refused(f"{missed} pairs touching a core candidate are not in the sample (closure failed)")
        con.execute(f"""CREATE TABLE s_occ AS SELECT occurrence_key FROM read_parquet('{r}/inventory/source_occurrences/*/*.parquet')
                         WHERE record_key IN (SELECT footprint_id FROM s_fp)
                            OR record_key IN (SELECT record_key FROM read_parquet('{r}/diagnostics/rejected_records.parquet'))""")   # nosec B608  # DuckDB statement; only `r` is the run directory path with quotes doubled by _q, inside string literals
        con.execute(f"""INSERT INTO s_occ SELECT occurrence_key FROM (
                            SELECT occurrence_key, row_number() OVER (PARTITION BY source_key ORDER BY {h}occurrence_key), occurrence_key) AS k
                              FROM read_parquet('{r}/inventory/source_occurrences/*/*.parquet')
                             WHERE record_disposition = 'outside_processing_extent')
                         WHERE k <= {int(outside_per_source)}""")   # nosec B608  # DuckDB statement; `r` is the run directory path with quotes doubled by _q, `h` is a digest of '<seed quoted by _q>' || …, the limit is int()
        keep = {"source_footprints": "footprint_id IN (SELECT footprint_id FROM s_fp)",
                "source_occurrences": "occurrence_key IN (SELECT occurrence_key FROM s_occ)",
                "building_candidates": "candidate_id IN (SELECT candidate_id FROM s_cand)",
                "candidate_members": "candidate_id IN (SELECT candidate_id FROM s_cand)",
                "match_pairs": "pair_id IN (SELECT pair_id FROM s_pair)",
                "shared_origin_pairs": "pair_id IN (SELECT pair_id FROM s_pair)",
                "coverage_flags": "footprint_id IN (SELECT footprint_id FROM s_fp)",
                "rejected_records": "true", "osm_relations": "true", "osm_relation_members": "true",
                "h3_r9_frame": f"h3_r9 IN (SELECT h3_r9 FROM read_parquet('{r}/inventory/building_candidates/*.parquet') "   # nosec B608  # DuckDB statement; only `r` is the run directory path with quotes doubled by _q, inside a string literal
                               "WHERE candidate_id IN (SELECT candidate_id FROM s_cand))",
                "county_boundaries": "true"}
        # the order the M4 export itself uses (pipeline._export), so batches are deterministic
        order = {"source_footprints": "h3_r5, footprint_id", "source_occurrences": "source_file, locator_value, occurrence_key",
                 "building_candidates": "h3_r5, candidate_id", "candidate_members": "candidate_id, footprint_id",
                 "match_pairs": "pair_id", "shared_origin_pairs": "pair_id", "coverage_flags": "footprint_id, other_source_key",
                 "rejected_records": "source_key, record_key", "osm_relations": "relation_id",
                 "osm_relation_members": "relation_id, member_index", "h3_r9_frame": "county_key, h3_r9",
                 "county_boundaries": "county_key"}
        outputs = []
        for o in manifest["outputs"]:
            name = o["dataset"]
            if name not in keep:
                raise Refused(f"dataset {name!r} is not known to the sample builder")
            cols = [c[0] for c in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{r}/{_q(o['path'])}')").fetchall()]   # nosec B608  # DuckDB statement; `r` is the run directory path with quotes doubled by _q and the manifest path of the dataset is quoted by _q, both inside one string literal
            if unsafe_file_columns(cols):
                raise Refused(f"{o['path']} has column name(s) that are not plain identifiers: {unsafe_file_columns(cols)!r}")
            sel = ", ".join(f"geometry::GEOMETRY('EPSG:4326') AS geometry" if c == "geometry" else c for c in cols)
            res = export_parquet(con, f"SELECT {sel} FROM read_parquet('{r}/{_q(o['path'])}') WHERE {keep[name]}", order[name],   # nosec B608  # DuckDB statement; `sel` is the file's column names, refused above unless plain identifiers (unsafe_file_columns); paths quoted by _q; keep[name] is a literal of the dict above
                                 out_dir / o["path"])
            outputs.append({**{k: v for k, v in o.items() if k not in ("rows", "bytes", "sha256", "content_digest", "path")},
                            "path": o["path"], "rows": res["rows"], "bytes": res["bytes"], "sha256": res["sha256"],
                            "content_digest": res["content_digest"]})
            log(f"sample {o['path']}: {res['rows']} of {o['rows']} rows")
        counts = {k: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for k, t in (   # nosec B608  # DuckDB statement; t is one of the literal table names of the tuple that follows
            ("core_candidates", "core"), ("context_candidates", "ctx"), ("candidates", "s_cand"), ("footprints", "s_fp"),
            ("pairs", "s_pair"), ("pairs_touching_core", "touch"), ("occurrences", "s_occ"))}
        strata = [dict(zip(("county_key", "sources", "candidate_status", "candidates_in_run", "core_candidates"), row))
                  for row in con.execute("""
                      SELECT c.county_key, c.sources, c.candidate_status, count(*), count(k.candidate_id)
                        FROM cand c LEFT JOIN core k USING (candidate_id) GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""").fetchall()]
    finally:
        con.close()
        shutil.rmtree(out_dir / ".tmp", ignore_errors=True)
    man = copy.deepcopy(manifest)
    man["processing_run_id"] = sample_id
    man["execution_id"] = sample_id + "-" + manifest["execution_id"].rsplit("-", 1)[1]
    man["outputs"] = outputs
    man["sample"] = {**spec, "parent_processing_run_id": parent, "parent_execution_id": manifest["execution_id"],
                     "parent_manifest_sha256": msha, "counts": counts, "candidates_in_parent_run": int(total), "strata": strata,
                     "pairs_left_out_one_end_outside_sample": int(left_out),
                     "contract": "core candidates carry all their members and every pair M4 evaluated on them; context "
                                 "candidates carry all their members and only the pairs inside the sample; rows keep the "
                                 "parent's processing_run_id; h3_r9_frame counts are those of the parent run"}
    man["reports"] = {"files": [], "note": "reports of the parent run are not part of a sample"}
    (out_dir / "run-manifest.json").write_text(json.dumps(man, indent=1, sort_keys=True) + "\n")
    return {"sample_run_dir": str(out_dir), "processing_run_id": sample_id, "parent_processing_run_id": parent, **counts,
            "pairs_left_out_one_end_outside_sample": int(left_out), "strata": len(strata),
            "strata_without_core_candidate": sum(1 for s in strata if not s["core_candidates"])}
