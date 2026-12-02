# `legacy_release_compat` — what the HISTORICAL releases need, for the tests that run them

Several suites in `tests/postgres` run the code of an earlier release (extracted from the git history with
`git archive`) against a real database: the M2 → M3 rollout with the previous version still serving, installs made by
`4406314` / `af132e7`, the legacy single-role release. Those trees `import jose` (python-jose).

Since 2026-12-02 the Weespas environment no longer contains python-jose: it has no release that fixes
GHSA-3qf3-8w2g-rqmx, and Weespas now signs and verifies with PyJWT (`ci/SECURITY_BASELINE.md`). The historical trees
cannot be edited, and installing the vulnerable library again — even for tests — would put it back in a lock.

This directory is put on `PYTHONPATH` **only for a subprocess that runs a historical tree**
(`test_migration_upgrade._env`). It provides the small part of python-jose's interface those trees use (`jwt.encode`,
`jwt.decode`, `jwt.get_unverified_header`, `jwt.get_unverified_claims`, `jwk.construct`, `JWTError`), implemented on
PyJWT. The tokens are ordinary RFC 7519 JWTs either way. It is never importable by the current tree, by the
application, or in production (`tests/test_token_signing.py::test_python_jose_is_not_importable_in_this_environment`).

What this means for those tests: their subject — schema upgrade, guards, privileges and data with an old release
running — is unchanged, and no assertion was changed. What they no longer exercise is python-jose itself.
