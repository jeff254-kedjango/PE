"""Terrain screening indices on a metric grid (numpy only; no I/O). Deterministic: one thread, fixed neighbour order,
ties broken by the order in which cells are reached.

Inputs: `z` surface heights in metres (2-D), `domain` the cells to process (True = a valid height inside the
hydrological processing extent). Everything outside the domain is "outside": water leaves the domain there.

  condition(z, domain)      Priority-Flood depression filling (Barnes, Lehman & Mulla 2014, Computers & Geosciences
                            62:117-127) seeded from every domain cell that touches the outside. Returns the filled
                            surface, the receiver of every cell and an upstream-first processing order.
                            Receiver = the steepest-descent neighbour on the FILLED surface (D8, O'Callaghan & Mark
                            1984: drop / distance, diagonals at √2) where a strictly lower neighbour exists; on flats
                            and filled depressions the neighbour the flood reached the cell from (always drains out).
  sink_depth                filled − original: depth below the spill level of the enclosing depression (m). A
                            GEOMETRIC property of the surface — not a water depth.
  accumulate                sums a per-cell quantity downstream along the receivers (cell count → contributing area;
                            rainfall volume → upstream rainfall input). A missing contribution makes every cell
                            downstream of it missing (never a silently smaller sum).
  hand                      Height Above the Nearest Drainage (Rennó et al. 2008, Remote Sens. Environ. 112:3469-3481):
                            filled height of the cell minus the filled height of the first drainage cell on its flow
                            path. A cell whose path leaves the domain without meeting a drainage cell has NO value.
  twi                       Topographic Wetness Index ln(a / tan β) (Beven & Kirkby 1979): a = contributing area per unit
                            contour width (m), β = local slope; tan β floored (stated by the caller).

Cells outside the domain are never given a value by any function here.
"""
from __future__ import annotations

import heapq
import math
from collections import deque

import numpy as np

# neighbour order (row offset, column offset): E, SE, S, SW, W, NW, N, NE — fixed, part of the method
NEIGHBOURS = ((0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1), (-1, 0), (-1, 1))
OUTLET = -1          # receiver of a cell that drains out of the domain
OUTSIDE = -2         # receiver of a cell that is not in the domain
_BLOCK_ROWS = 512


class Conditioned:
    """Result of `condition`: arrays over the PADDED, flattened grid (one outside cell all round)."""

    def __init__(self, shape, filled, receiver, order, domain):
        self.shape = shape                # (rows, cols) of the unpadded grid
        self.filled = filled              # float32 2-D (unpadded); NaN outside the domain
        self.receiver = receiver          # int32 1-D over the padded grid: index, OUTLET or OUTSIDE
        self.order = order                # int32 1-D: padded indices of the domain cells, upstream first
        self.domain = domain              # bool 2-D (unpadded)

    @property
    def padded_cols(self) -> int:
        return self.shape[1] + 2

    def unpad(self, flat: np.ndarray) -> np.ndarray:
        r, c = self.shape
        return flat.reshape(r + 2, c + 2)[1:-1, 1:-1]


def condition(z: np.ndarray, domain: np.ndarray) -> Conditioned:
    if z.ndim != 2 or z.shape != domain.shape:
        raise ValueError("z and domain must be 2-D arrays of the same shape")
    rows, cols = z.shape
    dom = domain.astype(bool) & np.isfinite(z)
    pc = cols + 2
    zp = np.zeros((rows + 2, pc), dtype=np.float64)
    zp[1:-1, 1:-1] = np.where(dom, z, 0.0)
    dp = np.zeros((rows + 2, pc), dtype=bool)
    dp[1:-1, 1:-1] = dom
    n = zp.size
    offs = [dr * pc + dc for dr, dc in NEIGHBOURS]
    # seeds: domain cells with at least one neighbour outside the domain (raster edge included, by the padding)
    touches = np.zeros_like(dp)
    for dr, dc in NEIGHBOURS:
        touches[1:-1, 1:-1] |= ~dp[1 + dr:rows + 1 + dr, 1 + dc:cols + 1 + dc]
    seeds = np.flatnonzero((dp & touches).ravel())
    # heights are float32 on input and a filled level is always one of them: float32 storage is exact here.
    # The loop reads and writes the numpy buffers through memoryviews (plain Python numbers, no copies).
    z32 = zp.astype(np.float32).ravel()
    del zp
    fill32 = z32.copy()
    vis8 = (~dp).ravel().astype(np.uint8)          # 1 = outside or already reached
    recv = np.full(n, OUTSIDE, dtype=np.int32)
    rk = np.zeros(n, dtype=np.int32)               # the order in which the flood reached each cell
    zl, filled, visited, pf_recv, rank = (memoryview(x) for x in (z32, fill32, vis8, recv, rk))
    heap = [(zl[i], k, i) for k, i in enumerate(seeds.tolist())]
    for _, _, i in heap:
        visited[i] = 1
        pf_recv[i] = OUTLET
    heapq.heapify(heap)
    seq = len(heap)
    pit = deque()
    pop, push = heapq.heappop, heapq.heappush
    count = 0
    while heap or pit:
        if pit:
            c = pit.popleft()
            fc = filled[c]
        else:
            fc, _, c = pop(heap)
        rank[c] = count
        count += 1
        for o in offs:
            m = c + o
            if visited[m]:
                continue
            visited[m] = 1
            pf_recv[m] = c
            zm = zl[m]
            if zm <= fc:                # in a depression or on a flat: takes the level it was reached at
                filled[m] = fc
                pit.append(m)
            else:
                push(heap, (zm, seq, m))
                seq += 1
    del zl, visited, heap, filled, pf_recv, rank, z32, vis8
    fp = fill32.reshape(rows + 2, pc)
    recv2 = recv.reshape(rows + 2, pc)
    # steepest descent on the filled surface wherever a strictly lower neighbour exists (row blocks: bounded memory)
    sqrt2 = math.sqrt(2.0)
    for r0 in range(0, rows, _BLOCK_ROWS):
        r1 = min(rows, r0 + _BLOCK_ROWS)
        h = r1 - r0
        inner = fp[1 + r0:1 + r1, 1:-1].astype(np.float64)
        best = np.zeros((h, cols), dtype=np.float64)
        best_off = np.zeros((h, cols), dtype=np.int32)
        for (dr, dc), o in zip(NEIGHBOURS, offs):
            sl = (slice(1 + r0 + dr, 1 + r1 + dr), slice(1 + dc, cols + 1 + dc))
            nb = np.where(dp[sl], fp[sl].astype(np.float64), np.inf)      # outside never attracts flow
            grad = (inner - nb) / (sqrt2 if dr and dc else 1.0)
            take = grad > best                     # strict: the first neighbour in the fixed order wins a tie
            best[take] = grad[take]
            best_off[take] = o
        block = recv2[1 + r0:1 + r1, 1:-1]
        steep = dom[r0:r1] & (best > 0) & (block != OUTLET)
        idx = (np.arange(1 + r0, 1 + r1, dtype=np.int64)[:, None] * pc + np.arange(1, cols + 1, dtype=np.int64)[None, :])
        block[steep] = (idx + best_off)[steep].astype(np.int32)
    cells = np.flatnonzero(dp.ravel()).astype(np.int32)
    # upstream first: higher filled level first; within a level, later-reached first (a flat's receiver was reached earlier)
    order = cells[np.lexsort((-rk[cells], -fp.ravel()[cells]))]
    out_filled = np.where(dom, fp[1:-1, 1:-1], np.float32(np.nan))
    return Conditioned((rows, cols), out_filled, recv, order, dom)


def sink_depth(z: np.ndarray, cond: Conditioned) -> np.ndarray:
    """Depth below the spill level (m, ≥ 0); NaN outside the domain."""
    return np.where(cond.domain, cond.filled.astype(np.float64) - z.astype(np.float64), np.nan)


def accumulate(cond: Conditioned, quantity: np.ndarray) -> np.ndarray:
    """Sum of `quantity` over each cell and everything upstream of it. NaN in `quantity` (inside the domain) marks a
    missing contribution: the cell and every cell downstream of it are NaN. NaN outside the domain."""
    rows, cols = cond.shape
    q = np.zeros((rows + 2, cols + 2), dtype=np.float64)
    missing = np.zeros((rows + 2, cols + 2), dtype=np.uint8)
    ok = np.isfinite(quantity)
    q[1:-1, 1:-1] = np.where(cond.domain & ok, quantity, 0.0)
    missing[1:-1, 1:-1] = cond.domain & ~ok
    del ok
    acc, miss = memoryview(q.ravel()), memoryview(missing.ravel())       # plain numbers in the loop, no copies
    recv = memoryview(cond.receiver)
    for i in memoryview(cond.order):
        r = recv[i]
        if r >= 0:
            acc[r] += acc[i]
            if miss[i]:
                miss[r] = 1
    del acc, miss, recv
    return np.where(cond.domain & (missing[1:-1, 1:-1] == 0), q[1:-1, 1:-1], np.nan)


def hand(cond: Conditioned, drainage: np.ndarray) -> np.ndarray:
    """Height above the nearest drainage cell along the flow path (m, ≥ 0). `drainage`: bool, the modelled drainage
    cells. NaN outside the domain and for cells whose path leaves the domain without meeting a drainage cell."""
    rows, cols = cond.shape
    n = (rows + 2) * (cols + 2)
    dr = np.zeros((rows + 2, cols + 2), dtype=bool)
    dr[1:-1, 1:-1] = drainage & cond.domain
    dr = dr.ravel()
    recv = cond.receiver
    idx = np.arange(n, dtype=np.int32)
    stop = dr | (recv < 0)                         # a drainage cell, an outlet, or outside: the path ends here
    target = np.where(stop, idx, recv)
    while True:                                    # pointer jumping: each pass doubles the distance followed
        nxt = target[target]
        if np.array_equal(nxt, target):
            break
        target = nxt
    fp = np.full((rows + 2, cols + 2), np.nan, dtype=np.float32)
    fp[1:-1, 1:-1] = cond.filled
    fp = fp.ravel()
    h = np.where(dr[target], fp.astype(np.float64) - fp[target], np.nan)
    return np.where(cond.domain, cond.unpad(h), np.nan)


def twi(specific_area_m: np.ndarray, slope_deg: np.ndarray, min_tan: float) -> np.ndarray:
    """ln(a / tan β); tan β floored at `min_tan`. NaN where either input is missing or a ≤ 0."""
    with np.errstate(invalid="ignore", divide="ignore"):
        t = np.maximum(np.tan(np.radians(slope_deg.astype(np.float64))), min_tan)
        out = np.log(specific_area_m / t)
    ok = np.isfinite(specific_area_m) & np.isfinite(slope_deg) & (specific_area_m > 0)
    return np.where(ok, out, np.nan)
