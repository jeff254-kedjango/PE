"""M8 flood-hazard SCREENING for the digital twin: terrain screening indices from the accepted M3 surface model and
catchments, one rainfall-forced index per rainfall provider (never blended), the scenario contract of every product,
and the CSI validation harness. A regional screening tool — not a hydraulic model. See
docs/insar-city-digital-twin/20-m8-flood-hazard-screening.md."""

MODEL_ID = "pe-flood-terrain-screening"
MODEL_VERSION = "1.0.0"
TOOL = f"dev/flood {MODEL_VERSION}"
