"""The DATABASE boundary of the shop floor: row-level security on every ``sf_*`` table (AC-C12-2 "at database level").

WHO IS ASKING is the database-verified principal of the property documents (models/property_document_security.py,
ops/db/assertions.py): an RS256 assertion the API signs for the signed-in user, which PostgreSQL verifies and binds to
one transaction. ``weespas_doc_user()`` is that user — never a setting a credential holder could type. A transaction
without one (no assertion key, a bare ``psql`` with the runtime credential, the read-only authority role) sees NO
shop-floor row and can write none.

WHAT A PERSON MAY TOUCH:

  * a CUSTOMER: their own conversations, messages, attachments, calls, prompts addressed to them, their blocks, their
    reports. Only a customer creates a conversation (by writing first, or by opening a prompt) and only a customer
    creates a call (OD-37 interim; also a CHECK constraint);
  * a SHOP MEMBER: the rows of the shop(s) for which ``sf_member_grants`` holds a row of theirs that has not expired,
    for the right the operation needs (read conversations / reply / prompt / answer calls). The server writes that
    row — for the signed-in member only, in the member's own transaction — right after Commerce answered "allowed"
    for this person, this shop and this permission (authority.py), and deletes it when Commerce refuses. Shop A's
    member has no grant for shop B, so shop B's rows do not exist for them;
  * a platform MODERATOR (Weespas staff / admin): the reports — and nothing else here;
  * ACCOUNT ERASURE: the deletion of a ``users`` row removes / anonymises that person's shop-floor rows through a
    trigger that runs as the owner (erasure.py) — the one SECURITY DEFINER function here, with no EXECUTE for anyone.

What this does NOT defend against, stated plainly: a process that holds the API's assertion signing key can assert
any user (the limit of the whole mechanism, 18-m7-security-hardening); and the grant row is written by the API, so a
compromised API process could grant itself — a compromised credential WITHOUT the key cannot.

A development database with one role (the tables' owner is the connecting role) is open to that owner, exactly as
the property documents are: the policies carry ``weespas_doc_is_table_owner()``. A provisioned role model
(<prefix>weespas_owner / weespas_app) — every disposable test stack and production — is enforced.

The SQL below is THE definition: a fresh install runs it after create_all; migration e3f4a5b6c7d8 inlines the same
text (asserted equal by tests/postgres/test_shop_floor_row_security.py).
"""
from __future__ import annotations

from sqlalchemy import event, text

from PE.weespas.core.database import Base
from PE.weespas.shopfloor import models as m

O = "(SELECT weespas_doc_is_table_owner())"
U = "(SELECT weespas_doc_user())"

FUNCTIONS = ("sf_member", "sf_moderator")

# table → ((policy, command letter of pg_policy.polcmd, SQL command, USING, WITH CHECK) …)
_SEES_CONVERSATION = "EXISTS (SELECT 1 FROM sf_conversations c WHERE c.id = conversation_id)"
_POLICIES: dict[str, tuple[tuple[str, str, str, str, str], ...]] = {
    "sf_member_grants": (
        ("sfg_read", "r", "SELECT", f"{O} OR user_id = {U}", ""),
        ("sfg_create", "a", "INSERT", "", f"{O} OR user_id = {U}"),
        ("sfg_change", "w", "UPDATE", f"{O} OR user_id = {U}", f"{O} OR user_id = {U}"),
        ("sfg_remove", "d", "DELETE", f"{O} OR user_id = {U}", ""),
    ),
    "sf_conversations": (
        ("sfc_read", "r", "SELECT", f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'read')", ""),
        ("sfc_create", "a", "INSERT", "", f"{O} OR customer_user_id = {U}"),
        ("sfc_change", "w", "UPDATE", f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'read')",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'read')"),
        ("sfc_remove", "d", "DELETE", O, ""),
    ),
    "sf_prompts": (
        ("sfp_read", "r", "SELECT",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'prompt') OR sf_member(shop_id, 'read')", ""),
        ("sfp_create", "a", "INSERT", "", f"{O} OR (sender_user_id = {U} AND sf_member(shop_id, 'prompt'))"),
        ("sfp_change", "w", "UPDATE",
         f"{O} OR customer_user_id = {U} OR sender_user_id = {U} OR sf_member(shop_id, 'prompt')",
         f"{O} OR customer_user_id = {U} OR sender_user_id = {U} OR sf_member(shop_id, 'prompt')"),
        ("sfp_remove", "d", "DELETE", O, ""),
    ),
    "sf_messages": (
        ("sfm_read", "r", "SELECT", f"{O} OR {_SEES_CONVERSATION}", ""),
        ("sfm_create", "a", "INSERT", "", f"""{O} OR (
        EXISTS (SELECT 1 FROM sf_conversations c WHERE c.id = conversation_id AND c.shop_id = sf_messages.shop_id)
        AND (
            (sender_kind IN ('customer', 'system') AND sender_user_id = {U}
             AND EXISTS (SELECT 1 FROM sf_conversations c WHERE c.id = conversation_id AND c.customer_user_id = {U}))
            OR (sender_kind IN ('shop', 'system') AND sender_user_id = {U} AND sf_member(shop_id, 'reply'))
            OR (sender_kind = 'system' AND sender_user_id = {U}
                AND (sf_member(shop_id, 'read') OR sf_member(shop_id, 'answer')))
            OR (sender_kind = 'shop' AND from_prompt_id IS NOT NULL
                AND EXISTS (SELECT 1 FROM sf_prompts p WHERE p.id = from_prompt_id AND p.customer_user_id = {U}
                               AND p.sender_user_id = sf_messages.sender_user_id
                               AND p.shop_id = sf_messages.shop_id))
        ))"""),
        ("sfm_change", "w", "UPDATE", O, O),
        ("sfm_remove", "d", "DELETE", O, ""),
    ),
    "sf_attachments": (
        ("sfa_read", "r", "SELECT", f"{O} OR {_SEES_CONVERSATION}", ""),
        ("sfa_create", "a", "INSERT", "", f"{O} OR (uploader_user_id = {U} AND {_SEES_CONVERSATION})"),
        ("sfa_change", "w", "UPDATE", f"{O} OR uploader_user_id = {U}", f"{O} OR uploader_user_id = {U}"),
        ("sfa_remove", "d", "DELETE", O, ""),
    ),
    "sf_calls": (
        ("sfk_read", "r", "SELECT",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'read') OR sf_member(shop_id, 'answer')", ""),
        ("sfk_create", "a", "INSERT", "", f"{O} OR customer_user_id = {U}"),
        ("sfk_change", "w", "UPDATE",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'answer') OR sf_member(shop_id, 'read')",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'answer') OR sf_member(shop_id, 'read')"),
        ("sfk_remove", "d", "DELETE", O, ""),
    ),
    "sf_blocks": (
        ("sfb_read", "r", "SELECT", f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'any')", ""),
        ("sfb_create", "a", "INSERT", "", f"""{O} OR (actor_user_id = {U} AND (
        (blocked_by = 'customer' AND customer_user_id = {U}) OR (blocked_by = 'shop' AND sf_member(shop_id, 'reply'))))"""),
        ("sfb_change", "w", "UPDATE", O, O),
        ("sfb_remove", "d", "DELETE", f"""{O} OR (blocked_by = 'customer' AND customer_user_id = {U})
        OR (blocked_by = 'shop' AND sf_member(shop_id, 'reply'))""", ""),
    ),
    "sf_reports": (
        ("sfr_read", "r", "SELECT", f"{O} OR reporter_user_id = {U} OR sf_moderator()", ""),
        ("sfr_create", "a", "INSERT", "", f"{O} OR reporter_user_id = {U}"),
        ("sfr_change", "w", "UPDATE", f"{O} OR sf_moderator()", f"{O} OR sf_moderator()"),
        ("sfr_remove", "d", "DELETE", O, ""),
    ),
    # The erasure to-do list (erasure.py): attachment ids whose files are still to be deleted. No personal data, so
    # it is readable and its rows removable by the API (which deletes the files) — but ONLY the erasure trigger
    # (running as the owner) can put an id there: a credential holder cannot make the API delete a live file.
    "sf_erased_files": (
        ("sfe_read", "r", "SELECT", "true", ""),
        ("sfe_create", "a", "INSERT", "", O),
        ("sfe_change", "w", "UPDATE", O, O),
        ("sfe_remove", "d", "DELETE", "true", ""),
    ),
}

ROW_SECURITY_TABLES = tuple(_POLICIES)
POLICY_SPEC = {table: tuple((name, letter) for name, letter, *_ in rows) for table, rows in _POLICIES.items()}


def _policy_sql() -> tuple[str, ...]:
    out: list[str] = []
    for table, rows in _POLICIES.items():
        out.append(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        out.append(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        for name, _letter, command, using, check in rows:
            out.append(f"DROP POLICY IF EXISTS {name} ON {table}")
            clause = (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")
            out.append(f"CREATE POLICY {name} ON {table} FOR {command}{clause}")
    return tuple(out)


def _erasure_sql() -> tuple[str, ...]:
    from PE.weespas.shopfloor import erasure
    return erasure.TRIGGER_SQL


ROW_SECURITY_SQL: tuple[str, ...] = (
    # plpgsql, NOT SECURITY DEFINER: it runs with the caller's rights, so the grant it reads is itself filtered by the
    # policy on sf_member_grants (a person reads only their own grants).
    r"""
CREATE OR REPLACE FUNCTION sf_member(p_shop text, p_right text) RETURNS boolean
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    u text := weespas_doc_user();
BEGIN
    IF u IS NULL OR p_shop IS NULL THEN
        RETURN false;
    END IF;
    RETURN EXISTS (
        SELECT 1 FROM sf_member_grants g
         WHERE g.shop_id = p_shop AND g.user_id = u AND g.expires_at > now()
           AND (p_right = 'any' OR g.right_name = p_right));
END;
$$;
""",
    r"""
CREATE OR REPLACE FUNCTION sf_moderator() RETURNS boolean
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    u text := weespas_doc_user();
BEGIN
    IF u IS NULL THEN
        RETURN false;
    END IF;
    RETURN EXISTS (SELECT 1 FROM users x
                    WHERE x.id = u AND x.is_active AND lower(x.role::text) IN ('staff', 'admin'));
END;
$$;
""",
    *_policy_sql(),
    # account erasure reaches the shop floor through the existing path — the deletion of the users row (erasure.py)
    *_erasure_sql(),
)

_PENDING = "pe_shop_floor_row_security_pending"


def _mark_pending(_table, connection, **_kw) -> None:
    if connection.dialect.name == "postgresql":
        connection.info[_PENDING] = True


def _install(_metadata, connection, **_kw) -> None:
    """After a create_all that created a shop-floor table (a fresh install): install the row security — when the
    verified-principal functions it reads exist (the property documents' hook installs them just before)."""
    if connection.dialect.name != "postgresql" or not connection.info.pop(_PENDING, False):
        return
    present = {r[0] for r in connection.execute(text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname = ANY(:t)"), {"t": ["users", *ROW_SECURITY_TABLES]})}
    ready = connection.execute(text(
        "SELECT to_regprocedure('public.weespas_doc_user()') IS NOT NULL "
        "AND to_regprocedure('public.weespas_doc_is_table_owner()') IS NOT NULL")).scalar()
    if not ready or not {"users", *ROW_SECURITY_TABLES} <= present:
        return
    for stmt in ROW_SECURITY_SQL:
        connection.execute(text(stmt))


for _model in (m.MemberGrant, m.Conversation, m.Prompt, m.Message, m.Attachment, m.Call, m.Block, m.Report,
               m.ErasedFile):
    event.listen(_model.__table__, "after_create", _mark_pending)
event.listen(Base.metadata, "after_create", _install)


def findings(conn, *, owner=None) -> list[str]:
    """Every deviation of this database from the declared shop-floor row security (catalog reads only)."""
    from PE.ops.db import privileges as P
    specs = tuple(P.RowSecurity(table, policies) for table, policies in POLICY_SPEC.items())
    return P.row_security_findings(conn, specs, functions=FUNCTIONS, owner=owner)
