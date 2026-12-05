# Frame-plan test fixture

`catalogue/` is an EXCERPT of real ASF Sentinel-1 catalogue metadata (retrieved 2026-12-04 through
`python -m scripts.frame_plan fetch`; properties trimmed to the ones the planner reads). Epochs were
deliberately left out so that the excerpt holds a 26-epoch ascending stack (path 57), an ascending stack
with one 60-day gap (path 130) and a 20-epoch descending stack (path 79). It does not describe real
availability.

`test-adm1.geojson` and `test-adm3.geojson` are TEST geometry (rectangles), not real county or ward
boundaries: the feature named "Nairobi" only gives the planner a county to resolve.

`real-plan-summary.json` is the candidate-stack table of the real three-county plan
(`InSAR-Final-main/docs/COUNTY_FRAME_PLAN.md`); `scripts/counties.py` is checked against it.

Used by `tests/test_frame_plan.py` and `tests/test_county_pipeline.py` — offline, deterministic.
