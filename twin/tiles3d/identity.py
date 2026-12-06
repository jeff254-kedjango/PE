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

ENDED IDENTITIES (14 §16). An identity that is no longer `active` — retired (an incorrect footprint withdrawn under
Owner decision D-1, a corrected duplicate), demolished, merged, split — is not a current building: its candidate is
neither exported as a pair nor drawn as an anonymous candidate (that would put a withdrawn footprint back on the map).
The export lists it instead, and records the registry state it read:
     "ended": [["m4cand:…", "wsp:building:…", "<asset status>"], …],
     "registry_state": {"lineage_event_seq": <highest lineage event read>, "lineage_events": <how many>, "read_at": "…"}
Both keys are optional in a map (a hand-written test map has neither: nothing is ended). The builder leaves the
listed candidates out and records them in the manifest (`identity.ended`); `registry_currency()` compares that record
with the registry as it is NOW, which is how a served output built before a later withdrawal is recognised.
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


ENDED_STATUSES = ("retired", "demolished", "merged", "split")     # every asset status but 'active' (twin 0002 / 0007)
ENDED_RULE = ("a candidate whose identity is no longer active in the registry (an incorrect footprint withdrawn under "
              "Owner decision D-1, a corrected duplicate, a demolition, a merge, a split) is not drawn — neither under "
              "its wsp_id nor as a candidate; the identity, its history and its geometry stay in the registry")


class IdentityMap:
    def __init__(self, scope: str = "none", pairs: dict | None = None, sha256: str | None = None, source: str = "",
                 ended: dict | None = None, registry_state: dict | None = None):
        self.scope, self.pairs, self.sha256, self.source = scope, pairs or {}, sha256, source
        self.ended: dict = ended or {}                   # candidate_id -> (wsp_id, asset status): NOT drawn
        self.registry_state = registry_state             # what the export read, or None (no map / a hand-written one)

    def describe(self) -> dict:
        return {"scope": self.scope, "identity_map_sha256": self.sha256, "identity_map_source": self.source or None,
                "rule": "building_ref = wsp_id when the identity map has one for the candidate, else candidate_id; "
                        "no identifier is minted, derived or guessed by the builder",
                "ended": {"rule": ENDED_RULE, "count": len(self.ended),
                          "entries": sorted([c, w, st] for c, (w, st) in self.ended.items())},
                "registry_state": self.registry_state}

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
    ended: dict = {}
    listed = doc.get("ended", [])
    if not isinstance(listed, list):
        raise Tiles3DError(f"identity map {path}: malformed ended list")
    for entry in listed:
        if not (isinstance(entry, list) and len(entry) == 3 and all(isinstance(v, str) for v in entry)
                and CANDIDATE_ID_RE.match(entry[0]) and WSP_ID_RE.match(entry[1]) and entry[2] in ENDED_STATUSES):
            raise Tiles3DError(f"identity map {path}: malformed ended entry {entry!r} (a [candidate_id, wsp_id, status] "
                               f"triple with a status of {', '.join(ENDED_STATUSES)})")
        cand, wsp, status = entry
        if cand in ended:
            raise Tiles3DError(f"identity map {path}: ended candidate {cand} appears twice")
        if cand in pairs or wsp in seen:
            raise Tiles3DError(f"identity map {path}: {cand} / {wsp} is both a pair and an ended identity")
        ended[cand] = (wsp, status)
    state = doc.get("registry_state")
    if state is not None and not (isinstance(state, dict) and isinstance(state.get("lineage_event_seq"), int)
                                  and not isinstance(state.get("lineage_event_seq"), bool)):
        raise Tiles3DError(f"identity map {path}: malformed registry_state")
    return IdentityMap(doc["scope"], pairs, hashlib.sha256(raw).hexdigest(), str(doc.get("source", "")), ended, state)


_ENDED_SQL = ("SELECT candidate_id, wsp_id, asset_status FROM v_candidate_resolution WHERE processing_run_id = %s "
              "AND wsp_id IS NOT NULL AND asset_status <> 'active' ORDER BY candidate_id")
# asset_lineage holds lifecycle events only (an admission writes none): both numbers are cheap, and together they
# change with every event — event_seq alone could stand still when two transactions commit out of order
_LINEAGE_SQL = "SELECT coalesce(max(event_seq), 0), count(*), now() FROM asset_lineage"


def export_from_registry(conn, processing_run_id: str, scope: str, source: str) -> tuple[dict, dict]:
    """Read the candidate -> wsp_id pairs of one run from the identity registry (view v_candidate_resolution) — a
    SELECT, nothing is written or issued. `conn` is a SQLAlchemy connection of a role that may read the view.

    Only an ACTIVE identity is a pair. A candidate whose identity has ended (module docstring) goes to `ended`
    instead and is left out of the drawing; the lineage position read BEFORE the pairs is recorded, so that what
    the map says is never older than the state it names.

    A wsp_id that several candidates of the run resolve to is NOT exported: which footprint is that building's
    canonical geometry is not decided (it was "the open decision D-2" until 2026-12-04; D-2 as approved authorises
    matching and does not choose a canonical outline), so those candidates stay candidates in 3D (they are counted).
    -> (identity-map document, {"pairs", "wsp_ids_with_several_candidates", "candidates_left_as_candidates",
                                "ended_identities", "candidates_not_drawn"})
    """
    if scope not in ("test", "registry"):
        raise Tiles3DError("identity map scope must be 'test' or 'registry'")
    seq, events, read_at = conn.exec_driver_sql(_LINEAGE_SQL).fetchone()
    rows = conn.exec_driver_sql(
        "SELECT candidate_id, wsp_id, asset_status FROM v_candidate_resolution WHERE processing_run_id = %s "
        "AND wsp_id IS NOT NULL ORDER BY candidate_id", (processing_run_id,)).fetchall()
    by_wsp: dict = {}
    ended = []
    for cand, wsp, status in rows:
        if status == "active":
            by_wsp.setdefault(wsp, []).append(cand)
        else:
            ended.append([cand, wsp, status])
    entries = sorted([c[0], w] for w, c in by_wsp.items() if len(c) == 1)
    shared = {w: c for w, c in by_wsp.items() if len(c) > 1}
    doc = {"format": MAP_FORMAT, "scope": scope, "processing_run_id": processing_run_id, "source": source,
           "entries": entries, "ended": sorted(ended),
           "registry_state": {"lineage_event_seq": int(seq), "lineage_events": int(events),
                              "read_at": read_at.isoformat() if hasattr(read_at, "isoformat") else str(read_at)}}
    return doc, {"pairs": len(entries), "wsp_ids_with_several_candidates": len(shared),
                 "candidates_left_as_candidates": sum(len(c) for c in shared.values()),
                 "ended_identities": len({e[1] for e in ended}), "candidates_not_drawn": len(ended)}


def registry_position(cur) -> tuple[int, int]:
    """(highest lineage event, number of lineage events) of the registry — one cheap read; it changes with every
    lifecycle event (a withdrawal, a reinstatement, …). `cur` is a DBAPI cursor."""
    cur.execute(_LINEAGE_SQL)
    seq, events, _now = cur.fetchone()
    return int(seq), int(events)


def registry_currency(cur, manifest: dict) -> dict:
    """Is a built output (its `tileset-manifest.json`) current with the identity registry as it is NOW? A SELECT.

    The output records which candidates it left out because their identity had ended (`identity.ended`). The registry
    says which identities of the run have ended now. The two are compared — by state, not by time:
      ended_in_tileset     ended in the registry, NOT left out by the build: the output draws a footprint that was
                           withdrawn (or otherwise ended) after it was built — or that an older builder / a map
                           without an `ended` list never left out. Such an output must not be served as current.
      reinstated_missing   left out by the build, active again in the registry (lifecycle.reinstate): the output
                           lacks a current building. It shows nothing that was withdrawn.
    status: 'current' when both are empty, else 'stale'. A build restricted to a bbox or to some counties is judged
    by the whole run (an ended identity outside its area also reads as stale: the safe side)."""
    identity_block = manifest["identity"]
    run_id = manifest["input"]["processing_run_id"]
    left_out = {e[0]: e for e in (identity_block.get("ended") or {}).get("entries", [])}
    seq, events = registry_position(cur)
    cur.execute(_ENDED_SQL, (run_id,))
    now = {r[0]: [r[0], r[1], r[2]] for r in cur.fetchall()}
    ended_in_tileset = [now[c] for c in sorted(set(now) - set(left_out))]
    reinstated_missing = [left_out[c][:2] for c in sorted(set(left_out) - set(now))]
    return {"status": "stale" if ended_in_tileset or reinstated_missing else "current",
            "processing_run_id": run_id, "ended_in_tileset": ended_in_tileset, "reinstated_missing": reinstated_missing,
            "ended_and_left_out": len(set(now) & set(left_out)),
            "registry": {"lineage_event_seq": seq, "lineage_events": events},
            "built_from": identity_block.get("registry_state")}
