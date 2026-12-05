# Attribution of third-party data in the frame plans

The ward names, ward identifiers (geoBoundaries `shapeID`) and per-ward figures in
`frame-plan-20261204-a0c3353b056b/wards.csv`, `frame-plan.json` and `frame-plan.md` are derived from:

Ward boundaries: "Kenya County Assembly Boundaries", Benedict Aboki Omare and George Omare (Omare B.D.A. and
Omare G.J.M., 2017), https://github.com/benaboki/Kenya-County-Assembly-Boundaries, licensed under CC BY 4.0
(https://creativecommons.org/licenses/by/4.0/); obtained via geoBoundaries (https://www.geoboundaries.org;
Runfola et al. 2020, PLoS ONE 15(4): e0231866), boundaryID KEN-ADM3-90231094. Modified: wards assigned to counties
by area share and intersected with Sentinel-1 footprints; areas recomputed. Provided as is, without warranties.

County boundaries: geoBoundaries KEN ADM1 (`KEN-ADM1-32016919`; Runfola et al. 2020), declared 'Public Domain' by
the aggregator; upstream RCMRD terms not obtained.

Sentinel-1 acquisition metadata: Copernicus Sentinel data, via the Alaska Satellite Facility (ASF DAAC) search API.

This notice sits beside the plan directories, not inside them: the plan files are hashed artefacts
(`MANIFEST.json`) and are not edited. Licence status — the chain of title of the ward data is NOT VERIFIED, and
use beyond internal engineering awaits an Owner decision — is in `../WARD_BOUNDARY_LICENCE.md`.
