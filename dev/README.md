# PE/dev — local launchers for the whole stack

Weespas, InSAR, Commerce, Mobility and the twin API, each on its own port and (for the backends) its own Python
venv. The venvs are **mandatory**: each service has its own lock. Weespas, Commerce and the twin run on the same
Python (3.12.16, `ci/python-version`) with the same version of every package they share (`ci/README.md`); InSAR and
mobility run on Python 3.12 too (since 2026-12-02; `ci/lib.sh pe_python_version`), each with its own pins — they cannot
share an environment with the others. Create their `.venv` with `python3.12`, not the system `python3` (3.10 on
Ubuntu 22.04, end of life), and install with the lock: `pip install -r requirements.txt -c ../ci/constraints/mobility.txt`
(InSAR: `-c ../../ci/constraints/insar.txt`).

## Ports (no collisions)

| Service | Port | Venv | Launcher |
|---|---|---|---|
| Weespas backend (FastAPI) | **8000** | `weespas/.venv` — **Python 3.12** (`weespas/requirements.txt` pins Pillow 13, which needs ≥ 3.11) | `weespas-backend.sh` |
| Weespas Celery workers | — (broker `/1`) | `weespas/.venv` | `weespas-celery.sh` |
| Weespas frontend (Vite) | **5174** | node | `weespas-frontend.sh` |
| InSAR read app (FastAPI) | **8002** | `InSAR-Final-main/backend/.venv` | `insar-backend.sh` |
| InSAR control API (FastAPI) | **8001** | InSAR venv | `insar-control.sh` |
| InSAR pipeline Celery | — (broker `/2`) | InSAR venv | `insar-celery.sh` |
| InSAR frontend (Vite) — also the twin web client (identity-review workbench, `?view=identity`) | **5173** | node | `insar-frontend.sh` |
| Commerce backend (FastAPI) | **8003** | `commerce/.venv` | `commerce-backend.sh` |
| Commerce expiry sweeper (not Celery) | — | `commerce/.venv` | `commerce-sweeper.sh` |
| Commerce demo seeders (LOCAL / DEMO ONLY; double-gated off in production) | — | `commerce/.venv` | `commerce-trending-demo.sh`, `commerce-viewer-demo.sh` |
| Mobility backend (FastAPI, Redis) | **8004** | `mobility/.venv` | `mobility-backend.sh` |
| Twin API (FastAPI; a LOCAL, DISPOSABLE twin database only) | **8005** | `.ci-work/venvs/twin` (`TWIN_VENV`) | `twin-api.sh` |
| Twin adjudication worker (applies reviewer decisions as `twin_worker`) | — | twin venv | `twin-adjudications.sh` |

`8000` stays Weespas because **ngrok already forwards there** for the M-Pesa STK
callback (`/api/v1/billing/mpesa/callback`). Redis is shared but DB-separated:
weespas cache `/0`, weespas celery `/1`, InSAR celery `/2`.

## First-time setup

```bash
# Backends — each venv already created; recreate with:
#   python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
# (InSAR also needs the DuckDB spatial extension once:
#   .venv/bin/python -c "import duckdb; duckdb.connect().execute('INSTALL spatial')" )

# Frontends:
( cd ../weespas-frontend && npm install )
( cd ../InSAR-Final-main/frontend && npm install )

# Shared dev config (admin token for InSAR rebuilds, identity-bridge secret, and the two
# session-authority credentials):
cp dev.env.example dev.env   # then edit
```

Commerce, InSAR and the twin API authorize every signed-in request by asking Weespas whether the session is
still signed in (`POST /internal/auth/introspect`, SECURITY.md §11.12). Set
`PE_COMMERCE_INTROSPECTION_SECRET`, `PE_INSAR_INTROSPECTION_SECRET` and `PE_TWIN_INTROSPECTION_SECRET` in `dev.env`
(three different random values, e.g. `openssl rand -hex 32`); the launchers hand each to both ends.
Without them, Trade, the risk map and the twin API answer 503 to every signed-in request: they fail closed. They
do not fall back to accepting tokens. Weespas must be running for any of them to serve signed-in users.

The twin API also needs `PE_TWIN_API_DATABASE_URL` (role `twin_api`) and `PE_TWIN_REVIEW_DATABASE_URL` (role
`twin_reviewer`), the worker `PE_TWIN_WORKER_DATABASE_URL` (role `twin_worker`) — all pointing at a local,
disposable twin database (`dev.env.example`).

**Development key pair.** Weespas signs the tokens that Commerce, Mobility, InSAR and the twin API verify with an
RS256 key pair under `dev/keys/` (`dev/keys/.gitignore` says how to create it once). The pair is never committed and
the CI scripts do not create it on a developer machine. Without it, Weespas signs those tokens HS256 and every
verifying service refuses them (Commerce answers 503 to protected requests; `twin-api.sh` refuses to start without
the public key). This checkout currently holds no pair (`dev/keys/` has only its `.gitignore`).

## Run (one terminal per server)

```bash
./weespas-backend.sh     # :8000   ← ngrok target
./weespas-frontend.sh    # :5174
./insar-backend.sh       # :8002
./insar-frontend.sh      # :5173  (proxies /api → :8002)
./insar-control.sh       # :8001  (needs INSAR_ADMIN_TOKEN for rebuilds)
./weespas-celery.sh      # only if testing async weespas tasks / billing reconcile
./insar-celery.sh        # only if running a pipeline rebuild
./commerce-backend.sh    # :8003  (Trade; plus ./commerce-sweeper.sh for negotiation expiry)
./mobility-backend.sh    # :8004
./twin-api.sh            # :8005  (plus ./twin-adjudications.sh to apply reviewer decisions)
```

For the M-Pesa flow you only need: **weespas-backend** (ngrok → 8000) +
**weespas-frontend**. Each launcher refuses to start if its port is already taken.
