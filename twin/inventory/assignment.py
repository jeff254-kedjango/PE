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
component of its own and is selected directly, in the same pass that reads the input; a star (one candidate
or one reference) is decided directly by the same objectives. Every other component is a minimum-cost
assignment problem solved by shortest augmenting paths (Dijkstra with dual potentials) on the sparse
adjacency lists — no candidate × reference matrix is ever built. All four objectives are packed into ONE
integer edge cost by exact scaling (see _edge_costs), so the solver minimises a single number and the
optimum is unique; the result therefore cannot depend on input order, heap order or the algorithm's path
choices.

Hardening pass (post-R2), same objectives and same results as R2, less work:
  * one pass over the input builds the adjacency as edge indices (an int for a node with one eligible
    pair, a list otherwise); no per-pair key tuple, value tuple or per-node list is allocated for the
    uncontested majority, and quantities are quantised where they are used instead of being stored;
  * the solver inserts candidates one at a time (each insertion one Dijkstra from that candidate, stopped
    as soon as nothing cheaper can be found) instead of searching from every unmatched candidate in every
    round; 'leaving a candidate unmatched' is a virtual private column with a penalty larger than any
    possible total, which is what makes cardinality the first objective;
  * a matched pair is tight (zero reduced cost), so a labelled reference hands its label straight to its
    candidate — reference nodes never enter the heap — and labels that cannot beat the best end found so
    far are never recorded or pushed.

Complexity for a component with C candidates, R references, E edges: C insertions × one Dijkstra over the
part of the component it has to explore, worst case O(C · E · log C) integer operations; memory
O(C + R + E). The integers carry the tie-break digits — Σ log2(degree(c) + 1) bits over the component's
candidates — so a single operation costs O(that / 64) machine words: negligible for real components (a
handful of buildings), noticeable for dense synthetic ones (README, benchmark).

This module only *assesses*: it never merges, deletes or identifies a building.
"""
from __future__ import annotations

import heapq

IOU_QUANTUM = 1e-9              # IoU resolution of the objective (dimensionless)
DISTANCE_QUANTUM_M = 1e-6       # centroid-distance resolution of the objective (metres)
_IOU_SCALE = 1_000_000_000
_DISTANCE_SCALE = 1_000_000

STRATEGY_ID = "max-cardinality/max-total-iou/min-total-distance/ids@1"


def quantise_iou(iou: float) -> int:
    return round(iou * _IOU_SCALE)


def quantise_distance(cd: float) -> int:
    return round(cd * _DISTANCE_SCALE)


def _bad_measurement(cid, rid, iou, cd) -> ValueError:
    return ValueError(f"pair ({cid!r}, {rid!r}): IoU and centroid distance must be finite numbers, got {iou!r}, {cd!r}")


def _quanta(pair) -> tuple[int, int]:
    """(IoU quanta, distance quanta) of one input pair, validated: finite real numbers, distance ≥ 0."""
    cid, rid, iou, cd = pair
    if type(iou) is not float or type(cd) is not float:
        if not (isinstance(iou, (int, float)) and isinstance(cd, (int, float))):
            raise _bad_measurement(cid, rid, iou, cd)
    if cd < 0:
        raise ValueError(f"pair ({cid!r}, {rid!r}): negative centroid distance {cd!r}")
    try:
        return round(iou * _IOU_SCALE), round(cd * _DISTANCE_SCALE)
    except (ValueError, OverflowError):                 # NaN / infinity cannot be rounded to an integer
        raise _bad_measurement(cid, rid, iou, cd) from None


def _edge_costs(n_refs: int, iou_q: list[list[int]], dist_q: list[list[int]]) -> tuple[list[list[int]], int]:
    """(ONE positive integer cost per edge, penalty for leaving a candidate unmatched).

    iou_q[c][k], dist_q[c][k]: the quantised measurements of candidate c's k-th eligible reference, references
    in ascending id, candidates in ascending id.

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
    then the smaller identifier vector) — and two different matchings never have the same Σ cost.

    penalty = (min(C, R) + 1) · (max cost + 1) is more than the cost of ANY matching, so a matching with one
    more pair always costs less in total than one that leaves that candidate unmatched: cardinality first."""
    n_c = len(iou_q)
    md = min(n_c, n_refs) * max(map(max, dist_q)) + 1
    weight = [[i * md - d for i, d in zip(iq, dq)] for iq, dq in zip(iou_q, dist_q)]
    big = max(map(max, weight)) + 1
    place = [1] * n_c
    for c in range(n_c - 2, -1, -1):
        place[c] = place[c + 1] * (len(weight[c + 1]) + 1)
    total = place[0] * (len(weight[0]) + 1)
    costs, top = [], 0
    for c, ws in enumerate(weight):
        d, p = len(ws), place[c]
        row = [(big - w) * total + (k - d) * p for k, w in enumerate(ws)]
        weight[c] = None                                # the row is no longer needed: keep the peak low
        costs.append(row)
        top = max(top, max(row))
    return costs, (min(n_c, n_refs) + 1) * (top + 1)


def _min_cost_max_matching(n_refs: int, cols_of: list[list[int]], costs_of: list[list[int]], penalty: int) -> list[int]:
    """match[c] = position in cols_of[c] of the reference candidate c takes, or −1: the minimum-cost assignment in
    which every candidate takes one of its references (cols_of[c], with costs_of[c]) or stays unmatched at the
    price `penalty` (see _edge_costs: maximum cardinality, then minimum Σ cost).

    Candidates are inserted one at a time. Dual potentials u (candidates) and v (references) keep every reduced
    cost  cost − u[c] − v[r]  ≥ 0  and every matched pair tight (= 0). An insertion is one Dijkstra from the new
    candidate over the alternating graph: candidate → an unmatched-by-it reference (reduced cost), reference →
    the candidate it is matched to (0, so the label is handed on directly). It ends at the cheapest of: a free
    reference, or 'candidate j gives up its reference' (penalty − u[j]). The duals are then raised by the slack
    of every labelled node and the path is flipped. The result after the last insertion is optimal (dual
    feasible, complementary slack); a candidate left unmatched is never reachable again, which is correct —
    inserting candidates only adds competition for references."""
    nc = len(cols_of)
    match_c, match_r, match_k = [-1] * nc, [-1] * n_refs, [-1] * nc
    u, v = [0] * nc, [0] * n_refs
    dist_c, dist_r, prev_r, prev_k = [None] * nc, [None] * n_refs, [0] * n_refs, [0] * n_refs
    push, pop = heapq.heappush, heapq.heappop
    for start in range(nc):
        rows, cols, heap = [start], [], []
        dist_c[start] = 0
        j, dj = start, 0
        best, end_col, end_row = penalty, -1, start      # u[start] is 0: staying unmatched costs `penalty`
        while True:
            base = dj - u[j]
            if j != start:
                nd = base + penalty                       # j gives up its reference and stays unmatched
                if nd < best:
                    best, end_col, end_row = nd, -1, j
            own, k = match_c[j], -1
            for r, cost in zip(cols_of[j], costs_of[j]):
                k += 1
                if r == own:
                    continue
                nd = base + cost - v[r]
                if nd >= best:
                    continue                              # cannot beat the best end found so far
                old = dist_r[r]
                if old is None:
                    cols.append(r)
                elif nd >= old:
                    continue
                dist_r[r], prev_r[r], prev_k[r] = nd, j, k
                j2 = match_r[r]
                if j2 < 0:
                    best, end_col, end_row = nd, r, -1    # a free reference
                else:
                    dist_c[j2] = nd                       # the matched pair is tight: same label
                    push(heap, (nd, j2))
            while heap:
                dj, j = pop(heap)
                if dj == dist_c[j]:
                    break
            else:
                break
            if dj >= best:
                break
            rows.append(j)
        for j in rows:                                    # every scanned candidate has a label ≤ best
            u[j] += best - dist_c[j]
        for r in cols:
            d = dist_r[r]
            if d < best:
                v[r] -= best - d
            dist_r[r] = None
            j2 = match_r[r]
            if j2 >= 0:
                dist_c[j2] = None
        dist_c[start] = None
        if end_row >= 0:
            r = match_c[end_row]
            match_c[end_row] = match_k[end_row] = -1
        else:
            r = end_col
        while r >= 0:                                     # flip the path back to the inserted candidate
            j = prev_r[r]
            nxt = match_c[j]
            match_c[j], match_r[r], match_k[j] = r, j, prev_k[r]
            if j == start:
                break
            r = nxt
    return match_k


def _solve_component(keyed: list[tuple], pairs) -> tuple[list[int], int, int, int, int, int, tuple]:
    """One contested component given as (candidate id, reference id, input index) of its input pairs. Returns
    (selected pair indices, their Σ IoU quanta, their Σ distance quanta, distinct eligible pairs, candidates,
    references, smallest (candidate id, reference id) key). A pair listed twice with the same quantised values
    is one edge (its first listing); with different values it is an error."""
    keyed.sort()                                            # by candidate id, reference id, then input order
    first = keyed[0][:2]
    ref_of: list[list] = []                                 # per candidate, in ascending id: its references
    iou_q: list[list[int]] = []                             # (ascending id), their measurements and pair indices
    dist_q: list[list[int]] = []
    pair_of: list[list[int]] = []
    last_c = last_r = None
    n = 0
    for c, r, i in keyed:
        p = pairs[i]
        iou, cd = p[2], p[3]
        if type(iou) is float and type(cd) is float and cd >= 0:
            try:
                iq, dq = round(iou * _IOU_SCALE), round(cd * _DISTANCE_SCALE)
            except (ValueError, OverflowError):
                raise _bad_measurement(p[0], p[1], iou, cd) from None
        else:
            iq, dq = _quanta(p)
        if c != last_c:
            rs, iqs, dqs, ps = [], [], [], []
            ref_of.append(rs)
            iou_q.append(iqs)
            dist_q.append(dqs)
            pair_of.append(ps)
            last_c = c
        elif r == last_r:
            if iqs[-1] != iq or dqs[-1] != dq:
                raise ValueError(f"pair {(c, r)} is listed twice with different measurements")
            continue
        rs.append(r)
        iqs.append(iq)
        dqs.append(dq)
        ps.append(i)
        last_r = r
        n += 1
    n_c = len(ref_of)
    if n_c == 1:
        # a star holds exactly one match: best IoU, then least distance, then the lowest identifier of the free end
        k = min(range(n), key=lambda k: (-iqs[k], dqs[k], k))
        return [ps[k]], iqs[k], dqs[k], n, 1, n, first
    refs = sorted({r for rs in ref_of for r in rs})
    n_r = len(refs)
    if n_r == 1:
        c = min(range(n_c), key=lambda c: (-iou_q[c][0], dist_q[c][0], c))
        return [pair_of[c][0]], iou_q[c][0], dist_q[c][0], n, n_c, 1, first
    r_ix = {r: k for k, r in enumerate(refs)}
    cols_of = [[r_ix[r] for r in rs] for rs in ref_of]
    del keyed, ref_of, refs, r_ix
    costs_of, penalty = _edge_costs(n_r, iou_q, dist_q)
    match = _min_cost_max_matching(n_r, cols_of, costs_of, penalty)
    chosen, s_iou, s_dist = [], 0, 0
    for c, k in enumerate(match):
        if k >= 0:
            chosen.append(pair_of[c][k])
            s_iou += iou_q[c][k]
            s_dist += dist_q[c][k]
    return chosen, s_iou, s_dist, n, n_c, n_r, first


def solve(pairs) -> tuple[list[tuple], dict]:
    """pairs: iterable of (candidate_id, reference_id, iou, centroid_distance_m), each already eligible.

    Returns (selected pairs — the caller's own tuples, ordered by candidate id then reference id (string
    order) —, summary). The summary describes the graph and the objective values of the selection."""
    if type(pairs) is not list and type(pairs) is not tuple:
        pairs = list(pairs)
    # adjacency by pair index: an int while a node has one eligible pair, a list from the second on
    keys = pairs                                        # where the identifiers are read from: [i][0], [i][1]
    while True:
        by_c: dict = {}
        by_r: dict = {}
        for i, p in enumerate(keys):
            c, r = p[0], p[1]
            if type(c) is not str or type(r) is not str:
                break
            e = by_c.get(c)
            if e is None:
                by_c[c] = i
            elif type(e) is int:
                by_c[c] = [e, i]
            else:
                e.append(i)
            e = by_r.get(r)
            if e is None:
                by_r[r] = i
            elif type(e) is int:
                by_r[r] = [e, i]
            else:
                e.append(i)
        else:
            break
        keys = [(str(p[0]), str(p[1])) for p in pairs]  # identifiers are compared as strings: normalise once
    chosen: list[int] = []
    n_isolated = iou_q = dist_q = duplicates = 0
    sizes: dict = {}
    largest = None                                      # (eligible pairs, candidates, references, smallest key)
    seen_c: set = set()
    scale_i, scale_d = _IOU_SCALE, _DISTANCE_SCALE
    for c, e in by_c.items():
        if type(e) is int:
            if type(by_r[keys[e][1]]) is int:
                # an isolated pair: a component of its own, selected as it is
                p = pairs[e]
                iou, cd = p[2], p[3]
                if type(iou) is float and type(cd) is float and cd >= 0:
                    try:
                        iq, dq = round(iou * scale_i), round(cd * scale_d)
                    except (ValueError, OverflowError):
                        raise _bad_measurement(p[0], p[1], iou, cd) from None
                else:
                    iq, dq = _quanta(p)
                iou_q += iq
                dist_q += dq
                n_isolated += 1
                chosen.append(e)
                continue
        if c in seen_c:
            continue
        seen_c.add(c)
        seen_r: set = set()
        stack, keyed = [c], []
        while stack:
            c1 = stack.pop()
            es = by_c[c1]
            for i in (es,) if type(es) is int else es:
                r = keys[i][1]
                keyed.append((c1, r, i))
                if r not in seen_r:
                    seen_r.add(r)
                    es2 = by_r[r]
                    for i2 in (es2,) if type(es2) is int else es2:
                        c2 = keys[i2][0]
                        if c2 not in seen_c:
                            seen_c.add(c2)
                            stack.append(c2)
        n_listed = len(keyed)
        picked, s_iou, s_dist, n, n_c, n_r, first = _solve_component(keyed, pairs)
        duplicates += n_listed - n
        iou_q += s_iou
        dist_q += s_dist
        chosen.extend(picked)
        sizes[n] = sizes.get(n, 0) + 1
        if n > 1 and (largest is None or n > largest[0] or (n == largest[0] and first < largest[3])):
            largest = (n, n_c, n_r, first)
    chosen.sort(key=lambda i: keys[i][0])               # a candidate is selected at most once
    n_contested = sum(k for n, k in sizes.items() if n > 1)
    n_single = n_isolated + sizes.pop(1, 0)             # a pair listed twice and nothing else is still one pair
    if n_single:
        sizes[1] = n_single
    if largest is None:
        largest = (1, 1, 1) if n_single else (0, 0, 0)
    summary = {
        "strategy": STRATEGY_ID,
        "candidates_with_an_eligible_pair": len(by_c),
        "references_with_an_eligible_pair": len(by_r),
        "eligible_pairs": len(pairs) - duplicates,
        "connected_components": n_single + n_contested,
        "contested_components": n_contested,
        "components_by_eligible_pair_count": {str(n): sizes[n] for n in sorted(sizes)},
        "largest_component": {"eligible_pairs": largest[0], "candidates": largest[1], "references": largest[2]},
        "selected_pairs": len(chosen),
        "total_iou_quanta": iou_q, "total_iou": iou_q / _IOU_SCALE,
        "total_centroid_distance_quanta": dist_q, "total_centroid_distance_m": dist_q / _DISTANCE_SCALE,
    }
    return [p if type(p) is tuple else tuple(p) for p in map(pairs.__getitem__, chosen)], summary


def max_cardinality_matching(pairs) -> list[tuple]:
    """The selected pairs of `solve` (see the module docstring for the objectives)."""
    return solve(pairs)[0]
