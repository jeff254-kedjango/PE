"""Account erasure reaches the shop floor — through the EXISTING erasure path, not a second one.

The existing path (routers/admin.py: an administrator deletes a user directly, or approves a deletion request) is
``DELETE`` of the ``users`` row; everything else follows from the database (ON DELETE CASCADE / SET NULL on the
tables that reference it). The shop floor joins it the same way: a ``BEFORE DELETE`` trigger on ``users``
(``sf_erase_user``) removes or anonymises that person's shop-floor rows IN THE SAME TRANSACTION as the account —
whichever code path, tool or SQL session deletes the row. There is nothing to remember to call.

What erasing a person does (``STATEMENTS`` — the one definition; the trigger body is generated from it):

  as a CUSTOMER   their conversations are deleted — with every message in them (the shop's too), every attachment
                  row, every call row; the prompt records addressed to them; their blocks and mutes; reports they
                  filed or that concern them;
  as a SHOP MEMBER (in other people's conversations) the attachments they uploaded are deleted (a voice note is
                  their voice); the messages they sent STAY — they are the customer's history — but lose the person:
                  no user id, the name becomes "Former staff member", no photo; the same for prompt records they
                  sent, calls they answered, blocks they set; reports they resolved lose the resolver;
  for both        their member grants; (Redis: presence is removed now; a pending prompt body dies within its 10 s).

FILES. A trigger cannot delete a file. It writes the ids of the attachment rows it removed into ``sf_erased_files``
(ids only — no personal data; only the trigger can insert there), and the application deletes those files right
after the transaction commits (``purge_files``). If the process dies in between, the to-do rows remain and the next
purge — any later erasure, or ``python -m PE.weespas.shopfloor.erasure`` — finishes the job. A file is deleted only
for an id listed there.

The trigger function is SECURITY DEFINER (search_path pinned, EXECUTE revoked from everybody — it only ever runs as
this trigger): the administrator's session has no shop-floor principal, and row security would otherwise make the
erasure silently delete nothing. It is the pattern of ``property_document_events_listing_state_check``.

On SQLite (tests, single-user development) there is no trigger: a mapper event runs the same statements.
"""
from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.orm import Session, object_session

from PE.weespas.models.user import User
from PE.weespas.shopfloor import config as cfg

logger = logging.getLogger(__name__)

FORMER_MEMBER = "Former staff member"
ERASED = "erased"

# Portable SQL; ``:uid`` is the account being erased. Order matters (file ids are recorded before rows go).
STATEMENTS: tuple[str, ...] = (
    """INSERT INTO sf_erased_files (attachment_id)
       SELECT a.id FROM sf_attachments a
        WHERE (a.uploader_user_id = :uid
               OR a.conversation_id IN (SELECT c.id FROM sf_conversations c WHERE c.customer_user_id = :uid))
          AND NOT EXISTS (SELECT 1 FROM sf_erased_files e WHERE e.attachment_id = a.id)""",
    "DELETE FROM sf_attachments WHERE uploader_user_id = :uid",
    "DELETE FROM sf_messages WHERE conversation_id IN (SELECT c.id FROM sf_conversations c WHERE c.customer_user_id = :uid)",
    "DELETE FROM sf_attachments WHERE conversation_id IN (SELECT c.id FROM sf_conversations c WHERE c.customer_user_id = :uid)",
    "DELETE FROM sf_calls WHERE customer_user_id = :uid",
    "DELETE FROM sf_conversations WHERE customer_user_id = :uid",
    f"UPDATE sf_messages SET sender_user_id = NULL, sender_name = '{FORMER_MEMBER}', sender_avatar = NULL "
    "WHERE sender_user_id = :uid",
    "DELETE FROM sf_prompts WHERE customer_user_id = :uid",
    f"UPDATE sf_prompts SET sender_user_id = '{ERASED}', sender_name = '{FORMER_MEMBER}', sender_avatar = NULL "
    "WHERE sender_user_id = :uid",
    f"UPDATE sf_calls SET accepted_by_user_id = NULL, accepted_by_name = '{FORMER_MEMBER}' WHERE accepted_by_user_id = :uid",
    "DELETE FROM sf_blocks WHERE customer_user_id = :uid",
    f"UPDATE sf_blocks SET actor_user_id = '{ERASED}' WHERE actor_user_id = :uid",
    "DELETE FROM sf_reports WHERE reporter_user_id = :uid OR customer_user_id = :uid",
    "UPDATE sf_reports SET resolved_by = NULL WHERE resolved_by = :uid",
    "DELETE FROM sf_member_grants WHERE user_id = :uid",
)

TRIGGER_SQL: tuple[str, ...] = (
    "CREATE OR REPLACE FUNCTION sf_erase_user() RETURNS trigger\n"
    "    LANGUAGE plpgsql SECURITY DEFINER\n"
    "    SET search_path = pg_catalog, public\n"
    "    AS $$\nBEGIN\n"
    + "".join("    " + " ".join(s.replace(":uid", "OLD.id").split()) + ";\n" for s in STATEMENTS)
    + "    RETURN OLD;\nEND;\n$$;\n",
    "REVOKE ALL ON FUNCTION sf_erase_user() FROM PUBLIC",
    "DROP TRIGGER IF EXISTS trg_users_sf_erase ON users",
    "CREATE TRIGGER trg_users_sf_erase BEFORE DELETE ON users FOR EACH ROW EXECUTE FUNCTION sf_erase_user()",
)

_FLAG = "pe_shop_floor_erasure_pending"


def _files_of(attachment_id: str) -> list[Path]:
    if not attachment_id or "/" in attachment_id or "\\" in attachment_id or attachment_id in (".", ".."):
        return []
    root = cfg.attachment_root()
    return [root / "quarantine" / attachment_id, root / "released" / attachment_id]


def purge_files(bind) -> int:
    """Delete the files of erased attachments (the to-do list ``sf_erased_files``), then the to-do rows. Idempotent;
    safe to run at any time. Returns the number of files removed."""
    removed = 0
    with bind.connect() as conn:
        ids = [r[0] for r in conn.execute(text("SELECT attachment_id FROM sf_erased_files"))]
        done = []
        for attachment_id in ids:
            ok = True
            for path in _files_of(attachment_id):
                try:
                    path.unlink()
                    removed += 1
                except FileNotFoundError:
                    pass
                except OSError as exc:                      # keep the to-do row: the next purge tries again
                    ok = False
                    logger.error("shopfloor.erasure file not removed id=%s err=%s", attachment_id, type(exc).__name__)
            if ok:
                done.append(attachment_id)
        for attachment_id in done:
            conn.execute(text("DELETE FROM sf_erased_files WHERE attachment_id = :a"), {"a": attachment_id})
        conn.commit()
    if ids:
        logger.info("shopfloor.erasure purged files=%s of attachments=%s", removed, len(ids))
    return removed


@event.listens_for(User, "before_delete")
def _erase_rows(_mapper, connection, target) -> None:
    """The account row is about to be deleted. PostgreSQL: the trigger does the rows. Elsewhere: do them here."""
    if connection.dialect.name != "postgresql":
        for stmt in STATEMENTS:
            connection.execute(text(stmt), {"uid": str(target.id)})
    session = object_session(target)
    if session is not None:
        session.info[_FLAG] = True
    try:                                                    # off every shop floor now (best effort: it lapses in 45 s)
        from PE.weespas.shopfloor import store
        store.presence_leave_all(str(target.id))
    except Exception:                                       # noqa: BLE001 — Redis down must not block an erasure
        pass


@event.listens_for(Session, "after_commit")
def _purge_after_commit(session: Session) -> None:
    if not session.info.pop(_FLAG, False):
        return
    try:
        purge_files(session.get_bind())
    except Exception as exc:                                # noqa: BLE001 — the to-do rows remain for the next purge
        logger.error("shopfloor.erasure purge deferred err=%s", type(exc).__name__)


@event.listens_for(Session, "after_rollback")
def _forget(session: Session) -> None:
    session.info.pop(_FLAG, None)


if __name__ == "__main__":
    from PE.weespas.core.database import engine
    print(f"removed {purge_files(engine)} file(s)")
