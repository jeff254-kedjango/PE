# mobility — realtime ride dispatch (the trading layer's dispatch spine)

Live driver positions, ride matching and the server-to-client dispatch downlink:
- drivers send GPS pings over HTTP;
- the matcher finds the nearest drivers with Redis `GEOSEARCH`;
- each driver and rider holds one Server-Sent Events channel, fed through Redis Pub/Sub.

It runs on its own port (:8004) and verifies Weespas-minted RS256 tokens with the public key only. Design:
[`../weespas_trade_architecture.md`](../weespas_trade_architecture.md) §5 and §7 (locked decisions). Project
overview: [`../README.md`](../README.md).

## Status

| Area | State |
|---|---|
| Driver GPS ping uplink (`routers/ping.py`), ride request → nearest drivers → dispatch (`routers/rides.py`), SSE downlink (`routers/events.py`) | **Implemented and verified** (suite below; Redis only) |
| Production boot guard | in production the service refuses to start without its JWT public key |
| Token revocation | **not implemented**: Mobility verifies tokens offline and does not consult the session authority. This is owner decision OD-15 (`docs/insar-city-digital-twin/m5-2/owner-decision-register.md`) |
| Durable store (KYC, ride history), bargain state machine, settlement | **Planned**: later slices of the trading layer (architecture §7); not started |

## Interfaces and dependencies

- **Weespas:** RS256 tokens. The development key pair is in `dev/keys/` and is never committed; create it once as
  `dev/keys/.gitignore` describes, or let the CI scripts create a throwaway pair with `PE_ALLOW_DEV_KEYGEN=1`.
- **Redis:** GEO positions and Pub/Sub.

## Run and test locally

```bash
dev/mobility-backend.sh            # :8004 (venv mobility/.venv)
ci/test-backend.sh mobility        # real Redis; floor 19 tests
```

## Limitations

- The service is Redis-only: no ride history survives a Redis restart.
- There is no revocation path (OD-15). It is also the open item of the platform privacy policy for this service
  (`../docs/privacy/privacy-traceability.md` PRIV-ENF-03); Mobility holds no durable personal store today.
- Its matching is nearest-driver geometry, not a learned model, so the project's deferred real-world evaluation phase
  does not apply to it. Dispatch latency targets are in the project's acceptance register.
