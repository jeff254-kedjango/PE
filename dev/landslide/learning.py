"""Training, calibration and held-out validation as SEPARATE steps, with spatial (blocked) and temporal separation so
that nothing leaks between them once a landslide inventory exists (numpy only; no I/O).

NOT USED BY THE SCREENING RUN. No inventory exists (DS-LS-004), so nothing is trained on real data: this module is
implemented and exercised on SYNTHETIC fixtures only, and every record it produces from them says that a synthetic
result is a software test — never accuracy. The published screening index (spec.INDEX_FORMULA) is not fitted.

  blocked_split        every sample belongs to a square block of `block_m`; each BLOCK (never a sample) is assigned to
                       one fold — train, calibrate or validate — by a hash of the block and a seed (deterministic, no
                       random state). Samples closer than `buffer_m` to their block's edge are DROPPED, so two samples
                       of different folds are at least 2 · buffer_m apart: with buffer_m ≥ half the widest feature
                       window, no feature of a validation sample is computed from cells a training sample also used.
  assert_no_leakage    proves it on the data: no block in two folds, no pair of folds closer than 2 · buffer_m.
  temporal_split       landslides dated before `train_end` may be used for fitting; those dated on or after
                       `validate_start` (≥ train_end) for validation; the gap and undated landslides are dropped and
                       counted. Non-landslide samples have no date and follow the spatial split only.
  fit_logistic         the TRAINING step: logistic regression on standardised features (Newton iterations, fixed count).
  fit_platt            the CALIBRATION step: a one-variable logistic map of the training-step score, fitted on the
                       calibration fold only.
  fit_calibrate_validate  runs the three steps on their own folds and scores the validation fold ONLY (validation.roc_auc).
"""
from __future__ import annotations

import hashlib
from typing import Dict, Optional

import numpy as np

from . import validation

FOLDS = ("train", "calibrate", "validate")
DROPPED = "dropped"
SYNTHETIC_STATEMENT = ("SYNTHETIC fixture: a test of the software only — not an observation, not accuracy, not a trained "
                       "or validated landslide model")


class LeakageError(ValueError):
    """Training, calibration and validation data are not separated."""


def _unit(seed: str, bx: int, by: int) -> float:
    """A number in [0, 1) that depends only on the seed and the block — the same on every machine and run."""
    h = hashlib.sha256(f"{seed}:{bx}:{by}".encode()).digest()
    return int.from_bytes(h[:8], "big") / float(1 << 64)


def blocked_split(x, y, *, block_m: float, buffer_m: float, seed: str,
                  fractions: Optional[Dict[str, float]] = None) -> dict:
    """Fold of every sample (array of 'train' | 'calibrate' | 'validate' | 'dropped') and the record of the split."""
    x, y = np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)
    if x.shape != y.shape or x.ndim != 1:
        raise ValueError("x and y are 1-D arrays of the same length")
    if not (block_m > 0 and 0 <= buffer_m < block_m / 2.0):
        raise ValueError("block_m is positive and buffer_m is in [0, block_m / 2)")
    fr = dict(fractions or {"train": 0.6, "calibrate": 0.2, "validate": 0.2})
    if set(fr) != set(FOLDS) or min(fr.values()) < 0 or abs(sum(fr.values()) - 1.0) > 1e-9:
        raise ValueError(f"fractions are given for {FOLDS} and sum to 1")
    bx, by = np.floor(x / block_m).astype(np.int64), np.floor(y / block_m).astype(np.int64)
    edges = (fr["train"], fr["train"] + fr["calibrate"])
    block_fold = {}
    for b in sorted(set(zip(bx.tolist(), by.tolist()))):
        u = _unit(seed, *b)
        block_fold[b] = FOLDS[0] if u < edges[0] else FOLDS[1] if u < edges[1] else FOLDS[2]
    fold = np.array([block_fold[b] for b in zip(bx.tolist(), by.tolist())], dtype=object)
    fx, fy = x - bx * block_m, y - by * block_m
    near_edge = (fx < buffer_m) | (fx >= block_m - buffer_m) | (fy < buffer_m) | (fy >= block_m - buffer_m)
    fold[near_edge] = DROPPED
    record = {"method": "spatial blocks assigned to folds by SHA-256(seed, block); samples within buffer_m of a block edge dropped",
              "block_m": float(block_m), "buffer_m": float(buffer_m), "seed": seed, "fractions": fr,
              "blocks": {f: sum(1 for v in block_fold.values() if v == f) for f in FOLDS},
              "samples": {f: int((fold == f).sum()) for f in FOLDS + (DROPPED,)},
              "minimum_separation_between_folds_m": 2.0 * float(buffer_m)}
    return {"fold": fold, "block": np.stack([bx, by], axis=1), "record": record}


def assert_no_leakage(split: dict, x, y) -> dict:
    """LeakageError unless (a) no block holds samples of two folds and (b) every pair of samples of different folds is
    at least 2 · buffer_m apart. Returns what was checked."""
    x, y = np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)
    fold, block, rec = split["fold"], split["block"], split["record"]
    owner: dict = {}
    for f, b in zip(fold.tolist(), map(tuple, block.tolist())):
        if f == DROPPED:
            continue
        if owner.setdefault(b, f) != f:
            raise LeakageError(f"block {b} holds samples of {owner[b]!r} and {f!r}")
    need = rec["minimum_separation_between_folds_m"]
    closest = {}
    for i, a in enumerate(FOLDS):
        for b in FOLDS[i + 1:]:
            ia, ib = np.flatnonzero(fold == a), np.flatnonzero(fold == b)
            if not ia.size or not ib.size:
                closest[f"{a}-{b}"] = None
                continue
            best = np.inf
            for k in range(0, ia.size, 2048):                      # bounded memory: distances in chunks
                j = ia[k:k + 2048]
                d = np.hypot(x[j][:, None] - x[ib][None, :], y[j][:, None] - y[ib][None, :])
                best = min(best, float(d.min()))
            closest[f"{a}-{b}"] = best
            if best < need - 1e-9:
                raise LeakageError(f"{a} and {b} samples are {best:.3f} m apart; the split guarantees {need:g} m")
    return {"blocks_checked": len(owner), "closest_pair_m": closest, "required_m": need, "leakage": False}


def temporal_split(event_dates, labels, *, train_end: str, validate_start: str) -> dict:
    """Which samples may be used for fitting and which for validation, by landslide date (ISO strings; None = undated).
    Non-landslide samples (label 0) are eligible for both: they carry no event."""
    if validate_start < train_end:
        raise ValueError("validate_start is not before train_end: the periods would overlap")
    labels = np.asarray(labels)
    fit = np.zeros(labels.shape, dtype=bool)
    val = np.zeros(labels.shape, dtype=bool)
    undated = gap = 0
    for i, (d, lab) in enumerate(zip(event_dates, labels.tolist())):
        if lab == 0:
            fit[i] = val[i] = True
        elif lab == 1:
            if d is None or not str(d).strip():
                undated += 1
            elif str(d) < train_end:
                fit[i] = True
            elif str(d) >= validate_start:
                val[i] = True
            else:
                gap += 1
    return {"fit_eligible": fit, "validate_eligible": val,
            "record": {"train_end": train_end, "validate_start": validate_start, "rule": "landslides dated before train_end "
                       "fit; on or after validate_start validate; the gap and undated landslides are dropped",
                       "landslides_fit_eligible": int((fit & (labels == 1)).sum()),
                       "landslides_validate_eligible": int((val & (labels == 1)).sum()),
                       "landslides_undated_dropped": undated, "landslides_in_gap_dropped": gap}}


def _sigmoid(t: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(t, -60.0, 60.0)))


def fit_logistic(features: np.ndarray, labels: np.ndarray, *, l2: float = 1e-3, iterations: int = 25) -> dict:
    """Logistic regression by Newton's method on standardised features (deterministic: fixed iterations, no random
    state). Rows with a missing feature or label are not used and are counted."""
    X = np.asarray(features, dtype=np.float64)
    y = np.asarray(labels, dtype=np.float64)
    if X.ndim != 2 or X.shape[0] != y.shape[0]:
        raise ValueError("features are (samples, factors) and labels (samples,)")
    ok = np.isfinite(X).all(axis=1) & ((y == 0) | (y == 1))
    X, y = X[ok], y[ok]
    if not (y == 1).any() or not (y == 0).any():
        raise ValueError("fitting needs both landslide and non-landslide samples")
    mean, std = X.mean(axis=0), X.std(axis=0)
    std = np.where(std > 0, std, 1.0)
    Z = np.column_stack([np.ones(X.shape[0]), (X - mean) / std])
    w = np.zeros(Z.shape[1])
    pen = l2 * np.eye(Z.shape[1])
    pen[0, 0] = 0.0
    for _ in range(iterations):
        p = _sigmoid(Z @ w)
        grad = Z.T @ (p - y) + pen @ w
        hess = (Z * (p * (1 - p))[:, None]).T @ Z + pen + 1e-12 * np.eye(Z.shape[1])
        w = w - np.linalg.solve(hess, grad)
    return {"weights": w.tolist(), "mean": mean.tolist(), "std": std.tolist(), "samples_used": int(ok.sum()),
            "samples_not_used": int((~ok).sum()), "l2": l2, "iterations": iterations}


def predict(model: dict, features: np.ndarray) -> np.ndarray:
    """The fitted score in (0, 1); NaN where a feature is missing — never a low score."""
    X = np.asarray(features, dtype=np.float64)
    ok = np.isfinite(X).all(axis=1)
    Z = np.column_stack([np.ones(X.shape[0]), (np.where(np.isfinite(X), X, 0.0) - np.asarray(model["mean"])) / np.asarray(model["std"])])
    return np.where(ok, _sigmoid(Z @ np.asarray(model["weights"])), np.nan)


def fit_platt(scores: np.ndarray, labels: np.ndarray) -> dict:
    """Calibration: p = sigmoid(a · logit(score) + b), fitted on the calibration fold only."""
    s = np.asarray(scores, dtype=np.float64)
    logit = np.log(np.clip(s, 1e-12, 1 - 1e-12) / (1 - np.clip(s, 1e-12, 1 - 1e-12)))
    m = fit_logistic(np.where(np.isfinite(s), logit, np.nan)[:, None], labels, l2=1e-6)
    return {"model": m, "kind": "platt"}


def calibrate(cal: dict, scores: np.ndarray) -> np.ndarray:
    s = np.asarray(scores, dtype=np.float64)
    logit = np.log(np.clip(s, 1e-12, 1 - 1e-12) / (1 - np.clip(s, 1e-12, 1 - 1e-12)))
    return predict(cal["model"], np.where(np.isfinite(s), logit, np.nan)[:, None])


def fit_calibrate_validate(features, labels, x, y, *, evidence_class: str, block_m: float, buffer_m: float, seed: str,
                           event_dates=None, train_end: Optional[str] = None, validate_start: Optional[str] = None,
                           inventory_source: Optional[dict] = None) -> dict:
    """The three steps on their own folds. `synthetic_fixture`: the record says it is a software test. Anything real
    needs the inventory record validation.check_inventory_source demands — and stays exploratory (no protocol is
    approved; validation.APPROVED_PROTOCOLS is empty)."""
    if evidence_class not in validation.EVIDENCE_CLASSES:
        raise validation.EvidenceRefused(f"evidence class {evidence_class!r} is not one of {validation.EVIDENCE_CLASSES}")
    if evidence_class == "independent_real":
        validation.check_inventory_source(inventory_source)
    labels = np.asarray(labels, dtype=np.float64)
    features = np.asarray(features, dtype=np.float64)
    split = blocked_split(x, y, block_m=block_m, buffer_m=buffer_m, seed=seed)
    leak = assert_no_leakage(split, x, y)
    fold = split["fold"]
    fit_ok = val_ok = np.ones(labels.shape, dtype=bool)
    temporal = None
    if event_dates is not None:
        if not train_end or not validate_start:
            raise ValueError("event dates need train_end and validate_start")
        t = temporal_split(event_dates, labels, train_end=train_end, validate_start=validate_start)
        fit_ok, val_ok, temporal = t["fit_eligible"], t["validate_eligible"], t["record"]
    tr, ca, va = (fold == "train") & fit_ok, (fold == "calibrate") & fit_ok, (fold == "validate") & val_ok
    if (tr & ca).any() or (tr & va).any() or (ca & va).any():
        raise LeakageError("a sample is in two steps")
    model = fit_logistic(features[tr], labels[tr])
    cal = fit_platt(predict(model, features[ca]), labels[ca])
    held_out = calibrate(cal, predict(model, features[va]))
    score = validation.roc_auc(held_out, labels[va])
    out = {"evidence_class": evidence_class, "split": split["record"], "leakage_check": leak, "temporal": temporal,
           "steps": {"training": {"fold": "train", "samples": int(tr.sum()), "model": model},
                     "calibration": {"fold": "calibrate", "samples": int(ca.sum()), "kind": cal["kind"],
                                     "weights": cal["model"]["weights"]},
                     "validation": {"fold": "validate", "samples": int(va.sum()), "score": score}},
           "acceptance": validation.NOT_VERIFIED, "real_world_validation": False,
           "approved_protocols_registered": len(validation.APPROVED_PROTOCOLS)}
    if evidence_class == "synthetic_fixture":
        out["statement"] = SYNTHETIC_STATEMENT
    else:
        out["statement"] = ("EXPLORATORY: fitted on a real inventory without an Owner-approved protocol — not a validated "
                            "model, not for publication")
    return out
