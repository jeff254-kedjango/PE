"""Test support of the M7 CSV contribution path.

EVERYTHING HERE IS SYNTHETIC. The label files are generated from the synthetic M4 run of operations_support.py (its
footprint identifiers exist only once the run was built), the observation files are the invented positions and values
of twin/tests/fixtures/contributions/. They prove that the path behaves — acceptance, quarantine, versioning,
availability — and are NOT D-3 ground truth, NOT InSAR measurements and NOT evidence of matching accuracy.

The authorization context is the TEST context of api_support.py: RS256 tokens of a key pair made for the session and a
FakeAuthority that answers like the Weespas session authority. Contributors are the subjects the test names in
TWIN_CONTRIBUTOR_SUBJECTS — the only grant that exists today (Weespas sends no `twin:data_contribution` capability).
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from PE.twin.api.app import create_app
from PE.twin.contributions import contract as C
from PE.twin.contributions import service as S

from .api_support import SCOPE, FakeAuthority, mint
from .operations_support import reviewer_engine

FIXTURES = Path(__file__).parent / "fixtures" / "contributions"
ENGINEER, SURVEYOR = "weespas-eng-0100", "weespas-surveyor-0200"      # granted contribution in these tests
STAFF, ADMIN, USER = "weespas-user-0042", "weespas-admin-0001", "weespas-user-0007"   # not granted
PERIOD = {"collected_from": "2026-10-01", "collected_to": "2026-10-31"}
SOURCE = {"name": "SYNTHETIC engineering fixture (twin/tests)", "organisation": "Weespas PE test suite",
          "method": "generated for the test suite; nobody looked at a building", "licence": "generated in-house"}
LABEL_HEADER = ["a_footprint_id", "b_footprint_id", "label", "labelled_by", "labelled_at", "evidence_ref"]


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def contributor_engine(db):
    """The API's contribution credential: twin_contributor (INSERT on the two submission tables only)."""
    return db.engine(db.model.submitter_roles[1])


def label_declaration(rid: str, *, role: str = "evaluation", dataset_key: str = "synthetic-holdout", **change) -> dict:
    return {"purpose": C.MATCH_LABELS, "schema_id": C.SCHEMA_IDS[C.MATCH_LABELS], "dataset_key": dataset_key,
            "title": "SYNTHETIC label fixture", "evidence_class": "synthetic_fixture", "source": dict(SOURCE), **PERIOD,
            "processing_run_id": rid, "label_role": role, "reference_class": "artificial_test_fixture", **change}


def observation_declaration(*, dataset_key: str = "synthetic-levelling", crs: str = "EPSG:4326", **change) -> dict:
    return {"purpose": C.FIELD_OBSERVATIONS, "schema_id": C.SCHEMA_IDS[C.FIELD_OBSERVATIONS], "dataset_key": dataset_key,
            "title": "SYNTHETIC observation fixture", "evidence_class": "synthetic_fixture", "source": dict(SOURCE), **PERIOD,
            "crs": crs, **change}


def pairs(ops, county: str = "nairobi") -> list[dict]:
    """The pairs M4 evaluated in the synthetic run, in a stable order."""
    return [dict(zip(("pair_id", "county_key", "a", "b", "band"), r)) for r in ops.rows(
        """SELECT p.pair_id, p.county_key, least(p.a_footprint_id, p.b_footprint_id), greatest(p.a_footprint_id, p.b_footprint_id),
                  p.match_band FROM m4_match_pair p JOIN m4_run r USING (run_no)
            WHERE r.processing_run_id = :rid AND p.county_key = :c ORDER BY p.pair_id""", rid=ops.rid, c=county)]


def label_csv(rows: list, header: list | None = None) -> bytes:
    """rows: (a, b, label) or full rows. The labeller, the time and the evidence are fixture values."""
    out = io.StringIO(newline="")
    w = csv.writer(out, lineterminator="\n")
    w.writerow(header or LABEL_HEADER)
    for r in rows:
        w.writerow(list(r) if len(r) != 3 else [r[0], r[1], r[2], "labeller-01", "2026-10-10T09:15:00+03:00",
                                                 "SYNTHETIC: no imagery was looked at"])
    return out.getvalue().encode("utf-8")


def labels_from(ps: list, same_bands=("likely_same",)) -> bytes:
    return label_csv([(p["a"], p["b"], "same" if p["band"] in same_bands else "different") for p in ps])


def encode_declaration(declaration) -> str:
    return base64.urlsafe_b64encode(json.dumps(declaration).encode("utf-8")).decode("ascii").rstrip("=")


class ContributionApi:
    """The twin API with the contribution path configured, and (by default) the worker that judges what it files."""

    def __init__(self, ops, keys, *, contributors=(ENGINEER, SURVEYOR), worker: bool = True, env: dict | None = None,
                 authority=None):
        self.ops, self.keys = ops, keys
        self.authority = authority or FakeAuthority()
        for sub, role in ((ENGINEER, "user"), (SURVEYOR, "user"), (STAFF, "staff"), (ADMIN, "admin"), (USER, "user")):
            self.authority.account(sub, role)
        self.engines = [ops.db.api(), reviewer_engine(ops.db), contributor_engine(ops.db)]
        self.env = {"TWIN_ENV": "development", "TWIN_JWT_PUBLIC_KEY_PATH": str(keys["public_path"]), "TWIN_JWT_SCOPE": SCOPE,
                    "TWIN_API_DECISION_WAIT_S": "15" if worker else "0", "TWIN_CONTRIBUTOR_SUBJECTS": ",".join(contributors),
                    **(env or {})}
        self.app = create_app(self.env, read_engine=self.engines[0], review_engine=self.engines[1], authority=self.authority,
                              contribution_engine=self.engines[2])
        self.client = TestClient(self.app)
        self._stop, self._worker = threading.Event(), None
        self.worker_engine = ops.worker()
        if worker:
            self._worker = threading.Thread(target=S.serve, kwargs={"engine": self.worker_engine, "poll_s": 0.05,
                                                                    "stop": self._stop.is_set}, daemon=True)
            self._worker.start()

    def auth(self, sub: str) -> dict:
        return {"Authorization": "Bearer " + mint(self.keys, sub, role=self.authority.accounts[sub]["role"])}

    def submit(self, content: bytes, declaration, *, who: str | None = ENGINEER, sha256: str | None = None,
               filename: str | None = None, content_type: str | None = "text/csv", headers: dict | None = None):
        h = dict(self.auth(who)) if who else {}
        if declaration is not None:
            h["Contribution-Declaration"] = declaration if isinstance(declaration, str) else encode_declaration(declaration)
        if content_type:
            h["Content-Type"] = content_type
        if sha256:
            h["Content-SHA256"] = sha256
        if filename:
            h["Contribution-Filename"] = filename
        return self.client.post("/v1/contributions", content=content, headers={**h, **(headers or {})})

    def get(self, path: str, who: str | None = ENGINEER, **params):
        return self.client.get(path, headers=self.auth(who) if who else {}, params=params or None)

    def process(self, submission_uid: str, **kw) -> dict:
        """Judge one submission in the test's own thread (for the tests that run without the worker loop)."""
        return S.process(self.worker_engine, submission_uid, **kw)

    def counts(self) -> dict:
        tables = ("contribution_submission", "contribution_original", "contribution_result", "contribution_dataset_version",
                  "contribution_event", "match_label_set", "match_label", "observation", "field_observation_detail",
                  "observation_review", "dataset_generation", "provenance", "publication_event", "active_publication")
        return {t: self.ops.scalar(f"SELECT count(*) FROM {t}") for t in tables}       # constant table names

    def close(self) -> None:
        self._stop.set()
        if self._worker is not None:
            self._worker.join(timeout=10)
        self.worker_engine.dispose()
        self.client.close()
        for e in self.engines:
            e.dispose()


@pytest.fixture
def capi(ops, keys):
    a = ContributionApi(ops, keys)
    yield a
    a.close()


@pytest.fixture
def capi_no_worker(ops, keys):
    a = ContributionApi(ops, keys, worker=False)
    yield a
    a.close()


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


__all__ = ["ADMIN", "ContributionApi", "ENGINEER", "FIXTURES", "STAFF", "SURVEYOR", "USER", "capi", "capi_no_worker",
           "contributor_engine", "encode_declaration", "fixture", "label_csv", "label_declaration", "labels_from",
           "observation_declaration", "pairs", "sha"]
