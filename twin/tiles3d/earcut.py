"""Polygon triangulation by ear clipping, with holes — a port of the algorithm of mapbox/earcut (ISC licence,
https://github.com/mapbox/earcut), without its z-order hashing (building footprints are small).

`triangulate(X, Y, outer, holes)` takes vertex coordinates in a metric plane and rings as lists of vertex indices
(no closing duplicate) and returns triangles as index triples, every one COUNTER-CLOCKWISE in that plane and of
non-zero area. Ring orientation on input does not matter. The caller verifies the result (area conservation):
ear clipping is robust, not exact, on invalid input.
"""
from __future__ import annotations


class _Node:
    __slots__ = ("i", "x", "y", "prev", "next", "steiner")

    def __init__(self, i, x, y):
        self.i, self.x, self.y = i, x, y
        self.prev = self.next = None
        self.steiner = False


def ring_area2(X, Y, ring) -> float:
    """Twice the signed area of a ring (positive = counter-clockwise)."""
    s = 0.0
    j = ring[-1]
    for i in ring:
        s += X[j] * Y[i] - X[i] * Y[j]
        j = i
    return s


def _linked(X, Y, ring, clockwise):
    last = None
    # as in earcut: the outer ring is linked counter-clockwise (y up) and holes clockwise
    order = ring if (ring_area2(X, Y, ring) > 0) == clockwise else reversed(ring)
    for i in order:
        n = _Node(i, X[i], Y[i])
        if last is None:
            n.prev = n.next = n
        else:
            n.next, n.prev = last.next, last
            last.next.prev = n
            last.next = n
        last = n
    if last is not None and _equals(last, last.next):
        _remove(last)
        last = last.next
    return last


def _remove(p):
    p.next.prev = p.prev
    p.prev.next = p.next


def _equals(a, b):
    return a.x == b.x and a.y == b.y


def _area(p, q, r):
    return (q.y - p.y) * (r.x - q.x) - (q.x - p.x) * (r.y - q.y)


def _filter(start, end=None):
    if start is None:
        return start
    if end is None:
        end = start
    p = start
    while True:
        again = False
        if not p.steiner and (_equals(p, p.next) or _area(p.prev, p, p.next) == 0):
            _remove(p)
            p = end = p.prev
            if p is p.next:
                break
            again = True
        else:
            p = p.next
        if not again and p is end:
            break
    return end


def _point_in_triangle(ax, ay, bx, by, cx, cy, px, py):
    return ((cx - px) * (ay - py) >= (ax - px) * (cy - py) and (ax - px) * (by - py) >= (bx - px) * (ay - py)
            and (bx - px) * (cy - py) >= (cx - px) * (by - py))


def _is_ear(ear):
    a, b, c = ear.prev, ear, ear.next
    if _area(a, b, c) >= 0:
        return False
    ax, bx, cx, ay, by, cy = a.x, b.x, c.x, a.y, b.y, c.y
    x0, x1 = min(ax, bx, cx), max(ax, bx, cx)
    y0, y1 = min(ay, by, cy), max(ay, by, cy)
    p = c.next
    while p is not a:
        if (x0 <= p.x <= x1 and y0 <= p.y <= y1 and not (ax == p.x and ay == p.y)
                and _point_in_triangle(ax, ay, bx, by, cx, cy, p.x, p.y) and _area(p.prev, p, p.next) >= 0):
            return False
        p = p.next
    return True


def _earcut(ear, out, pass_=0):
    if ear is None:
        return
    stop = ear
    while ear.prev is not ear.next:
        prev, nxt = ear.prev, ear.next
        if _is_ear(ear):
            out.append((prev.i, ear.i, nxt.i))
            _remove(ear)
            ear = nxt.next
            stop = nxt.next
            continue
        ear = nxt
        if ear is stop:
            if pass_ == 0:
                _earcut(_filter(ear), out, 1)
            elif pass_ == 1:
                ear = _cure_local_intersections(_filter(ear), out)
                _earcut(ear, out, 2)
            elif pass_ == 2:
                _split_earcut(ear, out)
            break


def _sign(v):
    return (v > 0) - (v < 0)


def _on_segment(p, q, r):
    return max(p.x, r.x) >= q.x >= min(p.x, r.x) and max(p.y, r.y) >= q.y >= min(p.y, r.y)


def _intersects(p1, q1, p2, q2):
    o1, o2 = _sign(_area(p1, q1, p2)), _sign(_area(p1, q1, q2))
    o3, o4 = _sign(_area(p2, q2, p1)), _sign(_area(p2, q2, q1))
    if o1 != o2 and o3 != o4:
        return True
    if o1 == 0 and _on_segment(p1, p2, q1):
        return True
    if o2 == 0 and _on_segment(p1, q2, q1):
        return True
    if o3 == 0 and _on_segment(p2, p1, q2):
        return True
    if o4 == 0 and _on_segment(p2, q1, q2):
        return True
    return False


def _locally_inside(a, b):
    if _area(a.prev, a, a.next) < 0:
        return _area(a, b, a.next) >= 0 and _area(a, a.prev, b) >= 0
    return _area(a, b, a.prev) < 0 or _area(a, a.next, b) < 0


def _cure_local_intersections(start, out):
    p = start
    while True:
        a, b = p.prev, p.next.next
        if not _equals(a, b) and _intersects(a, p, p.next, b) and _locally_inside(a, b) and _locally_inside(b, a):
            out.append((a.i, p.i, b.i))
            _remove(p)
            _remove(p.next)
            p = start = b
        p = p.next
        if p is start:
            break
    return _filter(p)


def _intersects_polygon(a, b):
    p = a
    while True:
        if p.i != a.i and p.next.i != a.i and p.i != b.i and p.next.i != b.i and _intersects(p, p.next, a, b):
            return True
        p = p.next
        if p is a:
            return False


def _middle_inside(a, b):
    p, inside = a, False
    px, py = (a.x + b.x) / 2, (a.y + b.y) / 2
    while True:
        if ((p.y > py) != (p.next.y > py)) and p.next.y != p.y and \
                (px < (p.next.x - p.x) * (py - p.y) / (p.next.y - p.y) + p.x):
            inside = not inside
        p = p.next
        if p is a:
            return inside


def _is_valid_diagonal(a, b):
    return (a.next.i != b.i and a.prev.i != b.i and not _intersects_polygon(a, b)
            and ((_locally_inside(a, b) and _locally_inside(b, a) and _middle_inside(a, b)
                  and (_area(a.prev, a, b.prev) or _area(a, b.prev, b)))
                 or (_equals(a, b) and _area(a.prev, a, a.next) > 0 and _area(b.prev, b, b.next) > 0)))


def _split_polygon(a, b):
    a2, b2 = _Node(a.i, a.x, a.y), _Node(b.i, b.x, b.y)
    an, bp = a.next, b.prev
    a.next, b.prev = b, a
    a2.next, an.prev = an, a2
    b2.next, a2.prev = a2, b2
    bp.next, b2.prev = b2, bp
    return b2


def _split_earcut(start, out):
    a = start
    while True:
        b = a.next.next
        while b is not a.prev:
            if a.i != b.i and _is_valid_diagonal(a, b):
                c = _split_polygon(a, b)
                a = _filter(a, a.next)
                c = _filter(c, c.next)
                _earcut(a, out, 0)
                _earcut(c, out, 0)
                return
            b = b.next
        a = a.next
        if a is start:
            return


def _leftmost(start):
    p = left = start
    while True:
        if p.x < left.x or (p.x == left.x and p.y < left.y):
            left = p
        p = p.next
        if p is start:
            return left


def _sector_contains_sector(m, p):
    return _area(m.prev, m, p.prev) < 0 and _area(p.next, m, m.next) < 0


def _find_hole_bridge(hole, outer):
    p = outer
    hx, hy = hole.x, hole.y
    qx = float("-inf")
    m = None
    if _equals(hole, p):
        return p
    while True:
        if _equals(hole, p.next):
            return p.next
        if hy <= p.y and hy >= p.next.y and p.next.y != p.y:
            x = p.x + (hy - p.y) * (p.next.x - p.x) / (p.next.y - p.y)
            if x <= hx and x > qx:
                qx = x
                m = p if p.x < p.next.x else p.next
                if x == hx:
                    return m
        p = p.next
        if p is outer:
            break
    if m is None:
        return None
    stop = m
    mx, my = m.x, m.y
    tan_min = float("inf")
    p = m
    while True:
        if hx >= p.x >= mx and hx != p.x and _point_in_triangle(hx if hy < my else qx, hy, mx, my,
                                                                 qx if hy < my else hx, hy, p.x, p.y):
            tan = abs(hy - p.y) / (hx - p.x)
            if _locally_inside(p, hole) and (tan < tan_min or (tan == tan_min and (
                    p.x > m.x or (p.x == m.x and _sector_contains_sector(m, p))))):
                m = p
                tan_min = tan
        p = p.next
        if p is stop:
            break
    return m


def _eliminate_hole(hole, outer):
    bridge = _find_hole_bridge(hole, outer)
    if bridge is None:
        return outer
    bridge_reverse = _split_polygon(bridge, hole)
    _filter(bridge_reverse, bridge_reverse.next)
    return _filter(bridge, bridge.next)


def triangulate(X, Y, outer, holes=()):
    """-> list of (i, j, k) vertex-index triples, counter-clockwise, zero-area triangles removed."""
    node = _linked(X, Y, outer, True)
    if node is None or node.next is node.prev:
        return []
    if holes:
        queue = []
        for ring in holes:
            h = _linked(X, Y, ring, False)
            if h is not None:
                if h is h.next:
                    h.steiner = True
                queue.append(_leftmost(h))
        queue.sort(key=lambda n: (n.x, n.y))
        for h in queue:
            node = _eliminate_hole(h, node)
    raw = []
    _earcut(_filter(node), raw)
    out = []
    for a, b, c in raw:
        cross = (X[b] - X[a]) * (Y[c] - Y[a]) - (X[c] - X[a]) * (Y[b] - Y[a])
        if cross > 0:
            out.append((a, b, c))
        elif cross < 0:
            out.append((a, c, b))
    return out
