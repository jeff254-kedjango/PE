"""Database identity assertions — how PostgreSQL tells a SERVER-ISSUED identity or purpose from a value typed by
whoever holds a runtime database credential (M7 security hardening, 2026-12-06).

The defect this closes
----------------------
Until this module, the row-level security of Commerce (``pe.principal``) and of the Weespas property documents
(``weespas.doc_principal`` / ``doc_user`` / ``doc_unlocked`` / ``doc_listing``) read WHO a transaction acts for from
transaction-local custom settings. Any holder of the runtime credential (``commerce_app``, ``weespas_app``,
``weespas_worker``) can run ``SELECT set_config('pe.principal', '<another account>', true)``: a syntactically valid
setting is not an authenticated identity, and ``current_user`` proves only the database credential.

The mechanism
-------------
An *assertion* is a compact JWS (RS256, header ``typ = pe-dba+jwt``) signed by an ISSUER whose private key never
enters the database and is never held by the process that presents the assertion when the two can be separated:

  issuer               holds the private key             presents it        audience       purposes
  weespas-authority    the Weespas session authority     commerce_app       pe-db:commerce tenant
                       (authority process, introspection) twin_reviewer     pe-db:twin     reviewer
                                                          twin_contributor  pe-db:twin     contributor
  weespas-api          the Weespas API process           weespas_app        pe-db:weespas  user, listing_state
  weespas-worker       the Weespas Celery workers        weespas_worker     pe-db:weespas  retention, listing_state

PostgreSQL holds only PUBLIC keys (``pe_auth.issuer_key``), registered with the provisioning (superuser) credential.
``pe_auth.establish(assertion, audience)`` verifies the RS256 signature IN THE DATABASE (PKCS #1 v1.5: the whole
encoded message is rebuilt and compared — nothing is parsed out of the decrypted block, so the e = 3 / lax-parser
forgeries do not apply; e is fixed at 65537), then checks — against the database clock and the key's registration:

  * the key is registered, inside its validity window and not revoked;
  * ``iss`` is the key's issuer; ``aud`` is the audience the caller asked for AND the key's audience;
  * ``pur`` (the purpose) is one the key may assert; the presenting login role (``session_user``) is one the key's
    assertions may be presented by — a worker assertion is useless on the API credential and the reverse;
  * ``exp`` is in the future, ``iat`` is not in the future (60 s skew), ``exp - iat`` is at most the key's
    ``max_lifetime_s`` (assertions live for seconds to minutes); ``jti`` is present; ``dbn``, when present, is
    ``current_database()``.

Only then does it record the verified claims in ``pe_auth.binding`` for THIS backend and THIS transaction (the
transaction id, ``xid8``, assigned by that very write). ``pe_auth.claims(audience)`` returns them only while the
backend, the transaction, the presenting role and the audience match, the assertion has not expired and its key is
still in force. The service schemas read identity from ``pe_auth.claims`` — never from a custom setting.

Why this is not forgeable by the runtime credential
  * the runtime roles hold NO privilege on any ``pe_auth`` table (they cannot read the cache, write a binding or
    register a key) and do not own, and cannot SET ROLE to, the verifier role that owns them;
  * a binding is keyed by (backend pid, transaction id): a COMMIT, a ROLLBACK, an exception, a ROLLBACK TO SAVEPOINT
    that undid the ``establish``, or the next user of a pooled connection all leave a binding whose transaction id is
    not the current one — it is never read again (fail closed);
  * the verifier functions are SECURITY DEFINER of a NOLOGIN role that owns only ``pe_auth`` (no table of the
    application, no BYPASSRLS, no membership), with a pinned ``search_path``; they read and write ``pe_auth`` only and
    return nothing but the caller's own verified claims — they are not a general-purpose path around a policy.

What it does NOT protect against (the threat model, stated honestly)
  * a compromised ISSUER process: the session authority can assert any Commerce / twin account; the Weespas API can
    assert any Weespas account (it also holds the HS256 secret that is the root of Weespas sessions, so this adds no
    new power); the worker can assert retention / listing state. Separating the keys bounds each issuer to its
    purposes and its presenting credential;
  * replay WITHIN an assertion's lifetime by whoever obtained it (it is a bearer assertion for its seconds-to-minutes
    lifetime, bound to one audience, purpose, subject and presenting role — the same exposure as the request that
    carried it); revocation of a user session takes effect for the database when the assertion expires (≤ the key's
    ``max_lifetime_s``), for the API at once (the session authority);
  * a database superuser, the table owner role (which can disable row security on its own tables) and the backup
    role (BYPASSRLS, read-only) — as before;
  * the truth of facts the issuer asserts that the database cannot see (Weespas: a location unlock held in Redis).

Performance: verifying RS256 in PL/pgSQL costs about a millisecond (Barrett reduction; the modulus constant is
precomputed when a key is registered). A verified assertion is cached by its SHA-256 (``pe_auth.verified``), so the
next transactions of the same request bind it with a primary-key lookup. Every binding is one write to an UNLOGGED
table; it assigns a transaction id even to a read-only transaction.

The SQL below is the ONE definition. ``provision`` (ops/db/privileges.py) installs it with the superuser credential;
``install_for_development`` installs it on a single-role development database.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

from sqlalchemy import text

# The four verifier functions spell the schema name and the assertion type LITERALLY (no SQL is built by formatting);
# tests/… test_the_verifier_sql_spells_the_constants keeps them equal to these constants.
SCHEMA = "pe_auth"
VERSION = 1
ASSERTION_TYPE = "pe-dba+jwt"

AUD_COMMERCE = "pe-db:commerce"
AUD_WEESPAS = "pe-db:weespas"
AUD_TWIN = "pe-db:twin"

ISSUER_AUTHORITY = "weespas-authority"
ISSUER_WEESPAS_API = "weespas-api"
ISSUER_WEESPAS_WORKER = "weespas-worker"

# The key profiles an operator registers (python -m PE.ops.db assertion-key-register --profile …): issuer, audience,
# the purposes its assertions may carry, the (unprefixed) login roles that may present them, and the service.
PROFILES: dict[str, dict] = {
    "commerce-tenant": {"service": "commerce", "issuer": ISSUER_AUTHORITY, "audience": AUD_COMMERCE,
                        "purposes": ("tenant",), "presenters": ("commerce_app",)},
    # OD-30 (post-checkpoint, 2026-12-06): a building-review acceptance is written by the references operator
    # credential ONLY under an assertion of this purpose, for the reviewer whose own token the authority verified.
    # The authority signs it with the same private key under a SECOND kid (<kid>.review): one key id = one
    # (purposes, presenters) binding, so a tenant assertion can never be presented by commerce_references and a
    # review assertion never by commerce_app.
    "commerce-review": {"service": "commerce", "issuer": ISSUER_AUTHORITY, "audience": AUD_COMMERCE,
                        "purposes": ("building_review",), "presenters": ("commerce_references",)},
    "twin-session": {"service": "twin", "issuer": ISSUER_AUTHORITY, "audience": AUD_TWIN,
                     "purposes": ("session",), "presenters": ("twin_reviewer", "twin_contributor")},
    "weespas-api": {"service": "weespas", "issuer": ISSUER_WEESPAS_API, "audience": AUD_WEESPAS,
                    "purposes": ("user", "listing_state"), "presenters": ("weespas_app",)},
    "weespas-worker": {"service": "weespas", "issuer": ISSUER_WEESPAS_WORKER, "audience": AUD_WEESPAS,
                       "purposes": ("retention", "listing_state"), "presenters": ("weespas_worker",)},
    # PROJECT-OWNER DECISIONS (2026-12-15 engineering, NOT an Owner decision itself). A decision that changes who may
    # do something the Owner reserved (a Manager's financial authority; a C4 infrastructure grant or public
    # generalisation) is recorded ONLY under an assertion signed by the PROJECT OWNER's own key — issuer
    # ``pe-project-owner``, purpose ``owner_decision`` — whose claims carry the SHA-256 of the exact decision document
    # (``dsh``) and its kind (``dkd``). The private key is the Owner's alone (never on a server); its PUBLIC key is
    # registered by the provisioning (superuser) credential under one of these profiles. It is presented by the
    # MIGRATION credential (the administration process that records decisions), so possession of that credential
    # alone records nothing, and a text reference, a JSON file declaring itself approved or a configuration flag is
    # never enough. NO key of this issuer is registered anywhere today: every decision of this kind is UNVERIFIABLE
    # and every dependent authority is default-deny (commerce/core/owner_decisions.py; twin migration 0026).
    "commerce-owner-decision": {"service": "commerce", "issuer": "pe-project-owner", "audience": AUD_COMMERCE,
                                "purposes": ("owner_decision",), "presenters": ("commerce_migrator",)},
    "twin-owner-decision": {"service": "twin", "issuer": "pe-project-owner", "audience": AUD_TWIN,
                            "purposes": ("owner_decision",), "presenters": ("twin_migrator",)},
}
ISSUER_PROJECT_OWNER = "pe-project-owner"
PURPOSE_OWNER_DECISION = "owner_decision"

# The verifier functions a runtime role may EXECUTE (the only SECURITY DEFINER functions of pe_auth).
DEFINER_FUNCTIONS = ("establish(text, text, text)", "claims(text)", "clear()", "key_status(text)")
INTERNAL_FUNCTIONS = ("b64url_decode(text)", "os2ip(bytea)", "modexp65537(numeric, numeric, numeric, integer)",
                      "rs256_valid(text, bytea, numeric, numeric, integer, integer)", "issuer_key_derive()",
                      "issuer_key_guard()")
# Not SECURITY DEFINER, no data: the readiness probe every role of the model may call.
PUBLIC_FUNCTIONS = ("version()", "challenge()")


def ddl(verifier: str) -> tuple[str, ...]:
    """The pe_auth objects inside the (existing) schema. Run as the verifier role (``SET ROLE``) by a superuser — they
    are then owned by it. ``verifier`` names the owner in comments only."""
    return (
        f"COMMENT ON SCHEMA {SCHEMA} IS 'pe-dba/{VERSION}: database identity assertions (ops/db/assertions.py)'",
        f"REVOKE ALL ON SCHEMA {SCHEMA} FROM PUBLIC",
        # ---- the registered PUBLIC keys -------------------------------------------------------------------------
        f"""
CREATE TABLE IF NOT EXISTS {SCHEMA}.issuer_key (
    kid            text PRIMARY KEY CHECK (kid ~ '^[A-Za-z0-9._-]{{1,64}}$'),
    issuer         text NOT NULL CHECK (issuer ~ '^[a-z0-9][a-z0-9._-]{{0,63}}$'),
    audience       text NOT NULL CHECK (audience ~ '^pe-db:[a-z]{{1,32}}$'),
    purposes       text[] NOT NULL CHECK (cardinality(purposes) BETWEEN 1 AND 16
                                          AND array_position(purposes, NULL) IS NULL),
    presenters     text[] NOT NULL CHECK (cardinality(presenters) BETWEEN 1 AND 16
                                          AND array_position(presenters, NULL) IS NULL),
    max_lifetime_s integer NOT NULL CHECK (max_lifetime_s BETWEEN 10 AND 900),
    modulus        numeric NOT NULL CHECK (modulus > 0 AND scale(modulus) = 0),
    exponent       integer NOT NULL CHECK (exponent = 65537),
    modulus_bytes  integer NOT NULL CHECK (modulus_bytes BETWEEN 256 AND 512),
    modulus_digits integer NOT NULL,
    barrett_mu     numeric NOT NULL,
    spki_sha256    text NOT NULL CHECK (spki_sha256 ~ '^[0-9a-f]{{64}}$'),
    not_before     timestamptz NOT NULL DEFAULT statement_timestamp(),
    not_after      timestamptz,
    revoked_at     timestamptz,
    revoked_reason text,
    registered_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    registered_by  text NOT NULL DEFAULT session_user,
    CHECK (not_after IS NULL OR not_after > not_before),
    CHECK ((revoked_at IS NULL) = (revoked_reason IS NULL))
)""",
        # The derived columns are the database's own computation, never the registrant's.
        rf"""
CREATE OR REPLACE FUNCTION {SCHEMA}.issuer_key_derive() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE b integer := 0;
BEGIN
    WHILE power(256::numeric, b) <= NEW.modulus LOOP b := b + 1; END LOOP;
    IF b < 256 OR b > 512 THEN
        RAISE EXCEPTION 'pe_auth: an RSA modulus of 2048 to 4096 bits is required (got % bytes)', b;
    END IF;
    IF mod(NEW.modulus, 2) = 0 THEN RAISE EXCEPTION 'pe_auth: an RSA modulus is odd'; END IF;
    NEW.modulus_bytes := b;
    NEW.modulus_digits := length(NEW.modulus::text);
    -- div() truncates exactly; numeric '/' ROUNDS at scale 0 and would give floor + 1 about half the time
    NEW.barrett_mu := div(('1e' || (2 * NEW.modulus_digits))::numeric, NEW.modulus);
    NEW.registered_at := clock_timestamp();
    NEW.registered_by := session_user;
    RETURN NEW;
END $fn$""",
        f"DROP TRIGGER IF EXISTS trg_issuer_key_derive ON {SCHEMA}.issuer_key",
        f"CREATE TRIGGER trg_issuer_key_derive BEFORE INSERT ON {SCHEMA}.issuer_key "
        f"FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.issuer_key_derive()",
        # A key is never edited: it is revoked (once) or its end is brought forward; nothing else changes.
        rf"""
CREATE OR REPLACE FUNCTION {SCHEMA}.issuer_key_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
    IF TG_OP <> 'UPDATE' THEN
        RAISE EXCEPTION 'pe_auth.issuer_key: % is not permitted — revoke a key instead', TG_OP;
    END IF;
    IF (to_jsonb(NEW) - 'revoked_at' - 'revoked_reason' - 'not_after')
       IS DISTINCT FROM (to_jsonb(OLD) - 'revoked_at' - 'revoked_reason' - 'not_after') THEN
        RAISE EXCEPTION 'pe_auth.issuer_key: a registered key does not change (register a new kid)';
    END IF;
    IF OLD.revoked_at IS NOT NULL AND (NEW.revoked_at IS DISTINCT FROM OLD.revoked_at
                                       OR NEW.revoked_reason IS DISTINCT FROM OLD.revoked_reason) THEN
        RAISE EXCEPTION 'pe_auth.issuer_key: a revocation is final';
    END IF;
    IF NEW.not_after IS DISTINCT FROM OLD.not_after
       AND (NEW.not_after IS NULL OR (OLD.not_after IS NOT NULL AND NEW.not_after > OLD.not_after)) THEN
        RAISE EXCEPTION 'pe_auth.issuer_key: a key''s end can only be brought forward';
    END IF;
    RETURN NEW;
END $fn$""",
        f"DROP TRIGGER IF EXISTS trg_issuer_key_guard ON {SCHEMA}.issuer_key",
        f"CREATE TRIGGER trg_issuer_key_guard BEFORE UPDATE OR DELETE ON {SCHEMA}.issuer_key "
        f"FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.issuer_key_guard()",
        f"DROP TRIGGER IF EXISTS trg_issuer_key_no_truncate ON {SCHEMA}.issuer_key",
        f"CREATE TRIGGER trg_issuer_key_no_truncate BEFORE TRUNCATE ON {SCHEMA}.issuer_key "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {SCHEMA}.issuer_key_guard()",
        # ---- verified assertions (cache) and the per-transaction binding -----------------------------------------
        f"""
CREATE UNLOGGED TABLE IF NOT EXISTS {SCHEMA}.verified (
    digest      bytea NOT NULL,
    backend_pid integer NOT NULL,
    kid         text NOT NULL,
    claims      jsonb NOT NULL,
    expires_at  timestamptz NOT NULL,
    pop_n       numeric NOT NULL,                        -- the presenter key (cnf) and its Barrett constants
    pop_mu      numeric NOT NULL,
    pop_k       integer NOT NULL,
    pop_bytes   integer NOT NULL,
    PRIMARY KEY (digest, backend_pid)
)""",
        # Keyed per backend as well: a backend only ever inserts its OWN rows, so no transaction waits on another
        # backend's uncommitted insert of the same assertion (one request may hold two connections).
        f"CREATE INDEX IF NOT EXISTS ix_verified_expires ON {SCHEMA}.verified (expires_at)",
        f"""
CREATE UNLOGGED TABLE IF NOT EXISTS {SCHEMA}.binding (
    backend_pid integer PRIMARY KEY,
    postmaster  timestamptz NOT NULL,
    xact        xid8 NOT NULL,
    presenter   text NOT NULL,
    audience    text NOT NULL,
    kid         text NOT NULL,
    claims      jsonb NOT NULL,
    expires_at  timestamptz NOT NULL,
    bound_at    timestamptz NOT NULL
)""",
        # ---- RS256 in SQL ----------------------------------------------------------------------------------------
        rf"""
CREATE OR REPLACE FUNCTION {SCHEMA}.version() RETURNS integer LANGUAGE sql IMMUTABLE
SET search_path = pg_catalog, pg_temp AS $$ SELECT {VERSION} $$""",
        rf"""
CREATE OR REPLACE FUNCTION {SCHEMA}.b64url_decode(p text) RETURNS bytea LANGUAGE plpgsql IMMUTABLE STRICT
SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE s text;
BEGIN
    IF p !~ '^[A-Za-z0-9_-]*$' OR length(p) % 4 = 1 THEN
        RAISE EXCEPTION 'pe_auth: not base64url' USING ERRCODE = '28000';
    END IF;
    s := translate(p, '-_', '+/');
    RETURN decode(s || repeat('=', (4 - length(s) % 4) % 4), 'base64');
END $fn$""",
        # big-endian octets → integer, 7 octets (56 bits) per step
        rf"""
CREATE OR REPLACE FUNCTION {SCHEMA}.os2ip(b bytea) RETURNS numeric LANGUAGE plpgsql IMMUTABLE STRICT
SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE h text := encode(b, 'hex'); r numeric := 0; c text; i integer := 1;
BEGIN
    WHILE i <= length(h) LOOP
        c := substr(h, i, 14);
        -- an integer multiplier (2^(4·len) as bigint): power() on numeric would carry a fractional scale
        r := r * ((1::bigint << (4 * length(c)))::numeric) + ('x' || lpad(c, 16, '0'))::bit(64)::bigint;
        i := i + 14;
    END LOOP;
    RETURN r;
END $fn$""",
        # s^65537 mod n with Barrett reduction (base 10; mu = floor(10^(2k) / n), k = decimal digits of n)
        rf"""
CREATE OR REPLACE FUNCTION {SCHEMA}.modexp65537(s numeric, n numeric, mu numeric, k integer) RETURNS numeric
LANGUAGE plpgsql IMMUTABLE STRICT SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
    x numeric := s;
    sh1 numeric := ('1e-' || (k - 1))::numeric;          -- exact (a parsed literal, not a rounded power())
    sh2 numeric := ('1e-' || (k + 1))::numeric;
    i integer;
BEGIN
    IF s < 0 OR s >= n OR scale(n) <> 0 OR length(n::text) <> k THEN
        RAISE EXCEPTION 'pe_auth: modexp precondition' USING ERRCODE = '28000';
    END IF;
    FOR i IN 1 .. 16 LOOP                                  -- x := s^(2^16) mod n
        x := x * x;
        x := x - trunc(trunc(x * sh1) * mu * sh2) * n;
        -- Barrett leaves x < 3n; anything else means a wrong constant: refuse, never loop
        IF x >= 3 * n OR x < 0 THEN RAISE EXCEPTION 'pe_auth: modexp reduction' USING ERRCODE = '28000'; END IF;
        WHILE x >= n LOOP x := x - n; END LOOP;
    END LOOP;
    x := x * s;                                            -- · s  →  s^65537
    x := x - trunc(trunc(x * sh1) * mu * sh2) * n;
    IF x >= 3 * n OR x < 0 THEN RAISE EXCEPTION 'pe_auth: modexp reduction' USING ERRCODE = '28000'; END IF;
    WHILE x >= n LOOP x := x - n; END LOOP;
    RETURN x;
END $fn$""",
        # RSASSA-PKCS1-v1_5 / SHA-256: the full encoded message is rebuilt and compared.
        rf"""
CREATE OR REPLACE FUNCTION {SCHEMA}.rs256_valid(signing_input text, sig bytea, n numeric, mu numeric,
                                                 k integer, nbytes integer)
RETURNS boolean LANGUAGE plpgsql IMMUTABLE STRICT SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE s numeric; t bytea; em bytea;
BEGIN
    IF length(sig) <> nbytes THEN RETURN false; END IF;
    s := {SCHEMA}.os2ip(sig);
    IF s >= n THEN RETURN false; END IF;
    t := '\x3031300d060960864801650304020105000420'::bytea || sha256(convert_to(signing_input, 'UTF8'));
    em := '\x0001'::bytea || decode(repeat('ff', nbytes - 3 - length(t)), 'hex') || '\x00'::bytea || t;
    RETURN {SCHEMA}.modexp65537(s, n, mu, k) = {SCHEMA}.os2ip(em);
END $fn$""",
        # The proof-of-possession challenge of THIS transaction: '<backend pid>.<transaction id>' (assigns the id).
        rf"""
CREATE OR REPLACE FUNCTION {SCHEMA}.challenge() RETURNS text LANGUAGE sql VOLATILE PARALLEL UNSAFE
SET search_path = pg_catalog, pg_temp AS $$ SELECT pg_backend_pid()::text || '.' || pg_current_xact_id()::text $$""",
        # ---- the verifier --------------------------------------------------------------------------------------
        r"""
CREATE OR REPLACE FUNCTION pe_auth.establish(p_assertion text, p_audience text, p_proof text) RETURNS jsonb
LANGUAGE plpgsql VOLATILE SECURITY DEFINER PARALLEL UNSAFE
SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
    v_digest  bytea;
    v_parts   text[];
    v_header  jsonb;
    v_claims  jsonb;
    v_kid     text;
    k         pe_auth.issuer_key%ROWTYPE;
    v_now     numeric := extract(epoch FROM statement_timestamp());
    v_exp     numeric;
    v_iat     numeric;
    v_hit     boolean := false;
    v_cnf     jsonb;
    v_pop_n   numeric;
    v_pop_mu  numeric;
    v_pop_k   integer;
    v_pop_b   integer;
    v_xact    xid8;
BEGIN
    IF p_assertion IS NULL OR length(p_assertion) > 8192
       OR p_assertion !~ '^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$' THEN
        RAISE EXCEPTION 'database assertion refused: malformed' USING ERRCODE = '28000';
    END IF;
    IF p_audience IS NULL OR p_audience !~ '^pe-db:[a-z]{1,32}$' THEN
        RAISE EXCEPTION 'database assertion refused: unknown audience' USING ERRCODE = '28000';
    END IF;
    IF p_proof IS NULL OR length(p_proof) > 1024 OR p_proof !~ '^[A-Za-z0-9_-]+$' THEN
        RAISE EXCEPTION 'database assertion refused: no proof of possession' USING ERRCODE = '28000';
    END IF;
    v_digest := sha256(convert_to(p_assertion, 'UTF8'));
    SELECT c.claims, c.kid, c.pop_n, c.pop_mu, c.pop_k, c.pop_bytes
      INTO v_claims, v_kid, v_pop_n, v_pop_mu, v_pop_k, v_pop_b
      FROM pe_auth.verified c WHERE c.digest = v_digest LIMIT 1;
    v_hit := FOUND;
    IF NOT v_hit THEN
        v_parts := string_to_array(p_assertion, '.');
        BEGIN
            v_header := convert_from(pe_auth.b64url_decode(v_parts[1]), 'UTF8')::jsonb;
            v_claims := convert_from(pe_auth.b64url_decode(v_parts[2]), 'UTF8')::jsonb;
        EXCEPTION WHEN OTHERS THEN
            RAISE EXCEPTION 'database assertion refused: malformed' USING ERRCODE = '28000';
        END;
        IF jsonb_typeof(v_header) <> 'object' OR jsonb_typeof(v_claims) <> 'object'
           OR v_header ->> 'alg' IS DISTINCT FROM 'RS256' OR v_header ->> 'typ' IS DISTINCT FROM 'pe-dba+jwt'
           OR v_header ? 'crit' OR jsonb_typeof(v_header -> 'kid') IS DISTINCT FROM 'string' THEN
            RAISE EXCEPTION 'database assertion refused: header' USING ERRCODE = '28000';
        END IF;
        v_kid := v_header ->> 'kid';
        SELECT * INTO k FROM pe_auth.issuer_key WHERE kid = v_kid;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'database assertion refused: unknown key' USING ERRCODE = '28000';
        END IF;
        IF NOT pe_auth.rs256_valid(v_parts[1] || '.' || v_parts[2], pe_auth.b64url_decode(v_parts[3]),
                                    k.modulus, k.barrett_mu, k.modulus_digits, k.modulus_bytes) THEN
            RAISE EXCEPTION 'database assertion refused: signature' USING ERRCODE = '28000';
        END IF;
        IF jsonb_typeof(v_claims -> 'exp') IS DISTINCT FROM 'number' THEN
            RAISE EXCEPTION 'database assertion refused: claims' USING ERRCODE = '28000';
        END IF;
        -- the presenter's key (RFC 7800 cnf, an RSA JWK): only the holder of its private half can present this
        v_cnf := v_claims -> 'cnf' -> 'jwk';
        IF jsonb_typeof(v_cnf) IS DISTINCT FROM 'object' OR v_cnf ->> 'kty' IS DISTINCT FROM 'RSA'
           OR v_cnf ->> 'e' IS DISTINCT FROM 'AQAB' OR jsonb_typeof(v_cnf -> 'n') IS DISTINCT FROM 'string' THEN
            RAISE EXCEPTION 'database assertion refused: no presenter key' USING ERRCODE = '28000';
        END IF;
        BEGIN
            v_pop_n := pe_auth.os2ip(pe_auth.b64url_decode(v_cnf ->> 'n'));
            v_pop_b := length(pe_auth.b64url_decode(v_cnf ->> 'n'));
        EXCEPTION WHEN OTHERS THEN
            RAISE EXCEPTION 'database assertion refused: presenter key' USING ERRCODE = '28000';
        END;
        IF v_pop_b NOT BETWEEN 256 AND 512 OR v_pop_n < power(256::numeric, v_pop_b - 1) OR mod(v_pop_n, 2) = 0 THEN
            RAISE EXCEPTION 'database assertion refused: presenter key' USING ERRCODE = '28000';
        END IF;
        v_pop_k := length(trunc(v_pop_n)::text);
        v_pop_mu := div(('1e' || (2 * v_pop_k))::numeric, v_pop_n);       -- exact floor (not '/', which rounds)
        INSERT INTO pe_auth.verified (digest, backend_pid, kid, claims, expires_at, pop_n, pop_mu, pop_k, pop_bytes)
        VALUES (v_digest, pg_backend_pid(), v_kid, v_claims,
                to_timestamp(least((v_claims ->> 'exp')::numeric, v_now + 3600)), v_pop_n, v_pop_mu, v_pop_k, v_pop_b)
        ON CONFLICT (digest, backend_pid) DO NOTHING;
        -- the cache holds verified assertions only while they can still be used; a few expired rows per new one go
        -- (SKIP LOCKED: never wait on a row another transaction is removing)
        DELETE FROM pe_auth.verified WHERE ctid IN (
            SELECT ctid FROM pe_auth.verified WHERE expires_at < statement_timestamp() - interval '1 minute'
             LIMIT 64 FOR UPDATE SKIP LOCKED);
    ELSE
        SELECT * INTO k FROM pe_auth.issuer_key WHERE kid = v_kid;
    END IF;

    -- every presentation, cached or not: the key's state, the claims against the database clock and the presenter
    IF k.revoked_at IS NOT NULL OR statement_timestamp() < k.not_before
       OR (k.not_after IS NOT NULL AND statement_timestamp() >= k.not_after) THEN
        RAISE EXCEPTION 'database assertion refused: key not in force' USING ERRCODE = '28000';
    END IF;
    IF jsonb_typeof(v_claims -> 'iat') IS DISTINCT FROM 'number' OR jsonb_typeof(v_claims -> 'exp') IS DISTINCT FROM 'number'
       OR jsonb_typeof(v_claims -> 'jti') IS DISTINCT FROM 'string' OR jsonb_typeof(v_claims -> 'pur') IS DISTINCT FROM 'string'
       OR jsonb_typeof(v_claims -> 'iss') IS DISTINCT FROM 'string' OR jsonb_typeof(v_claims -> 'aud') IS DISTINCT FROM 'string'
       OR length(v_claims ->> 'jti') NOT BETWEEN 16 AND 64
       OR (v_claims ? 'sub' AND (jsonb_typeof(v_claims -> 'sub') IS DISTINCT FROM 'string'
                                 OR (v_claims ->> 'sub') !~ '^[[:graph:]]{1,255}$')) THEN
        RAISE EXCEPTION 'database assertion refused: claims' USING ERRCODE = '28000';
    END IF;
    v_exp := (v_claims ->> 'exp')::numeric;
    v_iat := (v_claims ->> 'iat')::numeric;
    IF v_exp <= v_now OR v_iat > v_now + 60 OR v_exp <= v_iat OR v_exp - v_iat > k.max_lifetime_s THEN
        RAISE EXCEPTION 'database assertion refused: expired or not yet valid' USING ERRCODE = '28000';
    END IF;
    IF v_claims ->> 'iss' IS DISTINCT FROM k.issuer THEN
        RAISE EXCEPTION 'database assertion refused: issuer' USING ERRCODE = '28000';
    END IF;
    IF v_claims ->> 'aud' IS DISTINCT FROM p_audience OR k.audience IS DISTINCT FROM p_audience THEN
        RAISE EXCEPTION 'database assertion refused: audience' USING ERRCODE = '28000';
    END IF;
    IF NOT (v_claims ->> 'pur') = ANY (k.purposes) THEN
        RAISE EXCEPTION 'database assertion refused: purpose' USING ERRCODE = '28000';
    END IF;
    IF NOT session_user::text = ANY (k.presenters) THEN
        RAISE EXCEPTION 'database assertion refused: presenter' USING ERRCODE = '28000';
    END IF;
    IF v_claims ? 'dbn' AND v_claims ->> 'dbn' IS DISTINCT FROM current_database()::text THEN
        RAISE EXCEPTION 'database assertion refused: database' USING ERRCODE = '28000';
    END IF;
    -- proof of possession for THIS backend and THIS transaction: a copy of the assertion (or of an earlier proof),
    -- seen in pg_stat_activity, a log or a dump, cannot be presented in any other transaction
    v_xact := pg_current_xact_id_if_assigned();
    IF v_xact IS NULL THEN
        RAISE EXCEPTION 'database assertion refused: no challenge in this transaction (call pe_auth.challenge() first)'
            USING ERRCODE = '28000';
    END IF;
    IF NOT pe_auth.rs256_valid('pe-dba-pop/1.' || pg_backend_pid()::text || '.' || v_xact::text || '.' || encode(v_digest, 'hex'),
                                pe_auth.b64url_decode(p_proof), v_pop_n, v_pop_mu, v_pop_k, v_pop_b) THEN
        RAISE EXCEPTION 'database assertion refused: proof of possession' USING ERRCODE = '28000';
    END IF;

    INSERT INTO pe_auth.binding (backend_pid, postmaster, xact, presenter, audience, kid, claims, expires_at, bound_at)
    VALUES (pg_backend_pid(), pg_postmaster_start_time(), pg_current_xact_id(), session_user, p_audience, k.kid,
            v_claims, to_timestamp(v_exp), clock_timestamp())
    ON CONFLICT (backend_pid) DO UPDATE
       SET postmaster = EXCLUDED.postmaster, xact = EXCLUDED.xact, presenter = EXCLUDED.presenter, audience = EXCLUDED.audience, kid = EXCLUDED.kid,
           claims = EXCLUDED.claims, expires_at = EXCLUDED.expires_at, bound_at = EXCLUDED.bound_at;
    RETURN v_claims - 'jti';
END $fn$""",
        r"""
CREATE OR REPLACE FUNCTION pe_auth.claims(p_audience text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER PARALLEL RESTRICTED
SET search_path = pg_catalog, pg_temp AS $fn$
    SELECT b.claims FROM pe_auth.binding b JOIN pe_auth.issuer_key k ON k.kid = b.kid
     WHERE b.backend_pid = pg_backend_pid()
       AND b.postmaster = pg_postmaster_start_time()       -- a row restored from a backup or another cluster: never
       AND b.xact = pg_current_xact_id_if_assigned()
       AND b.presenter = session_user::text
       AND b.audience = p_audience
       AND b.expires_at > statement_timestamp()
       AND k.revoked_at IS NULL AND (k.not_after IS NULL OR k.not_after > statement_timestamp())
$fn$""",
        r"""
CREATE OR REPLACE FUNCTION pe_auth.clear() RETURNS void LANGUAGE sql VOLATILE SECURITY DEFINER PARALLEL UNSAFE
SET search_path = pg_catalog, pg_temp AS $fn$
    DELETE FROM pe_auth.binding WHERE backend_pid = pg_backend_pid()
$fn$""",
        # readiness: the keys in force for an audience (no key material)
        r"""
CREATE OR REPLACE FUNCTION pe_auth.key_status(p_audience text)
RETURNS TABLE (kid text, issuer text, purposes text[], presenters text[], max_lifetime_s integer, in_force boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
    SELECT k.kid, k.issuer, k.purposes, k.presenters, k.max_lifetime_s,
           k.revoked_at IS NULL AND statement_timestamp() >= k.not_before
           AND (k.not_after IS NULL OR statement_timestamp() < k.not_after)
      FROM pe_auth.issuer_key k WHERE k.audience = p_audience ORDER BY k.kid
$fn$""",
    )


def grants(verifier: str, presenters: Sequence[str], readers: Sequence[str] = ()) -> tuple[str, ...]:
    """The privileges on pe_auth: USAGE + EXECUTE of the verifier functions for ``presenters`` (the runtime roles and
    the owner — whose own statements evaluate the policies too); SELECT on the key registry and USAGE for ``readers``
    (the backup role: a dump is complete). Nothing else for anyone; every internal function closed."""
    q = lambda n: '"' + n.replace('"', '""') + '"'  # noqa: E731
    out = [f"REVOKE ALL ON SCHEMA {SCHEMA} FROM PUBLIC",
           f"REVOKE ALL ON ALL TABLES IN SCHEMA {SCHEMA} FROM PUBLIC",
           f"REVOKE ALL ON ALL FUNCTIONS IN SCHEMA {SCHEMA} FROM PUBLIC"]
    everyone = [*presenters, *readers]
    if everyone:
        names = ", ".join(q(r) for r in everyone)
        out += [f"REVOKE ALL ON SCHEMA {SCHEMA} FROM {names}",
                f"REVOKE ALL ON ALL TABLES IN SCHEMA {SCHEMA} FROM {names}",
                f"REVOKE ALL ON ALL FUNCTIONS IN SCHEMA {SCHEMA} FROM {names}",
                f"GRANT USAGE ON SCHEMA {SCHEMA} TO {names}"]
    if presenters:
        names = ", ".join(q(r) for r in presenters)
        out += [f"GRANT EXECUTE ON FUNCTION {SCHEMA}.{fn} TO {names}" for fn in DEFINER_FUNCTIONS]
    if everyone:
        names = ", ".join(q(r) for r in everyone)
        out += [f"GRANT EXECUTE ON FUNCTION {SCHEMA}.{fn} TO {names}" for fn in PUBLIC_FUNCTIONS]
    if readers:
        names = ", ".join(q(r) for r in readers)
        out += [f"GRANT SELECT ON {SCHEMA}.issuer_key, {SCHEMA}.verified, {SCHEMA}.binding TO {names}"]
    return tuple(out)


def install(conn, verifier: str, presenters: Sequence[str], readers: Sequence[str] = ()) -> None:
    """Install / upgrade pe_auth owned by ``verifier`` (which must exist). Superuser connection; one transaction."""
    if not conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")).scalar():
        raise PermissionError("pe_auth is installed with the provisioning (superuser) credential")
    if conn.execute(text("SELECT rolcanlogin OR rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb "
                         "FROM pg_roles WHERE rolname = :r"), {"r": verifier}).scalar() is not False:
        raise RuntimeError(f"the verifier role {verifier} must exist and be NOLOGIN, without administrative attributes")
    q = '"' + verifier.replace('"', '""') + '"'
    owner = conn.execute(text("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = :s"),
                         {"s": SCHEMA}).scalar()
    if owner is not None and owner != verifier:
        conn.execute(text(f"ALTER SCHEMA {SCHEMA} OWNER TO {q}"))
    if owner is None:
        conn.execute(text(f"CREATE SCHEMA {SCHEMA} AUTHORIZATION {q}"))
    conn.execute(text(f"SET LOCAL ROLE {q}"))
    try:
        for stmt in ddl(verifier):
            conn.execute(text(stmt))
    finally:
        conn.execute(text("RESET ROLE"))
    for stmt in grants(verifier, presenters, readers):
        conn.execute(text(stmt))


def install_for_development(conn, presenters: Sequence[str] = ()) -> None:
    """A single-role DEVELOPMENT database (no provisioned role model): pe_auth owned by the connecting role. Never a
    production layout — ``findings`` reports it (the verifier must be a dedicated NOLOGIN role)."""
    me = conn.execute(text("SELECT current_user")).scalar()
    conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
    for stmt in ddl(me):
        conn.execute(text(stmt))
    for stmt in grants(me, [p for p in presenters if p != me]):
        conn.execute(text(stmt))


NO_USAGE = -1        # installed_version(): the schema exists but this credential may not use it


def installed_version(conn) -> Optional[int]:
    """The verifier's version; None when it is not installed; NO_USAGE when this credential has no USAGE on its schema
    (a role outside the model's presenters, e.g. the migrator: reported as a finding, never raised)."""
    present = conn.execute(text("SELECT has_schema_privilege(n.oid, 'USAGE') FROM pg_namespace n "
                                "WHERE n.nspname = :s"), {"s": SCHEMA}).first()
    if present is None:
        return None
    if not present[0]:
        return NO_USAGE
    if not conn.execute(text("SELECT to_regprocedure(:f)"), {"f": f"{SCHEMA}.version()"}).scalar():
        return None
    return int(conn.execute(text("SELECT pe_auth.version()")).scalar())


def findings(conn, *, verifier: Optional[str], presenters: Sequence[str] = (), audience: Optional[str] = None,
             require_keys: Sequence[tuple[str, str]] = ()) -> list[str]:
    """What makes the assertion verifier unfit (production start-up and the audit refuse on any finding). Catalog
    reads only. ``verifier`` None: development (ownership not checked). ``require_keys``: (purpose, presenter) pairs
    for which a key in force must be registered for ``audience``."""
    out: list[str] = []
    owner = conn.execute(text("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = :s"),
                         {"s": SCHEMA}).scalar()
    if owner is None:
        return [f"the database assertion verifier (schema {SCHEMA}) is not installed: provision the role model "
                f"(python -m PE.ops.db provision)"]
    version = installed_version(conn)
    if version == NO_USAGE:
        me = conn.execute(text("SELECT current_user::text")).scalar()
        return out + [f"{me} may not use the database assertion verifier (no USAGE on schema {SCHEMA}): it is not a "
                      "runtime credential of this database"]
    if version != VERSION:
        out.append(f"the database assertion verifier is version {version}, this release needs {VERSION}")
    if verifier is not None:
        if owner != verifier:
            out.append(f"schema {SCHEMA} is owned by {owner}, not the verifier role {verifier}")
        attrs = conn.execute(text("SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
                                  "FROM pg_roles WHERE rolname = :r"), {"r": verifier}).first()
        if attrs is None or any(attrs):
            out.append(f"the verifier role {verifier} must be NOLOGIN without administrative attributes")
        members = [r[0] for r in conn.execute(text(
            "SELECT u.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid "
            "JOIN pg_roles u ON u.oid = m.member WHERE g.rolname = :r OR u.rolname = :r"), {"r": verifier})]
        if members:
            out.append(f"the verifier role {verifier} has role memberships ({', '.join(sorted(members))})")
        foreign = [r[0] for r in conn.execute(text(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :s AND c.relowner <> (SELECT oid FROM pg_roles WHERE rolname = :v)"),
            {"s": SCHEMA, "v": verifier})]
        foreign += [r[0] for r in conn.execute(text(
            "SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = :s AND p.proowner <> (SELECT oid FROM pg_roles WHERE rolname = :v)"),
            {"s": SCHEMA, "v": verifier})]
        if foreign:
            out.append(f"{SCHEMA} objects not owned by the verifier: {', '.join(sorted(foreign))}")
        owns_elsewhere = conn.execute(text(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname NOT IN (:s, 'pg_toast') AND c.relowner = (SELECT oid FROM pg_roles WHERE rolname = :v)"),
            {"s": SCHEMA, "v": verifier}).scalar()
        if owns_elsewhere:
            out.append(f"the verifier role {verifier} owns {owns_elsewhere} relation(s) outside {SCHEMA}")
    expected_definers = {f"{SCHEMA}.{f}".replace(" ", "") for f in DEFINER_FUNCTIONS}
    for name, definer, config in conn.execute(text(
            "SELECT p.oid::regprocedure::text, p.prosecdef, p.proconfig FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = :s"), {"s": SCHEMA}):
        if definer and name.replace(" ", "") not in expected_definers:
            out.append(f"unexpected SECURITY DEFINER function {name} in {SCHEMA}")
        if not any(c.startswith("search_path=pg_catalog, pg_temp") for c in (config or [])):
            out.append(f"{name}: search_path is not pinned")
    for fn in DEFINER_FUNCTIONS:
        if not conn.execute(text("SELECT to_regprocedure(:f)"), {"f": f"{SCHEMA}.{fn}"}).scalar():
            out.append(f"verifier function {SCHEMA}.{fn} is missing")
    # nobody but the verifier writes pe_auth; the runtime roles read none of it
    for role in presenters:
        if not conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).first():
            continue
        for tbl in ("issuer_key", "verified", "binding"):
            if conn.execute(text("SELECT to_regclass(:t)"), {"t": f"{SCHEMA}.{tbl}"}).scalar():
                privs = [p for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
                         if conn.execute(text("SELECT has_table_privilege(:r, :t, :p)"),
                                         {"r": role, "t": f"{SCHEMA}.{tbl}", "p": p}).scalar()]
                if privs:
                    out.append(f"role {role} holds {'/'.join(privs)} on {SCHEMA}.{tbl}")
        for fn in DEFINER_FUNCTIONS:
            if not conn.execute(text("SELECT coalesce(has_function_privilege(:r, to_regprocedure(:f), 'EXECUTE'), "
                                     "false)"), {"r": role, "f": f"{SCHEMA}.{fn}"}).scalar():
                out.append(f"role {role} cannot execute {SCHEMA}.{fn}")
        for fn in INTERNAL_FUNCTIONS:
            if conn.execute(text("SELECT coalesce(has_function_privilege(:r, to_regprocedure(:f), 'EXECUTE'), "
                                 "false)"), {"r": role, "f": f"{SCHEMA}.{fn}"}).scalar():
                out.append(f"role {role} may execute the internal function {SCHEMA}.{fn}")
        if conn.execute(text("SELECT has_schema_privilege(:r, :s, 'CREATE')"), {"r": role, "s": SCHEMA}).scalar():
            out.append(f"role {role} may create objects in {SCHEMA}")
    for guard in ("trg_issuer_key_derive", "trg_issuer_key_guard", "trg_issuer_key_no_truncate"):
        state = conn.execute(text(
            "SELECT t.tgenabled FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = :s AND c.relname = 'issuer_key' "
            "AND t.tgname = :g"), {"s": SCHEMA, "g": guard}).scalar()
        if state is None or state == "D":
            out.append(f"guard {guard} on {SCHEMA}.issuer_key is missing or disabled")
    if audience is not None and require_keys:
        rows = [dict(r._mapping) for r in conn.execute(text("SELECT * FROM pe_auth.key_status(:a)"),
                                                       {"a": audience})]
        for purpose, presenter in require_keys:
            if not any(r["in_force"] and purpose in r["purposes"] and presenter in r["presenters"] for r in rows):
                out.append(f"no issuer key in force for {audience} purpose {purpose} presented by {presenter} "
                           f"(python -m PE.ops.db assertion-key register)")
    return out


# ---- key registration (the provisioning credential) -------------------------------------------------------------

def public_numbers(public_pem: str) -> tuple[int, int, str]:
    """(n, e, sha256 of the SubjectPublicKeyInfo DER) of an RSA public key — or of the public half of a private key."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    data = public_pem.encode() if isinstance(public_pem, str) else public_pem
    try:
        key = serialization.load_pem_public_key(data)
    except ValueError:
        key = serialization.load_pem_private_key(data, password=None).public_key()
    if not isinstance(key, rsa.RSAPublicKey):
        raise ValueError("an RSA key is required")
    nums = key.public_numbers()
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return nums.n, nums.e, hashlib.sha256(der).hexdigest()


def register_key(conn, *, kid: str, issuer: str, audience: str, public_pem: str, purposes: Iterable[str],
                 presenters: Iterable[str], max_lifetime_s: int = 300, not_after=None) -> None:
    """Register a PUBLIC key (superuser / the verifier only: no other role may write pe_auth.issuer_key)."""
    n, e, fp = public_numbers(public_pem)
    if e != 65537:
        raise ValueError("the public exponent must be 65537")
    conn.execute(text(
        "INSERT INTO pe_auth.issuer_key (kid, issuer, audience, purposes, presenters, max_lifetime_s, modulus, "
        "exponent, modulus_bytes, modulus_digits, barrett_mu, spki_sha256, not_after) "
        "VALUES (:kid, :iss, :aud, :pur, :pre, :life, CAST(:n AS numeric), :e, 0, 0, 0, :fp, :na)"),
        {"kid": kid, "iss": issuer, "aud": audience, "pur": list(purposes), "pre": list(presenters),
         "life": int(max_lifetime_s), "n": str(n), "e": e, "fp": fp, "na": not_after})


def revoke_key(conn, kid: str, reason: str) -> bool:
    return conn.execute(text(
        "UPDATE pe_auth.issuer_key SET revoked_at = clock_timestamp(), revoked_reason = :r "
        "WHERE kid = :k AND revoked_at IS NULL"), {"k": kid, "r": reason}).rowcount == 1


# ---- the issuer side ----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Signer:
    """An issuer's signing key. Lives in the ISSUER process only (never in a database, never in a presenter that is
    not also the issuer). ``lifetime_s`` must not exceed the registered key's ``max_lifetime_s``."""
    kid: str
    issuer: str
    private_pem: str
    lifetime_s: int = 120

    def mint(self, *, audience: str, purpose: str, cnf: dict, subject: Optional[str] = None,
             extra: Optional[dict] = None, lifetime_s: Optional[int] = None, now: Optional[float] = None) -> str:
        """``cnf``: the PRESENTER's public key (``Presenter.jwk()``) — the assertion is usable only with a proof
        signed by its private half, for the transaction it is presented in."""
        import jwt
        iat = int(now if now is not None else time.time())
        claims = {"iss": self.issuer, "aud": audience, "pur": purpose, "iat": iat,
                  "exp": iat + int(lifetime_s or self.lifetime_s), "jti": secrets.token_urlsafe(18),
                  "cnf": {"jwk": valid_jwk(cnf)}}
        if subject is not None:
            claims["sub"] = subject
        for k, val in (extra or {}).items():
            if k in claims:
                raise ValueError(f"claim {k} is reserved")
            claims[k] = val
        return jwt.encode(claims, _private_key(self.private_pem), algorithm="RS256",
                          headers={"typ": ASSERTION_TYPE, "kid": self.kid})


_KEYS: dict[str, object] = {}


def _private_key(pem: str):
    """The parsed private key, once per PEM: loading validates the RSA key (tens of milliseconds) — signing every
    assertion with a PEM string would pay that on each transaction."""
    key = _KEYS.get(pem)
    if key is None:
        from cryptography.hazmat.primitives import serialization
        key = _KEYS[pem] = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
    return key


# ---- the presenter side: proof of possession ------------------------------------------------------------------------

def _b64url(b: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def valid_jwk(jwk) -> dict:
    """A presenter key as an issuer accepts it: an RSA public JWK, e = 65537, 2048 – 4096 bits; nothing else kept."""
    import base64
    if not isinstance(jwk, dict) or jwk.get("kty") != "RSA" or jwk.get("e") != "AQAB" or not isinstance(jwk.get("n"), str):
        raise ValueError("the presenter key must be an RSA public JWK with e = AQAB")
    n = jwk["n"]
    if not 300 <= len(n) <= 700 or not all(c.isalnum() or c in "-_" for c in n):
        raise ValueError("the presenter key's modulus is not 2048 – 4096 bits of base64url")
    raw = base64.urlsafe_b64decode(n + "=" * (-len(n) % 4))
    if not 256 <= len(raw) <= 512 or raw[0] == 0 or raw[-1] % 2 == 0:
        raise ValueError("the presenter key's modulus is not 2048 – 4096 bits")
    return {"kty": "RSA", "e": "AQAB", "n": n}


class Presenter:
    """The ephemeral key of a process that PRESENTS assertions to the database (Commerce, the Weespas API and workers,
    the twin API). Generated in memory when the process first needs it; never written, logged or sent anywhere but
    its public half (``jwk()``), which the issuer binds into each assertion (``cnf``). Each transaction it presents an
    assertion in, it signs the database's challenge for THAT transaction (backend pid + transaction id) together with
    the assertion's digest: a copy of an assertion — from pg_stat_activity, a statement log, a dump — is useless in
    any other transaction or session."""

    def __init__(self, private_key=None):
        from cryptography.hazmat.primitives.asymmetric import rsa
        self._key = private_key or rsa.generate_private_key(public_exponent=65537, key_size=2048)
        n = self._key.public_key().public_numbers().n
        self._jwk = {"kty": "RSA", "e": "AQAB", "n": _b64url(n.to_bytes((n.bit_length() + 7) // 8, "big"))}

    def jwk(self) -> dict:
        return dict(self._jwk)

    def proof(self, challenge: str, assertion: str) -> str:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        msg = f"pe-dba-pop/1.{challenge}.{hashlib.sha256(assertion.encode('utf-8')).hexdigest()}".encode("ascii")
        return _b64url(self._key.sign(msg, padding.PKCS1v15(), hashes.SHA256()))


_presenter: Optional[Presenter] = None
_presenter_lock = __import__("threading").Lock()


def process_presenter() -> Presenter:
    """This process's presenter key (one per process; a forked worker generates its own on first use)."""
    global _presenter
    import os
    with _presenter_lock:
        if _presenter is None or getattr(_presenter, "_pid", None) != os.getpid():
            _presenter = Presenter()
            _presenter._pid = os.getpid()
        return _presenter


def establish(conn, assertion: str, audience: str, presenter: Optional[Presenter] = None) -> dict:
    """Present ``assertion`` in the transaction open on ``conn`` (a SQLAlchemy Connection): the database's challenge
    for this transaction, the proof, ``pe_auth.establish``. Raises (the database refused: fail closed)."""
    presenter = presenter or process_presenter()
    challenge = conn.execute(text(f"SELECT {SCHEMA}.challenge()")).scalar()
    return conn.execute(text(f"SELECT {SCHEMA}.establish(:a, :aud, :p)"),
                        {"a": assertion, "aud": audience, "p": presenter.proof(challenge, assertion)}).scalar()


def establish_cursor(cur, assertion: str, audience: str, presenter: Optional[Presenter] = None) -> None:
    """``establish`` on a DB-API (psycopg2) cursor."""
    presenter = presenter or process_presenter()
    cur.execute(f"SELECT {SCHEMA}.challenge()")
    challenge = cur.fetchone()[0]
    cur.execute(f"SELECT {SCHEMA}.establish(%s, %s, %s)", (assertion, audience, presenter.proof(challenge, assertion)))


def load_signer(*, key_path: str, kid: str, issuer: str, lifetime_s: int = 120) -> Optional[Signer]:
    """The signer configured by a key file, or None when no path is configured. A configured path that cannot be read
    raises: a deployment that named a key and lost it fails closed instead of running without assertions."""
    if not (key_path or "").strip():
        return None
    with open(key_path, "r", encoding="ascii") as fh:
        pem = fh.read()
    public_numbers(pem)                                  # an RSA private key, or this raises
    if not kid:
        raise ValueError(f"a key id is required for the assertion key {key_path}")
    return Signer(kid=kid, issuer=issuer, private_pem=pem, lifetime_s=lifetime_s)


def describe(assertion: str) -> dict:
    """The UNVERIFIED header and claims of an assertion (diagnostics and tests only — never a decision)."""
    import jwt
    return {"header": jwt.get_unverified_header(assertion),
            "claims": json.loads(jwt.utils.base64url_decode(assertion.split(".")[1]))}


def generate_signer(kid: str, issuer: str, *, lifetime_s: int = 120, bits: int = 2048) -> tuple[Signer, str]:
    """A NEW key pair: (the issuer's Signer, the PEM of its public half — what ``register_key`` takes). Disposable test
    databases, and an operator creating a key for an issuer (the private PEM is then written to the issuer's key file
    only: ``signer.private_pem``)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=bits)
    private_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()).decode("ascii")
    public_pem = key.public_key().public_bytes(serialization.Encoding.PEM,
                                               serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    return Signer(kid=kid, issuer=issuer, private_pem=private_pem, lifetime_s=lifetime_s), public_pem
