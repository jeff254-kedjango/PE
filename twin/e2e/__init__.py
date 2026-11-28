"""Browser end-to-end suite of the M5.2 identity workbench (Playwright), against a throwaway full stack:

    disposable PostgreSQL + PostGIS → twin schema → a SYNTHETIC M4 run imported, registered and matched
    → twin API (twin_api + twin_reviewer credentials) + adjudication worker (twin_worker)
    → the twin web client (InSAR-Final-main/frontend, Vite dev server)
    → a TEST authority that stands in for Weespas (authority_stub.py)

    ci/test-twin-e2e.sh            # as CI runs it
    python -m PE.twin.e2e.stack    # the same, from a prepared environment (see stack.py)

Nothing here touches a live database, a real Weespas account or a real building. Every identifier is synthetic.
"""
