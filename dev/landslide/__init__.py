"""M9 landslide and slope-instability SCREENING for the digital twin: terrain factor layers derived from the accepted M3
surface model and its slope product, one documented, unitless, UNCALIBRATED screening index, and the harness that
keeps training, calibration and held-out validation apart (ROC AUC, evidence classes, fail closed).

REGIONAL · PROVISIONAL · UNVALIDATED. No landslide inventory exists (DS-LS-004): nothing here is trained, nothing is a
probability of occurrence and nothing is a hazard or risk class. See
docs/insar-city-digital-twin/22-m9-landslide-susceptibility-screening.md."""

MODEL_ID = "pe-landslide-terrain-screening"
MODEL_VERSION = "1.0.0"
TOOL = f"dev/landslide {MODEL_VERSION}"
