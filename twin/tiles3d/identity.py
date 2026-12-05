"""Identity of a drawn building: the permanent `wsp_id` when an identity map supplies one, else the M4 candidate
reference. The builder never mints, derives or guesses an identifier (twin/identity/keys.py: a wsp_id is issued once,
by an admission, in the registry).

An identity map is a JSON file:
    {"format": "pe-m6-identity-map/1", "scope": "test" | "registry", "processing_run_id": "m4run-…",
     "source": "<where the pairs come from>", "entries": [["m4cand:…", "wsp:building:…"], …]}
scope "registry": pairs exported from the identity registry after an owner-approved admission.
scope "test":     pairs of a DISPOSABLE test registry (integration tests); the tiles say so in their metadata and must
                  never be served as production content.
No map (scope "none") is the state of the accepted inventory today: every building is a candidate.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import IDENTITY_CANDIDATE, IDENTITY_WSP, Tiles3DError
from .inventory import CANDIDATE_ID_RE

MAP_FORMAT = "pe-m6-identity-map/1"
WSP_ID_RE = re.compile(r"wsp:([a-z_]+):([0-7][0-9A-HJKMNP-TV-Z]{25})\Z")      # twin/identity/keys.py, canonical form


class IdentityMap:
    def __init__(self, scope: str = "none", pairs: dict | None = None, sha256: str | None = None, source: str = ""):
        self.scope, self.pairs, self.sha256, self.source = scope, pairs or {}, sha256, source

    def describe(self) -> dict:
        return {"scope": self.scope, "identity_map_sha256": self.sha256, "identity_map_source": self.source or None,
                "rule": "building_ref = wsp_id when the identity map has one for the candidate, else candidate_id; "
                        "no identifier is minted, derived or guessed by the builder"}

    def resolve(self, candidate_id: str):
        """-> (building_ref, identity_kind, wsp_id)"""
        wsp = self.pairs.get(candidate_id)
        return (wsp, IDENTITY_WSP, wsp) if wsp else (candidate_id, IDENTITY_CANDIDATE, "")


def load(path: Path | None, processing_run_id: str) -> IdentityMap:
    if path is None:
        return IdentityMap()
    raw = Path(path).read_bytes()
    try:
        doc = json.loads(raw)
    except ValueError as exc:
        raise Tiles3DError(f"identity map {path}: not JSON ({exc})") from None
    if not isinstance(doc, dict) or doc.get("format") != MAP_FORMAT:
        raise Tiles3DError(f"identity map {path}: not a {MAP_FORMAT} document")
    if doc.get("scope") not in ("test", "registry"):
        raise Tiles3DError(f"identity map {path}: scope must be 'test' or 'registry'")
    if doc.get("processing_run_id") != processing_run_id:
        raise Tiles3DError(f"identity map {path}: it is for run {doc.get('processing_run_id')!r}, not "
                           f"{processing_run_id!r} (a candidate id means nothing outside its run)")
    pairs, seen = {}, set()
    for entry in doc.get("entries", []):
        if not (isinstance(entry, list) and len(entry) == 2 and all(isinstance(v, str) for v in entry)):
            raise Tiles3DError(f"identity map {path}: an entry is not a [candidate_id, wsp_id] pair")
        cand, wsp = entry
        if not CANDIDATE_ID_RE.match(cand) or not WSP_ID_RE.match(wsp):
            raise Tiles3DError(f"identity map {path}: malformed pair {entry!r}")
        if cand in pairs or wsp in seen:
            raise Tiles3DError(f"identity map {path}: {cand} or {wsp} appears twice (one identity per building)")
        pairs[cand] = wsp
        seen.add(wsp)
    return IdentityMap(doc["scope"], pairs, hashlib.sha256(raw).hexdigest(), str(doc.get("source", "")))


def export_from_registry(conn, processing_run_id: str, scope: str, source: str) -> tuple[dict, dict]:
    """Read the candidate -> wsp_id pairs of one run from the identity registry (view v_candidate_resolution) — a
    SELECT, nothing is written or issued. `conn` is a SQLAlchemy connection of a role that may read the view.

    A wsp_id that several candidates of the run resolve to is NOT exported: which footprint is that building's
    canonical geometry is not decided (it was "the open decision D-2" until 2026-12-04; D-2 as approved authorises
    matching and does not choose a canonical outline), so those candidates stay candidates in 3D (they are counted).
    -> (identity-map document, {"pairs", "wsp_ids_with_several_candidates", "candidates_left_as_candidates"})
    """
    if scope not in ("test", "registry"):
        raise Tiles3DError("identity map scope must be 'test' or 'registry'")
    rows = conn.exec_driver_sql(
        "SELECT candidate_id, wsp_id FROM v_candidate_resolution WHERE processing_run_id = %s AND wsp_id IS NOT NULL "
        "ORDER BY candidate_id", (processing_run_id,)).fetchall()
    by_wsp: dict = {}
    for cand, wsp in rows:
        by_wsp.setdefault(wsp, []).append(cand)
    entries = sorted([c[0], w] for w, c in by_wsp.items() if len(c) == 1)
    shared = {w: c for w, c in by_wsp.items() if len(c) > 1}
    doc = {"format": MAP_FORMAT, "scope": scope, "processing_run_id": processing_run_id, "source": source,
           "entries": entries}
    return doc, {"pairs": len(entries), "wsp_ids_with_several_candidates": len(shared),
                 "candidates_left_as_candidates": sum(len(c) for c in shared.values())}
