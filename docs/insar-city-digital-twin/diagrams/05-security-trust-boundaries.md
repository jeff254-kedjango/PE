# Diagram 5 — Security, access control and trust boundaries

Builds on `SECURITY.md` §1, §2 and §11.12. Details: [06](../06-security-privacy-governance.md).

```mermaid
flowchart LR
  subgraph internet["Untrusted: internet"]
    anon["Public user"]
    user["Signed-in user, owner, professional, institution"]
  end
  subgraph edge["Edge boundary"]
    gw["Gateway: TLS 1.2 and 1.3, internal paths blocked"]
  end
  subgraph appzone["Application zone"]
    twinapi["twin-api: enforces access class"]
    wapi["Weespas API: identity provider"]
    authz["Weespas authority: session introspection, fail closed"]
    iapi["InSAR read API: RS256 bearer"]
  end
  subgraph datazone["Data zone: no direct internet access"]
    twindb[("twin PostGIS with row-level security")]
    obj[("Object storage: evidence encrypted")]
    audit[("Append-only audit log")]
    wpg[("Weespas Postgres")]
  end
  anon -->|"C0 and C1 only"| gw
  user -->|"session token"| gw
  gw --> twinapi
  gw --> wapi
  gw --> iapi
  twinapi -->|"introspect with service secret"| authz
  iapi -->|"introspect with service secret"| authz
  authz --> wpg
  wapi --> wpg
  twinapi --> twindb
  twinapi -->|"signed short-lived URLs"| obj
  twinapi --> audit
```

Trust rules:

1. Only Weespas issues identity.
2. Every service introspects sessions and fails closed.
3. C3, C4 and C5 data is never served from public tiles.
4. Evidence files are reached only through short-lived signed URLs after an authorisation check.
