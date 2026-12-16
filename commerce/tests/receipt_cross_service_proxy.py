#!/usr/bin/env python3
"""A fault-injecting LOOPBACK HTTP proxy for the running-services receipt verification (WP-C10; driven by
tests/test_receipt_cross_service_processes.py — never used by an application).

It runs as its OWN process between the Commerce receipt-outbox dispatcher and the Weespas consumer:

    dispatcher process ──HTTP──▶ this proxy (127.0.0.1:LISTEN) ──HTTP──▶ Weespas uvicorn (127.0.0.1:UPSTREAM)

and decides, per request, what reaches Weespas and what comes back. Standard library only; it binds 127.0.0.1 only
and forwards to a 127.0.0.1 upstream only (anything else is refused at start).

FAULTS (one per request, from a script):
  before delivery (Weespas never sees the event)
    reset           read the request, then close with TCP RST — no answer        → Commerce records "unreachable"
    hang            read the request, answer nothing until the client gives up    → "timeout"
    503             answer 503 itself                                             → "http-503"
    garbage-before  answer 200 with an HTML page itself                           → "answer-invalid"
  after delivery (Weespas FILED the notification; its answer is lost or spoiled)
    lost            forward, read Weespas's answer, then hang and drop it         → "timeout"
    502-after       forward, answer 502                                           → "http-502"
    garbage-after   forward, answer 200 with an HTML page                         → "answer-invalid"
    truncated-after forward, send half a status line, close                       → "unreachable"
  ok                forward and relay Weespas's answer unchanged
  connection-level (not per request): the control command ``refuse`` CLOSES the listening socket for N seconds — the
  dispatcher then meets a real ECONNREFUSED ("unreachable"), and the proxy sees nothing (no log line).

SCRIPTS. Each event id gets ONE script (a list of faults, consumed one per request; exhausted = ok). A script is
taken from the FIFO queue the first time an event id is seen (``POST /queue {"scripts": [[...], ...]}``), or pinned
in advance (``POST /pin {"event_id": ..., "script": [...]}``). Events seen with an empty queue get [].

CONTROL (its own loopback port; JSON): GET /log → every request seen [{seq, at, event_id, fault, forwarded,
upstream_status}], GET /stats, POST /queue, POST /pin, POST /refuse {"seconds": s}, POST /hang {"seconds": s}.

Usage: python receipt_cross_service_proxy.py --listen PORT --upstream PORT --control PORT [--hang-seconds S]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import socket
import struct
import sys
import time

FAULTS = ("ok", "reset", "hang", "503", "garbage-before", "lost", "502-after", "garbage-after", "truncated-after")
FORWARDING = {"ok", "lost", "502-after", "garbage-after", "truncated-after"}
HOST = "127.0.0.1"


class Proxy:
    def __init__(self, listen: int, upstream: int, hang_s: float):
        self.listen, self.upstream, self.hang_s = listen, upstream, hang_s
        self.queue: list[list[str]] = []
        self.scripts: dict[str, list[str]] = {}
        self.assigned: dict[str, list[str]] = {}
        self.log: list[dict] = []
        self.server: asyncio.base_events.Server | None = None
        self.refusals: list[dict] = []
        self.connections = 0

    # ---- scripting
    def fault_for(self, eid: str) -> str:
        if eid not in self.scripts:
            script = self.queue.pop(0) if self.queue else []
            self.scripts[eid] = list(script)
            self.assigned[eid] = list(script)
        q = self.scripts[eid]
        return q.pop(0) if q else "ok"

    # ---- the data path
    async def start_listening(self) -> None:
        self.server = await asyncio.start_server(self.handle, HOST, self.listen, reuse_address=True)

    async def refuse(self, seconds: float) -> None:
        if self.server is None:
            return
        started = time.time()
        self.server.close()
        await self.server.wait_closed()
        self.server = None
        await asyncio.sleep(seconds)
        await self.start_listening()
        self.refusals.append({"from": started, "to": time.time(), "seconds": seconds})

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=30)
            length = 0
            for line in head.split(b"\r\n")[1:]:
                name, _, value = line.partition(b":")
                if name.strip().lower() == b"content-length":
                    length = int(value.strip())
            body = await reader.readexactly(length) if length else b""
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, asyncio.LimitOverrunError, ConnectionError,
                ValueError):
            writer.close()
            return
        try:
            eid = str(json.loads(body).get("event_id", "?"))
        except (ValueError, AttributeError):
            eid = "?"
        fault = self.fault_for(eid)
        entry = {"seq": len(self.log) + 1, "at": time.time(), "event_id": eid, "fault": fault,
                 "forwarded": fault in FORWARDING, "upstream_status": None,
                 "body": body.decode("utf-8", errors="replace")[:4000]}
        self.log.append(entry)
        try:
            if fault == "reset":
                sock = writer.get_extra_info("socket")
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                writer.transport.abort()
                return
            if fault == "hang":
                await asyncio.sleep(self.hang_s)
                writer.close()
                return
            if fault == "503":
                await self.answer(writer, 503, b'{"detail":"synthetic proxy overload"}', "application/json")
                return
            if fault == "garbage-before":
                await self.answer(writer, 200, b"<html>synthetic proxy page</html>", "text/html")
                return
            status, raw = await self.forward(head, body)
            entry["upstream_status"] = status
            if fault == "lost":
                await asyncio.sleep(self.hang_s)
                writer.close()
            elif fault == "502-after":
                await self.answer(writer, 502, b"synthetic bad gateway", "text/plain")
            elif fault == "garbage-after":
                await self.answer(writer, 200, b"<html>synthetic proxy page</html>", "text/html")
            elif fault == "truncated-after":
                writer.write(b"HTTP/1.1 2")
                await writer.drain()
                sock = writer.get_extra_info("socket")
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                writer.transport.abort()
            else:
                writer.write(raw)
                await writer.drain()
                writer.close()
        except (ConnectionError, OSError) as exc:
            entry["proxy_error"] = type(exc).__name__
            writer.close()

    async def forward(self, head: bytes, body: bytes) -> tuple[int | None, bytes]:
        """The request to Weespas as it came (Host rewritten, Connection: close); its full answer."""
        lines = head.rstrip(b"\r\n").split(b"\r\n")
        out = [lines[0]]
        for line in lines[1:]:
            name = line.partition(b":")[0].strip().lower()
            if name in (b"host", b"connection", b"keep-alive"):
                continue
            out.append(line)
        out += [f"Host: {HOST}:{self.upstream}".encode(), b"Connection: close"]
        try:
            r, w = await asyncio.open_connection(HOST, self.upstream)
        except OSError:
            return None, (b"HTTP/1.1 502 Bad Gateway\r\nContent-Type: text/plain\r\nContent-Length: 16\r\n"
                          b"Connection: close\r\n\r\nupstream refused")
        w.write(b"\r\n".join(out) + b"\r\n\r\n" + body)
        await w.drain()
        raw = await r.read()
        w.close()
        try:
            status = int(raw.split(b" ", 2)[1])
        except (IndexError, ValueError):
            status = None
        return status, raw

    @staticmethod
    async def answer(writer, status: int, payload: bytes, ctype: str) -> None:
        reason = {200: "OK", 502: "Bad Gateway", 503: "Service Unavailable"}.get(status, "X")
        writer.write(f"HTTP/1.1 {status} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(payload)}\r\n"
                     f"Connection: close\r\n\r\n".encode() + payload)
        await writer.drain()
        writer.close()

    # ---- the control plane
    async def control(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            method, path = head.split(b" ", 2)[:2]
            length = 0
            for line in head.split(b"\r\n")[1:]:
                name, _, value = line.partition(b":")
                if name.strip().lower() == b"content-length":
                    length = int(value.strip())
            body = json.loads(await reader.readexactly(length)) if length else {}
            out = self.command(method.decode(), path.decode(), body)
            status = 200
        except Exception as exc:                                  # noqa: BLE001 - a control error is answered
            out, status = {"error": f"{type(exc).__name__}: {exc}"}, 400
        payload = json.dumps(out).encode()
        writer.write(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {len(payload)}\r\n"
                     f"Connection: close\r\n\r\n".encode() + payload)
        await writer.drain()
        writer.close()

    def command(self, method: str, path: str, body: dict):
        if method == "GET" and path == "/log":
            return self.log
        if method == "GET" and path == "/stats":
            return {"requests": len(self.log), "connections": self.connections, "queued_scripts": len(self.queue),
                    "events": len(self.scripts), "refusals": self.refusals, "listening": self.server is not None,
                    "by_fault": {f: sum(1 for e in self.log if e["fault"] == f) for f in FAULTS},
                    "assigned": self.assigned}
        if method == "POST" and path == "/queue":
            scripts = body["scripts"]
            for s in scripts:
                bad = [f for f in s if f not in FAULTS]
                if bad:
                    raise ValueError(f"unknown faults {bad}")
            self.queue.extend([list(s) for s in scripts])
            return {"queued": len(self.queue)}
        if method == "POST" and path == "/pin":
            self.scripts[body["event_id"]] = list(body["script"])
            self.assigned[body["event_id"]] = list(body["script"])
            return {"pinned": body["event_id"]}
        if method == "POST" and path == "/refuse":
            asyncio.get_running_loop().create_task(self.refuse(float(body["seconds"])))
            return {"refusing": float(body["seconds"])}
        raise ValueError(f"unknown command {method} {path}")


async def main_async(a) -> None:
    p = Proxy(a.listen, a.upstream, a.hang_seconds)
    await p.start_listening()
    ctl = await asyncio.start_server(p.control, HOST, a.control, reuse_address=True)
    print(f"receipt fault proxy: listen {HOST}:{a.listen} → upstream {HOST}:{a.upstream}; control {HOST}:{a.control}",
          flush=True)
    async with ctl:
        await ctl.serve_forever()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--listen", type=int, required=True)
    ap.add_argument("--upstream", type=int, required=True)
    ap.add_argument("--control", type=int, required=True)
    ap.add_argument("--hang-seconds", type=float, default=2.0)
    a = ap.parse_args(argv)
    try:
        asyncio.run(main_async(a))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
