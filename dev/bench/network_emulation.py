#!/usr/bin/env python3
"""Client-network cost of Weespas responses under EMULATED mobile-network conditions.

NOT a geographic measurement: no request here leaves this machine. It isolates the part of a
user's wait that the network adds — connection setup, TLS, round trips, transfer of the
response bytes — for link profiles that stand in for conditions Kenyan users meet (fibre, good
4G, congested 4G, weak 3G, 2G fallback; see PROFILES, whose parameters are assumptions, not
measurements). Server-side processing time is measured separately (product_bench.py) and is
added to these numbers in RESULTS.md, never mixed into them.

Runs inside an unprivileged user + network namespace, so `tc netem` needs no root:

    unshare -rn weespas/.venv/bin/python dev/bench/network_emulation.py --out net.json

Inside: loopback is brought up; a TLS HTTP/1.1 server (uvicorn, throwaway self-signed key, a
client keep-alive of 75 s as nginx's default — uvicorn's 5 s starts when the response is handed to
the socket, so on a slow link it closes connections the client is still downloading on)
serves byte-exact stand-ins for real responses (sizes measured from the services, raw and
gzip); `tc` puts the downstream (server → client) and upstream traffic in separate netem
classes with each profile's one-way delay, jitter, loss and rate. A raw-socket client times
each phase: TCP connect, TLS handshake, time to first byte, and the body transfer — for a cold
request (new connection) and a warm one (reused keep-alive connection).
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import random
import shutil
import socket
import ssl
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PORT = 8443
# name: (one-way delay ms, jitter ms, loss %, downlink Mbit/s, uplink Mbit/s). ASSUMED profiles —
# representative of each class of link, not measured in Kenya. RTT = 2 × one-way delay.
PROFILES = {
    "fibre_wifi":     (10, 1, 0.0, 50.0, 20.0),
    "4g_good":        (25, 5, 0.1, 20.0, 8.0),
    "4g_congested":   (50, 15, 0.5, 5.0, 2.0),
    "3g_weak":        (125, 30, 1.0, 1.0, 0.5),
    "2g_edge":        (300, 60, 2.0, 0.2, 0.1),
}
# Response stand-ins: byte sizes measured from the services (dev/bench/RESULTS.md, "Payloads").
# JSON is served gzip-compressible (real JSON text of that size), the bundle as random bytes
# (it is packed float arrays: it does not compress — measured 1.2×).
PAYLOADS = {
    "auth_me": 473, "feed_page": 11869, "aois": 5733, "timeseries": 2818,
    "buildings_viewport": 98_200, "buildings_full_aoi": 887_400, "bundle": 1_071_900,
}


def _json_like(n: int) -> bytes:
    rnd = random.Random(n)
    out, i = [], 0
    while sum(len(x) for x in out) < n:
        out.append(json.dumps({"building_id": 100000 + i, "aoi": "huruma",
                               "latest_velocity_mm_yr": round(rnd.uniform(-20, 5), 3),
                               "latest_composite_risk": round(rnd.random(), 4),
                               "geometry": {"type": "Polygon", "coordinates": [[
                                   [36.87 + rnd.random() / 100, -1.25 + rnd.random() / 100] for _ in range(5)]]}}))
        i += 1
    return ("[" + ",".join(out) + "]").encode()[:n]


def build_payloads() -> dict[str, bytes]:
    out = {}
    for name, n in PAYLOADS.items():
        if name == "bundle":
            out[name] = random.Random(1).randbytes(n)
        else:
            raw = _json_like(n)
            out[name] = raw
            out[name + "_gzip"] = gzip.compress(raw, 5)
    return out


SERVER = r'''
import sys, json
from pathlib import Path
D = Path(sys.argv[1])
P = {p.name: p.read_bytes() for p in D.iterdir()}
async def app(scope, receive, send):
    if scope["type"] != "http":
        return
    body = P.get(scope["path"].strip("/"), b"")
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-type", b"application/octet-stream"),
                            (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
'''


def sh(*args) -> None:
    subprocess.run(args, check=True, capture_output=True)


def shape(profile) -> None:
    delay, jitter, loss, down, up = profile
    subprocess.run(["tc", "qdisc", "del", "dev", "lo", "root"], capture_output=True)
    sh("tc", "qdisc", "add", "dev", "lo", "root", "handle", "1:", "prio", "bands", "4",
       "priomap", "2", "2", "2", "2", "2", "2", "2", "2", "2", "2", "2", "2", "2", "2", "2", "2")
    for band, rate in ((1, down), (2, up)):
        args = ["tc", "qdisc", "add", "dev", "lo", "parent", f"1:{band}", "handle", f"{band}0:", "netem",
                "delay", f"{delay}ms"]
        if jitter:
            args += [f"{jitter}ms", "distribution", "normal"]
        if loss:
            args += ["loss", f"{loss}%"]
        args += ["rate", f"{rate}mbit", "limit", "100000"]
        sh(*args)
    # server → client (source port = PORT): downlink; everything else to the server: uplink
    sh("tc", "filter", "add", "dev", "lo", "parent", "1:", "protocol", "ip", "prio", "1", "u32",
       "match", "ip", "sport", str(PORT), "0xffff", "flowid", "1:1")
    sh("tc", "filter", "add", "dev", "lo", "parent", "1:", "protocol", "ip", "prio", "2", "u32",
       "match", "ip", "dport", str(PORT), "0xffff", "flowid", "1:2")


def _request(sock, path: str) -> tuple[float, float, int]:
    """Send GET, return (ttfb_s, transfer_s, bytes)."""
    t0 = time.perf_counter()
    sock.sendall(f"GET /{path} HTTP/1.1\r\nHost: api.weespas.example\r\nUser-Agent: netem\r\n\r\n".encode())
    buf = b""
    first = None
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(65536)
        if first is None:
            first = time.perf_counter()
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    head, _, body = buf.partition(b"\r\n\r\n")
    length = int(next(l.split(b":")[1] for l in head.split(b"\r\n") if l.lower().startswith(b"content-length")))
    while len(body) < length:
        chunk = sock.recv(262144)
        if not chunk:
            raise ConnectionError("closed")
        body += chunk
    return first - t0, time.perf_counter() - first, len(body)


def measure(path: str, n: int, ctx) -> dict:
    cold = {"connect": [], "tls": [], "ttfb": [], "transfer": [], "total": []}
    warm = {"ttfb": [], "transfer": [], "total": []}
    for _ in range(n):
        t0 = time.perf_counter()
        raw = socket.create_connection(("127.0.0.1", PORT), timeout=60)
        t1 = time.perf_counter()
        sock = ctx.wrap_socket(raw, server_hostname="api.weespas.example")
        t2 = time.perf_counter()
        ttfb, xfer, _ = _request(sock, path)
        t3 = time.perf_counter()
        cold["connect"].append(t1 - t0)
        cold["tls"].append(t2 - t1)
        cold["ttfb"].append(ttfb)
        cold["transfer"].append(xfer)
        cold["total"].append(t3 - t0)
        ttfb, xfer, _ = _request(sock, path)          # the same connection, kept alive
        warm["ttfb"].append(ttfb)
        warm["transfer"].append(xfer)
        warm["total"].append(ttfb + xfer)
        sock.close()

    def stats(v):
        s = sorted(v)
        return {"p50_ms": round(statistics.median(s) * 1000, 1),
                "p90_ms": round(s[min(len(s) - 1, int(len(s) * 0.9))] * 1000, 1)}
    return {"cold": {k: stats(v) for k, v in cold.items()}, "warm": {k: stats(v) for k, v in warm.items()}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--n", type=int, default=15)
    ap.add_argument("--profiles", default=",".join(PROFILES))
    args = ap.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("run inside `unshare -rn` (an unprivileged user + network namespace)")
    sh("ip", "link", "set", "lo", "up")
    work = Path(tempfile.mkdtemp(prefix="pe-netem-"))
    (work / "p").mkdir()
    payloads = build_payloads()
    for name, body in payloads.items():
        (work / "p" / name).write_bytes(body)
    sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj",
       "/CN=api.weespas.example", "-keyout", str(work / "k.pem"), "-out", str(work / "c.pem"))
    (work / "srv.py").write_text(SERVER)
    srv = subprocess.Popen([sys.executable, "-c",
                            "import sys, uvicorn; sys.argv=[sys.argv[0], sys.argv[1]]; exec(open(sys.argv[1] + '/../srv.py').read()); "
                            f"uvicorn.run(app, host='127.0.0.1', port={PORT}, log_level='warning', timeout_keep_alive=75, "
                            f"ssl_keyfile='{work / 'k.pem'}', ssl_certfile='{work / 'c.pem'}')",
                            str(work / "p")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        out = {"note": "EMULATED links (tc netem in a network namespace); profile parameters are "
                       "assumptions, not Kenyan measurements. Server time NOT included.",
               "profiles": {k: dict(zip(["one_way_delay_ms", "jitter_ms", "loss_pct", "down_mbit", "up_mbit"], v))
                            for k, v in PROFILES.items()},
               "payload_bytes": {k: len(v) for k, v in payloads.items()}, "results": {}}
        for prof in args.profiles.split(","):
            shape(PROFILES[prof])
            out["results"][prof] = {}
            for name in payloads:
                n = args.n if len(payloads[name]) < 200_000 else max(5, args.n // 3)
                if PROFILES[prof][3] < 1.5 and len(payloads[name]) > 200_000:
                    n = 3
                try:
                    r = measure(name, n, ctx)
                except (OSError, ConnectionError) as exc:      # recorded, not fatal: a profile may break a case
                    out["results"][prof][name] = {"error": type(exc).__name__}
                    print(f"[{prof:13s}] {name:26s} ERROR {type(exc).__name__}", flush=True)
                    continue
                out["results"][prof][name] = r
                print(f"[{prof:13s}] {name:26s} cold total p50 {r['cold']['total']['p50_ms']:8.1f} ms "
                      f"(connect {r['cold']['connect']['p50_ms']}, tls {r['cold']['tls']['p50_ms']}, "
                      f"ttfb {r['cold']['ttfb']['p50_ms']}, transfer {r['cold']['transfer']['p50_ms']})  "
                      f"warm p50 {r['warm']['total']['p50_ms']} ms", flush=True)
        Path(args.out).write_text(json.dumps(out, indent=1))
    finally:
        srv.terminate()
        srv.wait(10)
        subprocess.run(["tc", "qdisc", "del", "dev", "lo", "root"], capture_output=True)
        shutil.rmtree(work, ignore_errors=True)
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
