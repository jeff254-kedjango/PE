"""Exact one-to-one assignment of candidates to reference buildings for the 05 §6.1 assessment (M4 R2).

The eligible candidate–reference pairs (IoU ≥ quality.MATCH_IOU — decided by the caller, not here) form a
bipartite graph. `solve` returns the unique assignment that is optimal for these objectives, in this order:

  1. maximum cardinality          — as many one-to-one matches as the graph allows;
  2. maximum total IoU            — among those, the largest Σ IoU;
  3. minimum total centroid distance — among those, the smallest Σ distance;
  4. identifiers                  — among those, candidates are taken in ascending candidate id and the
                                    assignment that gives the first candidate at which two tied assignments
                                    differ the lower reference id wins (being matched beats being unmatched).

Numeric policy. Objectives 2 and 3 are evaluated on integers, never on floating-point sums:
IoU is quantised to units of IOU_QUANTUM (1e-9) and distance to units of DISTANCE_QUANTUM_M (1e-6 m) with
Python's round() (round-half-even on the exact binary value), the same resolutions the R1 ordering used.
Two totals are equal exactly when their integer sums are equal; there is no comparison tolerance beyond the
quantisation, and no solver arithmetic is inexact (Python integers are unbounded). The values reported for
a selected pair are the caller's original, unquantised numbers. Identifiers are compared as strings.

Algorithm. The graph is split into connected components (the optimum of the whole is the union of the
optima of the parts, for every objective above). A pair whose two ends have no other eligible pair is a
component of its own and is selected directly. Every other component is a minimum-cost maximum-flow problem
solved by successive shortest augmenting paths (Dijkstra with node potentials) on the sparse adjacency
lists — no candidate × reference matrix is ever built. All four objectives are packed into ONE integer
edge cost by exact scaling (see _edge_costs), so the solver minimises a single number and the optimum is
unique; the result therefore cannot depend on input order, heap order or the algorithm's path choices.

Complexity for a component with C candidates, R references, E edges, K = matching size ≤ min(C, R):
K augmentations × one Dijkstra, O(K · E · log(C + R)) integer operations; memory O(C + R + E). The integers
carry the tie-break digits — Σ log2(degree(c) + 1) bits over the component's candidates — so a single
operation costs O(that / 64) machine words: negligible for real components (a handful of buildings),
noticeable for dense synthetic ones (README, R2 benchmark). Stars (one candidate or one reference) are
decided directly by the same objectives without running the solver.

This module only *assesses*: it never merges, deletes or identifies a building.
"""
from __future__ import annotations

import heapq
import math

IOU_QUANTUM = 1e-9              # IoU resolution of the objective (dimensionless)
DISTANCE_QUANTUM_M = 1e-6       # centroid-distance resolution of the objective (metres)
_IOU_SCALE = 1_000_000_000
_DISTANCE_SCALE = 1_000_000

STRATEGY_ID = "max-cardinality/max-total-iou/min-total-distance/ids@1"


def quantise_iou(iou: float) -> int:
    return round(iou * _IOU_SCALE)


def quantise_distance(cd: float) -> int:
    return round(cd * _DISTANCE_SCALE)


def _edges(pairs) -> dict:
    """{(candidate key, reference key): (iou quanta, distance quanta, original pair)}; keys are str(id).
    A pair listed twice with the same quantised values is one edge; with different values it is an error."""
    edges: dict = {}
    isfinite = math.isfinite
    for pair in pairs:
        cid, rid, iou, cd = pair
        if not (isinstance(iou, (int, float)) and isinstance(cd, (int, float)) and isfinite(iou) and isfinite(cd)):
            raise ValueError(f"pair ({cid!r}, {rid!r}): IoU and centroid distance must be finite numbers, got {iou!r}, {cd!r}")
        if cd < 0:
            raise ValueError(f"pair ({cid!r}, {rid!r}): negative centroid distance {cd!r}")
        key, iq, dq = (str(cid), str(rid)), round(iou * _IOU_SCALE), round(cd * _DISTANCE_SCALE)
        old = edges.get(key)
        if old is None:
            edges[key] = (iq, dq, tuple(pair))
        elif old[0] != iq or old[1] != dq:
            raise ValueError(f"pair {key} is listed twice with different measurements")
    return edges


def _components(edges: dict) -> tuple[list[tuple], list[list[tuple]]]:
    """(isolated pairs, contested components). An isolated pair is an edge whose candidate and reference have
    no other eligible pair — a component of its own, selected as it is. The other components are lists of
    sorted edge keys, found by breadth-first search over the adjacency lists and ordered by their smallest key."""
    by_c: dict = {}
    by_r: dict = {}
    for c, r in edges:
        by_c.setdefault(c, []).append(r)
        by_r.setdefault(r, []).append(c)
    isolated = [k for k in edges if len(by_c[k[0]]) == 1 and len(by_r[k[1]]) == 1]
    seen_c: set = set()
    comps: list[list[tuple]] = []
    for start, rs in by_c.items():
        if start in seen_c or (len(rs) == 1 and len(by_r[rs[0]]) == 1):
            continue
        seen_c.add(start)
        seen_r: set = set()
        queue, keys = [start], []
        while queue:
            c = queue.pop()
            for r in by_c[c]:
                keys.append((c, r))
                if r not in seen_r:
                    seen_r.add(r)
                    for c2 in by_r[r]:
                        if c2 not in seen_c:
                            seen_c.add(c2)
                            queue.append(c2)
        keys.sort()
        comps.append(keys)
    comps.sort(key=lambda g: g[0])
    return isolated, comps


def _edge_costs(keys: list[tuple], edges: dict) -> tuple[list, list, list[list[tuple]]]:
    """(candidates, references, adjacency) of one component with ONE positive integer cost per edge:

        cost(c, r) = (BIG − w) · T + tie,      w = iou_q · MD − dist_q

    MD  = min(C, R) · max(dist_q) + 1   exceeds any Σ dist_q of a matching, so a larger Σ iou_q always wins
          and Σ dist_q decides only between equal Σ iou_q;
    tie = (k − d) · P(c), where k is the 0-based rank of r among c's own d eligible references (ascending id)
          and P(c) = Π (degree + 1) over the candidates after c: a mixed-radix number whose digits are the
          candidates in ascending id — so Σ tie is smallest for the lexicographically smallest assignment,
          with 'unmatched' the largest digit. −T < Σ tie ≤ 0 with T = Π (degree + 1) over all candidates;
    BIG = max(w) + 1 makes every cost positive. Every maximum-cardinality matching has the same number of
          edges, so BIG shifts all of them equally and changes no comparison between them.

    Hence, among maximum-cardinality matchings, a smaller Σ cost ⇔ (larger Σ iou_q, then smaller Σ dist_q,
    then the smaller identifier vector) — and two different matchings never have the same Σ cost."""
    cands = sorted({k[0] for k in keys})
    refs = sorted({k[1] for k in keys})
    c_ix = {c: i for i, c in enumerate(cands)}
    r_ix = {r: i for i, r in enumerate(refs)}
    nbrs: list[list[int]] = [[] for _ in cands]
    for c, r in keys:                                   # keys are sorted → each list is in ascending reference id
        nbrs[c_ix[c]].append(r_ix[r])
    md = min(len(cands), len(refs)) * max(edges[k][1] for k in keys) + 1
    weight = {k: edges[k][0] * md - edges[k][1] for k in keys}
    big = max(weight.values()) + 1
    place = [1] * len(cands)
    for i in range(len(cands) - 2, -1, -1):
        place[i] = place[i + 1] * (len(nbrs[i + 1]) + 1)
    total = place[0] * (len(nbrs[0]) + 1)
    adj = [[(r, (big - weight[(cands[i], refs[r])]) * total + (k - len(rs)) * place[i]) for k, r in enumerate(rs)]
           for i, rs in enumerate(nbrs)]
    return cands, refs, adj


def _min_cost_max_matching(n_refs: int, adj: list[list[tuple]]) -> list[int]:
    """Successive shortest augmenting paths on source → candidates → references → sink with unit capacities and
    the given positive integer edge costs. Returns match[c] = reference index or −1. After k augmentations the
    matching is a minimum-cost matching of size k; when no augmenting path is left it has maximum cardinality
    and minimum cost among the matchings of that cardinality."""
    nc = len(adj)
    match_c, match_r, match_cost = [-1] * nc, [-1] * n_refs, [0] * nc
    pot_c, pot_r, pot_t = [0] * nc, [0] * n_refs, 0     # node potentials; the source's stays 0
    while True:
        dist_c, dist_r = [None] * nc, [None] * n_refs
        prev_c, prev_cost = [-1] * n_refs, [0] * n_refs
        heap = []
        for c in range(nc):
            if match_c[c] < 0:
                dist_c[c] = -pot_c[c]                    # reduced cost of source → c (always 0, kept explicit)
                heap.append((dist_c[c], 0, c))
        heapq.heapify(heap)
        best_t, best_r = None, -1
        while heap:
            d, side, i = heapq.heappop(heap)
            if best_t is not None and d >= best_t:
                break                                   # reduced costs are ≥ 0: nothing left can reach the sink cheaper
            if side == 0:
                if d != dist_c[i]:
                    continue
                base, own = d + pot_c[i], match_c[i]
                for r, cost in adj[i]:
                    if r == own:
                        continue
                    nd = base + cost - pot_r[r]
                    if dist_r[r] is None or nd < dist_r[r]:
                        dist_r[r], prev_c[r], prev_cost[r] = nd, i, cost
                        heapq.heappush(heap, (nd, 1, r))
            else:
                if d != dist_r[i]:
                    continue
                c = match_r[i]
                if c < 0:                               # free reference → sink
                    nd = d + pot_r[i] - pot_t
                    if best_t is None or nd < best_t:
                        best_t, best_r = nd, i
                else:                                   # residual edge back along the matched pair
                    nd = d - match_cost[c] + pot_r[i] - pot_c[c]
                    if dist_c[c] is None or nd < dist_c[c]:
                        dist_c[c] = nd
                        heapq.heappush(heap, (nd, 0, c))
        if best_t is None:
            return match_c
        for c in range(nc):
            d = dist_c[c]
            pot_c[c] += best_t if d is None or d > best_t else d
        for r in range(n_refs):
            d = dist_r[r]
            pot_r[r] += best_t if d is None or d > best_t else d
        pot_t += best_t
        r = best_r
        while True:                                     # flip the path back to the free candidate it started from
            c = prev_c[r]
            before = match_c[c]
            match_c[c], match_r[r], match_cost[c] = r, c, prev_cost[r]
            if before < 0:
                break
            r = before


def _solve_component(keys: list[tuple], edges: dict) -> list[tuple]:
    """The selected edge keys of one component (keys sorted ascending)."""
    cands, refs = {k[0] for k in keys}, {k[1] for k in keys}
    if len(cands) == 1 or len(refs) == 1:
        # a star holds exactly one match: best IoU, then least distance, then the lowest identifier of the free end
        return [min(keys, key=lambda k: (-edges[k][0], edges[k][1], k))]
    cand_list, ref_list, adj = _edge_costs(keys, edges)
    match = _min_cost_max_matching(len(ref_list), adj)
    return [(cand_list[c], ref_list[r]) for c, r in enumerate(match) if r >= 0]


def solve(pairs) -> tuple[list[tuple], dict]:
    """pairs: iterable of (candidate_id, reference_id, iou, centroid_distance_m), each already eligible.

    Returns (selected pairs — the caller's own tuples, ordered by candidate id then reference id (string
    order) —, summary). The summary describes the graph and the objective values of the selection."""
    edges = _edges(pairs)
    isolated, comps = _components(edges)
    chosen: list[tuple] = list(isolated)
    for keys in comps:
        chosen.extend(_solve_component(keys, edges))
    chosen.sort()
    sizes: dict = {1: len(isolated)} if isolated else {}
    for keys in comps:
        n = len(keys)
        sizes[n] = sizes.get(n, 0) + 1
    largest = max(comps, key=len) if comps else isolated[:1]
    iou_q = sum(edges[k][0] for k in chosen)
    dist_q = sum(edges[k][1] for k in chosen)
    summary = {
        "strategy": STRATEGY_ID,
        "candidates_with_an_eligible_pair": len({k[0] for k in edges}),
        "references_with_an_eligible_pair": len({k[1] for k in edges}),
        "eligible_pairs": len(edges),
        "connected_components": len(isolated) + len(comps),
        "contested_components": len(comps),
        "components_by_eligible_pair_count": {str(n): sizes[n] for n in sorted(sizes)},
        "largest_component": {"eligible_pairs": len(largest), "candidates": len({k[0] for k in largest}),
                              "references": len({k[1] for k in largest})},
        "selected_pairs": len(chosen),
        "total_iou_quanta": iou_q, "total_iou": iou_q / _IOU_SCALE,
        "total_centroid_distance_quanta": dist_q, "total_centroid_distance_m": dist_q / _DISTANCE_SCALE,
    }
    return [edges[k][2] for k in chosen], summary


def max_cardinality_matching(pairs) -> list[tuple]:
    """The selected pairs of `solve` (see the module docstring for the objectives)."""
    return solve(pairs)[0]
