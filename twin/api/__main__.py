"""python -m PE.twin.api [--host 127.0.0.1] [--port 8005] — the twin API under uvicorn (development / single node).

:8005, not :8003 — the commerce service has held :8003 since before M5 (dev/commerce-backend.sh, the Weespas
commerce client, the monitoring probes); WS1.a gave the twin API the same port (M5.2 acceptance-gap closure).
Production runs `uvicorn PE.twin.api.app:app` behind the gateway (deploy/), with the environment of
deploy/twin.env.prod.example."""
from __future__ import annotations

import argparse

import uvicorn


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.api", description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8005)
    a = ap.parse_args(argv)
    uvicorn.run("PE.twin.api.app:app", host=a.host, port=a.port, log_level="info", access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
