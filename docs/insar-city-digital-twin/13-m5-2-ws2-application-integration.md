# 13 — Milestone 5.2, Workstream 2: application integration with the permanent building identity

> Status: **IMPLEMENTED — NOT ACCEPTED, NOT COMMITTED.** Written under the directive "M5.2 Workstream 2
> implementation and M5.1 full-scale import resumption" on top of `31a5186`. Every change is uncommitted and awaits
> human review and the Project Owner's approval. Test status per component is in §9; anything not listed there as
> PASS has not been shown to work. No real listing, shop or InSAR record has been linked: the registry of permanent
> identities is still empty on real data (no admission policy is approved — [owner decisions](m5-1/owner-decisions.md)
> D-1), so every outcome on real data today would be `unresolved`.

Workstream 1 ([12](12-m5-2-identity-operations.md)) issues the permanent building identity, `wsp_id`. This workstream
ties the applications' own records to it. It adds **no** second identifier, **no** second registry and **no**
application-side substitute: the twin stays the only place an identity is issued, and `asset_xref` stays the only
place a native identifier is tied to one (ADR-0003; 12 §11).

## 1. Vocabulary

| Term | Meaning |
|---|---|
| permanent identity | `wsp_id` (`wsp:building:<ULID>`), issued only by the twin (WS1) |
| native identifier | an application's own key: `properties.id` (Weespas listing), `shops.id` (Commerce shop), `insar:<aoi>:building:<n>` (InSAR building record of one dataset generation) |
| reference | a row of `asset_xref` that says "this native identifier currently names this building". Never an identity; registering one creates, changes, merges or retires no asset |
| unresolved / ambiguous | no building, or more than one, is established for the identifier. Nothing is linked and nothing is guessed |

## 2. Design

```
 application database                          twin database (twin_worker)
 ───────────────────                           ───────────────────────────
 export  ──►  reference bundle (file, 0600) ──► python -m PE.twin.identity link-references
                                                   one transaction per reference → asset_xref (+ lineage event)
 apply   ◄──  result (file, 0600)          ◄──  outcome per reference: wsp_id or the reason there is none
 local column / table next to the native record
```

- **Why files and a worker, not an API call.** The twin API holds no write credential by design (12 §10) and there is
  no service credential for it. The producer → twin bundle is the boundary already used by the InSAR, M3 and rainfall
  publications. No application receives a credential of the twin database and none writes to it.
- **How a building is established.** Either the application names the `wsp_id` (`ws2:application_asserted`; it must
  exist, be a building, be active), or it gives a point and the point lies inside the current footprint of **exactly
  one** active building (`ws2:point_in_footprint`). There is no nearest-building search, no radius, no address or name
  matching and no confidence model. Every reference is stored `review_state = 'unreviewed'`.
- **Stability.** One open reference per native identifier (unique index). Re-applying a bundle changes nothing. A
  building that was named explicitly is not overridden by a later point. A point-derived reference whose point no
  longer establishes its building is closed (kept as history), so the registry never keeps serving a building that is
  no longer established. An open reference to *another* building is a `conflict`, left in force and reported; it moves
  only with `--replace`. An InSAR record key in a **new dataset generation** is another record and replaces the old
  generation's reference.
- **Database enforcement (migration `0013`).** For the three namespaces a trigger refuses, for any writer: a non-native
  identifier, an InSAR key without its generation, a target that is not a building (so never a dwelling), and a target
  that is not active.

Outcomes per reference: `linked`, `already_linked`, `refreshed`, `relinked`, `unlinked`, `not_linked`, `conflict`,
`unresolved`, `ambiguous`, `invalid`. Formats: `pe-identity-reference-bundle/1`, `pe-identity-reference-result/1`
(self-hashed; `twin/identity/references.py` is authoritative).

## 3. Twin

| Change | Where |
|---|---|
| three `data_source` namespaces (`weespas.property` restricted, `commerce.shop`, `insar.building_id`), the one-open-reference index, the reference trigger | `twin/migrations/0013_native_references.sql`; guard registered in `ops/db/privileges.py` |
| link / unlink / resolve / bundle handling | `twin/identity/references.py`; `python -m PE.twin.identity link-references BUNDLE --out RESULT [--dry-run] [--replace]` |
| listing references shown to identity reviewers only — in `/v1/assets/{wsp_id}/xrefs`, `/v1/xrefs/resolve` and `/v1/assets/{wsp_id}/lineage` | `twin/api/queries.py`, `twin/api/app.py` |
| `GET /v1/assets/{wsp_id}/observations` — InSAR observations of the records that refer to the building | same |

## 4. Weespas listings

- Table `listing_building_identity` (listing id → `wsp_id`, status, method, result hash); Alembic revision
  `f9a0b1c2d3e4`. Listing ids, listing data and the existing InSAR `BuildingLink` flow are unchanged.
- `python -m PE.weespas.scripts.building_references export --out FILE` / `apply RESULT`. Active listings are exported
  with their exact stored point; withdrawn listings that hold an identity are exported as `unlink`. The output path is
  refused inside the repository.
- `GET /api/v1/properties/{id}/building-identity`: the owning agent only (no administrator bypass).
- A listing never creates a building: an unresolved listing is stored as `unresolved` with no `wsp_id`.

## 5. Commerce shops

- `shops.wsp_id`, `building_identity_status`, `building_identity_checked_at` (additive DDL). `shops.id` is unchanged.
  Several shops may hold the same `wsp_id`.
- `python -m PE.commerce.scripts.building_references export|apply`.
- `POST /api/v1/shops/by-building` (shops of up to 50 buildings; linked shops only), `GET /api/v1/shops/{id}/building`,
  and `wsp_id` added to the items of `/shops/by-property` and to the shop record (shown only when `linked`).

## 6. InSAR building records and observations

- `python -m scripts.building_references export|apply` (InSAR backend). One reference per building of the **active**
  generation, by a point inside its footprint; a result of another generation is refused.
- The links are kept in a side file `data/identity/<generation>.json`, outside the sealed generation. Parquet files,
  DuckDB views, measurement values, timestamps and the binary AOI bundle are untouched.
- `Building`, `BuildingAtDate` and `BuildingTimeSeries` responses gain an optional `wsp_id`.
- In the twin, observations are **not re-pointed**: they are append-only and keep `subject_ref`. They reach a building
  at read time, only through an open reference of the same generation.

## 7. "Weespas service lookup" — interpretation, for the owner's confirmation

The repository has no feature named "service lookup". The existing feature that looks up services for buildings is
the shops-on-map pipeline (`GET /api/v1/insar/shops/near`). This workstream interprets the requirement as:

- `GET /api/v1/insar/shops/by-building?wsp_id=… | listing_id=… | shop_id=…` — the shops in one building, named by
  exactly one reference. Only an established building returns shops; every other case returns an explicit resolution
  (`unresolved`, `ambiguous`, `conflict`, `invalid`, `unchecked`) and **no shops**. There is no fallback by proximity,
  AOI or property stitch. A `listing_id` works for the listing's owning agent only; for anyone else it answers exactly
  like an unknown listing.
- `GET /api/v1/insar/shops/near` keeps its behaviour and response fields, and withholds a shop from a building when the
  shop's and the listing's permanent identities are both known and differ (`identity_conflicts` counts them).

If "service lookup" means something else, this part needs to be redone against that meaning.

## 8. Security and privacy

| Subject | Rule | Enforced by |
|---|---|---|
| which building a listing is in | as sensitive as the listing's exact location (PRIV-DEF-02): owner only in Weespas; identity reviewers only in the twin API; never in a public listing response, a shops-on-map pin, a log line or a command summary | Weespas owner check; twin `RESTRICTED_REFERENCE_SOURCES`; 0600 bundle and result files |
| dwellings | cannot be referenced at all | twin module and migration `0013` trigger |
| writes to the registry | `twin_worker` only; applications and the twin API cannot | role model (unchanged) |
| input | identifiers, coordinates, formats, sizes and hashes validated on both sides; a tampered or foreign bundle or result is refused as a whole | `check_bundle`, application `check_result` |

**Carried forward, unresolved — OD-12.** The database-level read restriction is still not in place: `twin_api` and
`twin_reviewer` can read every row, now including `weespas.property` references, with SQL. The API filter above does
not change that. PRIV-DWL-03 / PRIV-05 stay as recorded; nothing here claims the finding is corrected.

**New privacy observation (pre-existing behaviour, not changed here).** `GET /insar/shops/near` already returns a
listing id next to the InSAR building it was matched to, to any signed-in map user. That is the same kind of
disclosure this workstream avoids for `wsp_id`; whether it should remain is an owner decision.

## 9. Test status

See the Workstream 2 handover for the commands and counts of the run that accompanies this document. Statuses use the
standard vocabulary (PASS / FAIL / NOT RUN / BLOCKED / NOT VERIFIED).

## 10. Known limitations and unverified assumptions

- No real data was linked; matching by containment has not been evaluated on real listings, shops or InSAR records.
- Geocoded listing and shop points that fall just outside a footprint stay `unresolved`; no tolerance was invented.
- A bundle holds at most 200 000 references; a larger InSAR generation cannot be exported in one bundle yet.
- The InSAR API reads the identity side file at start-up only.
- InSAR records that disappear in a new generation keep their old-generation reference open in the twin until
  unlinked; it carries its generation and is never joined to observations of another generation.
- The Weespas admin "any listing" path and the Commerce `ShopOut` exposure are unchanged baselines
  ([access matrix](../privacy/access-matrix.md)).
- The professional data-upload capability is a separate, future feature; nothing here implements or replaces it.
