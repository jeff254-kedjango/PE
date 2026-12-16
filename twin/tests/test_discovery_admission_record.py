"""WP-C11 (M11) — the read-only ``admission_record`` of GET /v1/assets/{wsp_id}.

Before the Twin client draws a Commerce building marker it confirms, at the twin, that the identity is an active,
ADMITTED, non-simulated building (InSAR-Final-main/frontend/src/lib/workspace/commerceDiscovery.ts). The admission
evidence itself (candidates, policies) is for identity reviewers only, so a plain reader could not tell whether an
admission record exists. ``admission_record`` says exactly that — presence and time, nothing of the evidence — for
every reader. No migration: it is read from the existing view v_identity_admission. SYNTHETIC fixtures, disposable
database (tests/api_support.py).
"""
from __future__ import annotations

import json

from PE.twin.identity import hierarchy as H

from .api_support import api, keys  # noqa: F401
from .operations_support import ops, simulated_provenance, ws1_runs, ws1_template  # noqa: F401
from .test_identity_matching import setup_scenarios


def test_every_reader_learns_whether_an_admission_record_exists_and_nothing_of_its_evidence(api):
    s = setup_scenarios(api.ops)
    far = s["assets"]["FAR"].wsp_id
    reviewer = api.get(f"/v1/assets/{far}").json()
    user = api.get(f"/v1/assets/{far}", headers=api.user()).json()
    for body in (reviewer, user):
        rec = body["admission_record"]
        assert set(rec) == {"present", "admitted_at"}
        assert rec["present"] is True and rec["admitted_at"]
    assert user["admission_record"] == reviewer["admission_record"]
    assert reviewer["admission"]["admitted_at"] == reviewer["admission_record"]["admitted_at"]
    # the evidence stays reviewers-only
    assert "admission" not in user and "candidate" not in json.dumps(user)


def test_an_identity_without_an_admission_says_so(api):
    s = setup_scenarios(api.ops)
    parent = s["assets"]["FAR"].wsp_id
    prov = simulated_provenance(api.ops.db)
    w = api.ops.worker()
    try:
        part = H.register_unit(w, kind="building_part", provenance_uid=prov, basis="synthetic", actor_subject="c11-test",
                               idempotency_key="c11-part-000001", parent_wsp_id=parent, attributes={"levels": 1})
    finally:
        w.dispose()
    body = api.get(f"/v1/assets/{part['wsp_id']}").json()
    assert body["kind"] == "building_part"
    assert body["admission_record"] == {"present": False, "admitted_at": None}
