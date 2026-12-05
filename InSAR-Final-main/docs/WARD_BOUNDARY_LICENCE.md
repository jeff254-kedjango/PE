# Ward boundary source — licence record (geoBoundaries KEN ADM3)

Research date: 2026-12-05 (fetches 10:51–10:54 UTC). This file records what the publisher and the upstream author
state, and what follows from the licence texts. It is **not legal advice and not a legal determination**; the
ADR-0008 legal review stays PENDING.

## Status

**NOT VERIFIED — the declared licence is consistent (CC BY 4.0 at the publisher's per-boundary metadata, in the
ZIP's own metadata, and in the upstream author's `LICENSE.md`), and the "ODbL" reading is a package/collection-level
label, not this boundary's licence; but the upstream author's README states the wards were digitised from IEBC 2012
delimitation maps, a KNBS/SID 2013 publication and OpenStreetMap (ODbL), and no evidence shows that the rights in
those inputs permit the CC BY 4.0 grant (chain of title not established).**

Separate finding (compliance gap, curable): `wards.csv`, `frame-plan.json` and `frame-plan.md` of
`frame-plan-20261204-a0c3353b056b` contain ward names and geoBoundaries shape IDs and are in a **public** GitHub
repository (`jeff254-kedjango/PE`, `isPrivate: false`; blob `2dbb9df9…` of `wards.csv` is on `origin/main`) without the
attribution that CC BY 4.0 §3(a) requires when Licensed Material is Shared. See §5.

## 1. Source identity

| Item | Value | Evidence |
|---|---|---|
| Publisher (aggregator) | geoBoundaries, William & Mary geoLab — gbOpen | API, ZIP metadata |
| boundaryID | `KEN-ADM3-90231094` | API `boundaryID`; ZIP `geoBoundaries-KEN-ADM3-metaData.json` |
| Canonical type / units | `Ward`, `admUnitCount` 1452 | API |
| boundaryYear / boundaryYearRepresented | `2020` / `2020` (geoBoundaries' assignment; the upstream is a 2017 digitisation of the 2012 IEBC delimitation) | API; upstream README / commits |
| buildDate | `Nov 02, 2026` (ZIP members dated 2026-11-02 01:37) | API; `unzip -l` |
| sourceDataUpdateDate | `Thu Jan 19 07:31:04 2023` — equals the `Cleared history` commit `b7dd6a55` of `sourceData/gbOpen/KEN_ADM3.zip` in wmgeolab/geoBoundaries (2023-01-19T12:31:04Z), i.e. a repository-history artefact, **not** an upstream data update | GitHub commits API |
| Snapshot | `https://www.geoboundaries.org/data/snapshots/1c423398df24ddf6e730b116567d2181c9782778d0459c3f3b76ca2f9f12b6bc/gbOpen/KEN/ADM3/geoBoundaries-KEN-ADM3-all.zip` (no numbered release/commit recorded) | API `staticDownloadLink`; `ACQUISITION.json` |
| Archive | `geoBoundaries-KEN-ADM3-all.zip`, 6 575 017 B, SHA-256 `2cfeddd5dca7800b214a8c67b401b10030ed015954eb6345738c707a6755d4c4` — **matches** MANIFEST.json | `sha256sum` of local file |
| Member used | `geoBoundaries-KEN-ADM3.geojson`, SHA-256 `904690cd7680e0ae99eb812955c23650b037476bb42e6aea7ba3cb2173b843cf` — matches MANIFEST.json | `unzip -p … \| sha256sum` |
| Upstream source (`boundarySource`) | "Benedict Aboki Omare and George Omare" | API; ZIP metadata |
| Upstream URL (`boundarySourceURL`, `licenseSource`) | `https://github.com/benaboki/Kenya-County-Assembly-Boundaries` | API |
| Upstream version | default branch `master`; last change to `kenya_county_assemblies.geojson` = commit `096060f78c333362137c60612029517f5394ca73` (2017-08-16); last push 2020-05-17 (README only, `7ee2ae5d…`). Which upstream commit geoBoundaries ingested is **not recorded** | GitHub API |
| Upstream licence | `LICENSE.md` added 2017-07-31 (`df7a88b9…`, before the data commits); GitHub detects `CC-BY-4.0`; file is the unmodified CC BY 4.0 legal code (18 650 B, SHA-256 `7e7170e3…c8a2661`) | GitHub license API |
| Upstream declared inputs | README "References: 1. Proposed Constituency and County Assembly Wards … IEBC, 9th January 2012. 2. Exploring Kenya's Inequality … KNBS and SID 2013. 3. OpenStreetMap"; "Digitized using QGIS … Georeferencer"; "Scale = 1: 50,000" | GitHub README |

### Local file evidence (read-only)

`~/.local/share/pe-m7-insar/boundaries/geoboundaries-ken-adm3-2026-12-04/`

| File | Bytes | SHA-256 | Notes |
|---|---|---|---|
| `geoBoundaries-KEN-ADM3-all.zip` | 6 575 017 | `2cfeddd5dca7800b214a8c67b401b10030ed015954eb6345738c707a6755d4c4` | matches MANIFEST |
| `api-ADM3.json` | 2 080 | `30c2c236cae0c10dfcff8b04e5fffb1b3897948d2e3478ead848211604cd658d` | byte-identical to today's API answer |
| `ACQUISITION.json` | 1 685 | — | acquired 2026-12-04T16:27:38Z, HTTPS, 0 redirects, `committed_to_repository: false`, `licence_status: … NOT VERIFIED independently` |
| ZIP member `geoBoundaries-KEN-ADM3-metaData.json` | 1 382 | `6eca31080220bb59a1f804a878cf995a60789080adb49e77ec6f315e8d5ac423` | licence fields identical to the API |
| ZIP member `geoBoundaries-KEN-ADM3-metaData.txt` | 1 044 | `11f9ae5111c17020ae99603af8d76396bff73336958dd2e05b37a8cc38f58e1c` | "License: Creative Commons Attribution 4.0 International (CC BY 4.0)"; "License Notes: " (empty) |
| ZIP member `CITATION-AND-USE-geoBoundaries.txt` | 4 316 | `f6ea7572bea6036c4cdcacf8c0ca7bf09098d4e600d19546d7432533e9a290d5` | see quotes below |

No other copy of the ADM3 file or its metadata exists in the repository or under `~` (search excluded
`node_modules`). The geometry was not extracted.

## 2. Evidence table (fetched 2026-12-05)

Durable copy of the fetch log and the key documents (the geoBoundaries API answer, the upstream `LICENSE.md` and
README record) with their SHA-256: `docs/evidence/ward-boundary-licence-2026-12-05/` (`SHA256SUMS`); the other
fetched pages (HTML licence texts, commit lists, HDX package records) were kept in session scratch only — the
commit lists carry third-party contributor e-mail addresses and were deliberately not committed. `gh api` = authenticated GitHub REST GET
(the anonymous calls hit the rate limit, 403, logged for completeness).

| UTC | URL | HTTP | Bytes | SHA-256 |
|---|---|---|---|---|
| 10:51:00 | https://www.geoboundaries.org/api/current/gbOpen/KEN/ADM3/ | 200 | 2 080 | `30c2c236cae0c10dfcff8b04e5fffb1b3897948d2e3478ead848211604cd658d` |
| 10:51:01–03 | https://api.github.com/repos/benaboki/Kenya-County-Assembly-Boundaries (+ `/license`, `/contents/`, `/commits`), anonymous | 403 (rate limit) | 279 each | `e7f1a1fb909fc693717e7d742ee68c46fee2e6ae8058b748f4fb4f89f716faed` |
| 10:51:19 | https://api.github.com/repos/benaboki/Kenya-County-Assembly-Boundaries (gh api) | 200 | 6 795 | `2b69399f0a613f4b5be15983bb6239baa1dcaaa6a93137e37a916a0c058624da` |
| 10:51:20 | …/Kenya-County-Assembly-Boundaries/license (gh api) | 200 | 26 832 | `fdb98f4c4277c5a89e8b5ab12ee0146225fa9d38030ecd65051def75addb3ba8` |
| 10:51:21 | …/Kenya-County-Assembly-Boundaries/contents/ (gh api) | 200 | 9 894 | `89f5a3bc4869e7bcb2c7c39eb68b987b5f38bd98608191c4871f613cd2ac7afc` |
| 10:51:22 | …/Kenya-County-Assembly-Boundaries/commits?per_page=30 (gh api) | 200 | 85 108 | `77bf5149a0458c075b982939c25ed436999f16594a5892d2c58fd4c030ccf5bb` |
| 10:51:35 | …/Kenya-County-Assembly-Boundaries/contents/README.md (gh api) | 200 | 4 553 | `610d897d8b48e08c0f3ca55614e100a424c21d29fcb8cd5b6b585a23e37b296f` |
| 10:51:36 | …/Kenya-County-Assembly-Boundaries/commits?path=LICENSE.md (gh api) | 200 | 3 414 | `7e5416b7d16eab515cd6219d46cef0a4bcc89a2d886c17437810e7d046d3d2c2` |
| 10:54:07 | …/Kenya-County-Assembly-Boundaries/commits?path=kenya_county_assemblies.geojson&per_page=5 (gh api) | 200 | 17 407 | `388674c5005f95b9caae4271972d84d5f2792dd482e536c989625bfbf42b27ac` |
| 10:51:49 | https://data.humdata.org/api/3/action/package_show?id=geoboundaries-admin-boundaries-for-kenya | 200 | 91 822 | `db647152747ba2f7fe1e1b338cfd87febdab1d73cf89f234e4e7a8a30f5c3353` |
| 10:51:51 | https://data.humdata.org/api/3/action/package_show?id=administrative-wards-in-kenya-1450 | 200 | 6 663 | `742cd9c24c0791092d775b1ea10ace6b2314237b8c7c2e09fdfeee000e5a90df` |
| 10:51:52 | https://data.humdata.org/api/3/action/package_show?id=cod-ab-ken | 200 | 16 865 | `75cd33e53d5fc50cacc988549b1d2fd145e161ad7b9683e056a8787a173cbbd1` |
| 10:52:14 | https://www.geoboundaries.org/index.html (→ https://www.geoboundaries.org/, 1 redirect) | 200 | 14 076 | `dd27fdf5fef647584b58069f7df5749415a8121a35cd353aa7305734576de2d8` |
| 10:52:14 | https://creativecommons.org/licenses/by/4.0/legalcode.en | 200 | 49 500 | `af85d252aa55c8ccc33d2a89f2e16b766a1868e634f1d0ba1d401ab69320eca2` |
| 10:52:16 | https://creativecommons.org/licenses/by/4.0/deed.en | 200 | 32 708 | `b50a41ceeda16673bf99e5ba38b0a578a4ff8d3e72b5fd6cdc6b80155531554b` |
| 10:52:17 | https://opendatacommons.org/licenses/odbl/1-0/ | 200 | 51 176 | `b8d8aebb21bf405f93f6e21bbf0d8f0a749844f9812ec58692f189add6402b47` |
| 10:52:18 | https://zenodo.org/badge/latestdoi/98873536 (README DOI badge link) | 404 | 15 307 | `dd8168fbc55f7316480b0029fbc217f499afc70da954dd7e0d0c2e0e589c4a6a` |
| 10:52:19 | https://api.github.com/repos/wmgeolab/geoBoundaries/contents/releaseData/gbOpen/KEN/ADM3 (gh api) | 200 | 18 712 | `3bf14d11a160c9c903183d491cbc63768465db96c1375dac5d6df2cf8d697cb4` |
| 10:52:20 | https://api.github.com/repos/wmgeolab/geoBoundaries/commits?path=sourceData/gbOpen/KEN_ADM3.zip&per_page=10 (gh api) | 200 | 3 406 | `e412657d5eca6a8f235bd0d6fc750f32322e92460719594d1c8bb92280fb7392` |

The wmgeolab `releaseData/…/ADM3` entries are Git LFS pointers (128–132 B); the release files themselves were not
fetched. The source ZIP `sourceData/gbOpen/KEN_ADM3.zip` was not fetched (bulk data).

### Exact licence fields quoted

geoBoundaries API (`gbOpen/KEN/ADM3/`, identical to the ZIP's `metaData.json`):

```
"boundaryLicense": "Creative Commons Attribution 4.0 International (CC BY 4.0)",
"licenseDetail": "",
"licenseSource": "https://github.com/benaboki/Kenya-County-Assembly-Boundaries",
"boundarySource": "Benedict Aboki Omare and George Omare",
"boundarySourceURL": "https://github.com/benaboki/Kenya-County-Assembly-Boundaries",
"boundaryYearRepresented": "2020",
"sourceDataUpdateDate": "Thu Jan 19 07:31:04 2023",
"buildDate": "Nov 02, 2026",
```

ZIP `CITATION-AND-USE-geoBoundaries.txt`: "Computer code and derivative works generated by the geoBoundaries project
are released under the Attribution 4.0 International (CC BY 4.0) license. Attribution is required for use of this
product." … "Please include the term 'geoBoundaries' with a link to https://www.geoboundaries.org" … "Users using
individual boundary files from geoBoundaries should additionally ensure that they are citing the sources provided in
the metadata for each file." Disclaimer: "we make no representations or warranties … nor represent that use of such
works would not infringe privately owned rights".

geoBoundaries site (`#usage`): "gbOpen is available under CC BY 4.0 / ODbL. Attribution to geoBoundaries is required.
We aim for full CC BY compatibility in 2027. Each boundary includes its source and license evidence. Check those
records when using or redistributing the data." Products: "Include geoBoundaries in the credits or help menu. If a
link cannot be clicked, include the full website address."

Upstream GitHub: repository `license`: `{"key": "cc-by-4.0", "name": "Creative Commons Attribution 4.0 International",
"spdx_id": "CC-BY-4.0"}`; `LICENSE.md` = CC BY 4.0 legal code, no added terms, no copyright line. README: "Kenya
County Assembly Boundaries. Omare B.D.A. and Omare G.J.M 2017 / Digitized by Benedict Aboki Omare and George Omare.
Edited by Benedict Aboki Omare"; references IEBC 2012, KNBS/SID 2013, OpenStreetMap; disclaimer "the authors can not
guarantee that they are correct, accurate or comprehensive".

HDX `geoboundaries-admin-boundaries-for-kenya` (one package for ADM0–ADM3, organisation geoBoundaries):
`"license_id": "hdx-odc-odbl"`, `"license_title": "Open Database License (ODC-ODbL)"`; `dataset_source` concatenates
the sources of all four levels ("Benedict Aboki Omare and George OmareIEBC, OCHA ROSEARCMRD GeoPortal, …");
resources last modified 2025-08-26 (its ADM3 ZIP is 6 108 687 B — an older build than ours).

## 3. Analysis — resolving the CC BY 4.0 / ODbL conflict

1. **Per-boundary vs collection label.** The publisher's per-boundary record (API, ZIP JSON, ZIP TXT) says CC BY 4.0
   with empty `licenseDetail`. The ODbL appears only at collection level: the HDX package covers ADM0–ADM3 under a
   single licence field, and the site states the whole of gbOpen is "CC BY 4.0 / ODbL" while directing users to
   "check those records" per boundary. A single HDX licence field cannot express four per-level licences, and ODbL is
   the more restrictive of the gbOpen licences, so the HDX label reads as a collection-wide umbrella. The per-boundary
   record is the specific statement and matches the upstream author's own licence. **Conclusion: the declared
   licence of KEN-ADM3-90231094 is CC BY 4.0; ODbL is not this boundary's declared licence.**
2. **Upstream.** The upstream author's repository is CC BY 4.0 (unmodified legal code, added before the data). The
   publisher and upstream are consistent.
3. **What prevents VERIFIED: the upstream's inputs.** The README names IEBC 2012 delimitation maps (georeferenced
   and digitised), a KNBS/SID 2013 publication and OpenStreetMap. CC BY 4.0 grants only rights "that the Licensor
   has authority to license" (§1 "Licensed Rights") and disclaims non-infringement (§5). Not established from the
   evidence:
   - whether any OSM geometry was extracted. If it was, ODbL 1.0 §4.4(a)/(b) require a Derivative Database that is
     Publicly Used to be under ODbL, and the CC BY grant would not cover that content;
   - whether the Kenyan public bodies' maps (IEBC; KNBS/SID) carry rights that limit reuse of a digitisation. Their
     terms were not obtained.
   The Zenodo DOI badge link returns 404, so no archived, versioned deposit was found.
4. **Version gaps.** geoBoundaries does not record which upstream commit it ingested. Its `sourceDataUpdateDate` is
   a repository-history date (2023 "Cleared history"), and `boundaryYearRepresented 2020` is not the upstream's
   date (2017 digitisation of the 2012 delimitation).

### What the intended use requires

Intended use: internal processing to assign Sentinel-1 frame coverage to wards; reporting per-ward InSAR quality in
a commercial risk product (derived statistics, ward names/IDs shown to paying users); geometry not redistributed;
derived `wards.csv` committed to the repository.

**Under CC BY 4.0 (the declared licence).** Commercial use is permitted (§2(a)(1); no NC term). Internal processing
alone is not "Share" and has no conditions. Showing ward names/IDs/areas to paying users, and the public repository's
`wards.csv`/`frame-plan.*`, are Sharing of Licensed Material or Adapted Material. That triggers §3(a): identify the
creators, give a licence notice with URI, a disclaimer notice, a link to the material, and indicate modifications.
There is **no share-alike**. §3(a)(4) only bars an Adapter's License that prevents recipients from complying with CC
BY. Product statistics and own data can stay proprietary. §4: if a substantial portion of the database contents is
put in a project database, that database (not its contents) is Adapted Material, and the same attribution applies
when it is shared. Non-compliance terminates the licence (§6(a)) but it is reinstated automatically if cured within
30 days of discovery (§6(b)(1)).

**If ODbL were held to apply** (the HDX label, or OSM-derived content). Internal processing and private Produced
Works need no notice (§4.3). Publicly Used Produced Works (customer reports) need the §4.3 notice ("Contains
information from DATABASE NAME, which is made available here under the Open Database License (ODbL)."). A ward
table extracted from the database and Publicly Used (the public `wards.csv`, or a product database joining ward
contents to InSAR statistics whose output is shown to customers) would be a Derivative Database (§4.4(b), (c)). It
would have to be under ODbL, with the database or an alteration file offered to recipients (§4.6). Whether the
statistics table counts as a Derivative Database or a Collective Database (§4.5(a)) is the ADR-0008 counsel question.

## 4. Obligations (on the declared licence, CC BY 4.0)

Wherever ward names/IDs/areas/statistics derived from this file are shown outside the team (product UI, customer
reports, public repository files), carry this attribution:

> Ward boundaries: "Kenya County Assembly Boundaries", Benedict Aboki Omare and George Omare (Omare B.D.A. and Omare
> G.J.M., 2017), https://github.com/benaboki/Kenya-County-Assembly-Boundaries, licensed under CC BY 4.0
> (https://creativecommons.org/licenses/by/4.0/); obtained via geoBoundaries (https://www.geoboundaries.org; Runfola
> et al. 2020, PLoS ONE 15(4): e0231866), boundaryID KEN-ADM3-90231094. Modified: wards assigned to counties by area
> share and intersected with Sentinel-1 footprints; areas recomputed. Provided as is, without warranties.

- No share-alike, no NC restriction, no copyright line supplied by the licensor (none to retain).
- In apps, put the credit in the credits/help menu with the full URL if a link cannot be clicked (geoBoundaries'
  request).
- Current gap: the public `wards.csv`, `frame-plan.json` and `frame-plan.md` of `frame-plan-20261204-a0c3353b056b`
  carry no attribution. The fix (owner of `frame_plan.py` / the plan files) is to add the string above to
  `frame-plan.md`, and either a header/README beside `wards.csv` or an `attribution` field in `frame-plan.json`/MANIFEST.
  This is a CC BY §3(a) requirement whatever the status line says.
- ADR-0008 / ADR-0012 still apply: the ADR-0012 owner decision covered the ADM1 operational baseline only and
  explicitly "does not cover either source's licence". The ADR-0012 interim text adopts geoBoundaries ADM3 "after
  licence verification". No owner authorisation for ADM3 internal or external use was found in the repository.

## 5. Alternatives already supported by the architecture

| Option | Wards? | Licence status | Fit |
|---|---|---|---|
| OCHA COD-AB KEN (DS-ADM-002, acquired in M3: `~/.local/share/pe-m3-inputs/boundaries/ocha_codab/ken_admin_boundaries.geojson.zip` holds `ken_admin0/1/2.geojson`) | **No.** HDX notes: "Admin 1: 47, Admin 2: 290"; no ADM3 | CC BY-IGO 3.0 (HDX `license_id: cc-by-igo`); register: internal use authorised, external distribution PENDING_LEGAL_REVIEW | Only a fallback at constituency/sub-county granularity (290 units); `twin/` ingests COD-AB ADM1 only (`m3.ocha_codab_ken`) |
| HDX "Administrative Wards in Kenya 1450" (DS-ADM-005) | Yes (2016) | HDX `license_id: "cc-by"` (version unstated), source "American Red Cross" (org inactive); caveat "abstracted from … National Land Commission/IEBC & SOK"; not acquired | Same kind of third-party compilation, chain of title equally unclear. Not an improvement without more evidence |
| IEBC official ward GIS (DS-ADM-004) / Survey of Kenya (DS-ADM-006) | Yes | Partner agreement | ADR-0012 target; not available now |
| Overture divisions (DS-ADM-007) | Kenya levels NOT VERIFIED | ODbL | Would bring share-alike in for certain |
| OSM admin boundaries | — | ODbL; not admitted (ADR-0008) | Excluded |
| GADM (DS-ADM-003) | — | Non-commercial | Excluded (ADR-0012) |

No compliant ward-level alternative is held or ingested. `twin/` has no ward layer. The geoBoundaries ADM3 file is the
only ward source in use, and only by the InSAR frame planner.

## 6. Owner question

> **Q (licence policy, ADM3 wards):** The publisher and the upstream author both declare KEN-ADM3-90231094 CC BY
> 4.0. The upstream README says the wards were digitised from IEBC 2012 maps, a KNBS/SID 2013 publication and
> OpenStreetMap, and the rights in those inputs are not established. Do you authorise using this ward file on its
> declared CC BY 4.0 terms:
> (a) for internal engineering (frame planning, per-ward QA), and
> (b) for showing ward names/IDs and derived per-ward statistics to paying customers, with the §4 attribution;
> or should ward-level reporting wait for the ADR-0008 legal review / an IEBC or Survey of Kenya agreement (with
> COD-AB ADM2 constituencies as the interim reporting unit)?

**Recommendation (for the owner to decide):**
- Authorise (a) now under the ADR-0008 internal-engineering pattern used for the M3 sources.
- Add the §4 attribution to the already public plan files right away (cure window: CC BY §6(b)).
- Hold (b) as `PENDING_LEGAL_REVIEW`, like every other source in the register.
- Put two questions to counsel:
  - Is the IEBC/KNBS/OSM provenance a material risk for CC BY reuse?
  - Under the ODbL fallback, is the per-ward statistics table a Derivative Database or a Collective Database?
- In parallel, ask the upstream authors in writing (GitHub issue/contact):
  - whether any OSM geometry was used;
  - which commit geoBoundaries ingested.
- Pursue IEBC ward GIS under ADR-0012.

---

## Proposed catalogue update (outside InSAR scope)

For the owner of `docs/insar-city-digital-twin/03-data-source-catalogue.md`. Not applied here.

**DS-ADM-001, `Lic` column — replacement text:**

```
ADM3 (KEN-ADM3-90231094): CC BY 4.0 per geoBoundaries per-boundary metadata (API, ZIP metaData.json/.txt) and the upstream author's LICENSE.md (github.com/benaboki/Kenya-County-Assembly-Boundaries, SPDX CC-BY-4.0) — consistent; HDX "ODbL" is the package-wide label for ADM0–ADM3 (site: "gbOpen is available under CC BY 4.0 / ODbL … check those records") — not this boundary's licence; chain of title NOT VERIFIED (upstream digitised from IEBC 2012 maps, KNBS/SID 2013, OpenStreetMap). ADM1 (KEN-ADM1-32016919): 'Public Domain' per aggregator (see M3 register). ADM2: NOT VERIFIED. Evidence: InSAR-Final-main/docs/WARD_BOUNDARY_LICENCE.md (2026-12-05)
```

**New record (M3-register format, insert after "### geoBoundaries KEN ADM1"):**

```markdown
### geoBoundaries KEN ADM3

| Field | Record |
|---|---|
| Dataset / version | geoBoundaries KEN ADM3 gbOpen KEN-ADM3-90231094 (Ward, 1,452 units; buildDate Nov 02, 2026; snapshot 1c423398…; geoBoundaries-KEN-ADM3-all.zip SHA-256 2cfeddd5dca7800b214a8c67b401b10030ed015954eb6345738c707a6755d4c4) |
| Provider (original) | Benedict Aboki Omare and George Omare, "Kenya County Assembly Boundaries" (2017; per geoBoundaries metadata and the upstream repository) |
| Licensor | Benedict Aboki Omare and George Omare (upstream LICENSE.md); geoBoundaries for its processed derivative ("derivative works generated by the geoBoundaries project are released under … CC BY 4.0") |
| Retrieval source | geoBoundaries API staticDownloadLink (www.geoboundaries.org/data/snapshots/…), acquired 2026-12-04 for the M7 frame planner; not ingested into the twin |
| Licence (as stated) | Creative Commons Attribution 4.0 International (CC BY 4.0) — geoBoundaries boundaryLicense (licenseDetail empty) and upstream LICENSE.md (SPDX CC-BY-4.0); HDX package-wide label ODbL is not this boundary's licence |
| Licence documents | `~/.local/share/pe-m7-insar/boundaries/geoboundaries-ken-adm3-2026-12-04/api-ADM3.json` (SHA-256 30c2c236…cd658d); ZIP members geoBoundaries-KEN-ADM3-metaData.json / -metaData.txt / CITATION-AND-USE-geoBoundaries.txt; upstream LICENSE.md (SHA-256 7e7170e3…c8a2661); InSAR-Final-main/docs/WARD_BOUNDARY_LICENCE.md |
| Attribution | Ward boundaries: "Kenya County Assembly Boundaries", Benedict Aboki Omare and George Omare (2017), https://github.com/benaboki/Kenya-County-Assembly-Boundaries, CC BY 4.0; via geoBoundaries (https://www.geoboundaries.org; Runfola et al. 2020), KEN-ADM3-90231094; modified |
| Rights / modification & derivatives | CC BY 4.0: share and adapt, commercial use permitted, no share-alike |
| Conditions / notices | attribution, licence notice + URI, disclaimer notice, indication of modifications (CC BY 4.0 §3(a)) |
| Redistribution / downstream restrictions | attribution on any shared ward names/IDs/derived tables (incl. the public frame-plan wards.csv — currently unattributed) |
| Internal use (owner-authorised) | NOT AUTHORISED — no owner decision covers ADM3 (ADR-0012 decision covers ADM1 only) |
| Open questions for legal review | upstream digitised from IEBC 2012 maps, KNBS/SID 2013 and OpenStreetMap — rights in those inputs not established (possible ODbL content); upstream commit ingested by geoBoundaries not recorded; per-ward statistics table: Derivative vs Collective Database if ODbL applied |
| Legal review | **PENDING** (licence:geoboundaries_ken_adm3) |
| External distribution | **PENDING_LEGAL_REVIEW** |
```
