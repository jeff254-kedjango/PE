"""The shop floor's DATA INVENTORY and its retention jobs — IDENTIFIED, NOT ACTIVATED.

OD-24 (category-specific retention periods) is OPEN: no period for chat, images, voice notes or call metadata is
approved, so NOTHING here deletes anything automatically and no schedule runs any of it. The one deletion that IS in
force is not here because it is not a retention job: the body of an unopened prompt is deleted 10 seconds after it
was sent (shopfloor/store.py — a feature requirement, AC-C12-1).

What this module gives the Owner / counsel / the DPIA (docs/privacy; AC-C12-8):

  ``INVENTORY``    every category of personal data the shop floor holds: where, why, who can read it, and the job
                   that WOULD remove it once a period is approved;
  ``plan(db, …)``  a DRY RUN: for periods supplied by the caller, how many rows / files each job would remove today.
                   It reads counts only and changes nothing;
  ``run(...)``     refuses. Activating a job requires an approved OD-24 period AND a code change (a reviewed release)
                   — deliberately not a configuration switch.

    python -m PE.weespas.shopfloor.retention          # prints the inventory (JSON)
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import timedelta
from typing import Optional

from PE.weespas.shopfloor import models as m


@dataclass(frozen=True)
class Category:
    key: str
    data: str                    # what it is
    subjects: str                # whose data
    store: str                   # where it lives
    purpose: str
    access: str                  # who can read it, by which path
    retention_now: str           # the behaviour IN FORCE today
    job: str                     # the per-category job that would enforce an approved period
    decision: str                # the Owner decision it waits for


INVENTORY: tuple[Category, ...] = (
    Category("presence", "that a signed-in customer has a shop's page open now; per-shop pseudonym; name and photo "
             "only if the customer chose 'named'", "customers",
             "Redis only: sf:presence:{shop}, sf:presence:u:{user}, sf:presence:e:{shop}:{user} (TTL 45 s)",
             "let the shop's authorised staff see and greet a customer who is in the shop",
             "members of THAT shop holding customers.presence.read (name / photo also need customers.profile.read); "
             "GET /shopfloor/shops/{id}/presence",
             "expires 45 s after the last heartbeat; removed at once on leaving, hiding or blocking; NO history exists",
             "none needed (volatile by construction)", "OD-36 (visibility default)"),
    Category("prompt_body", "the text of an unopened quick prompt", "shop members (authors), customers (recipients)",
             "Redis only: sf:prompt:{id} (PX 10000)",
             "show a short greeting to a customer who is in the shop",
             "the addressed customer, through GET /shopfloor/me/sync, for 10 s",
             "DELETED at 10 s (or at once when opened — it becomes a message — dismissed, reported or blocked). "
             "Never in PostgreSQL, a log, a notification or an event",
             "none (the 10-second deletion is the feature — IN FORCE)", "— (settled; AC-C12-1)"),
    Category("prompt_audit", "that a member prompted a customer in a shop, when, and what became of it — NO content",
             "shop members, customers", "PostgreSQL sf_prompts",
             "abuse handling and rate limiting; the minimal audit record without content (OD-35)",
             "the customer; members of that shop with customers.prompt.send / customers.conversation.read; "
             "a moderator only through a report that names it",
             "kept (no period approved)", "delete_prompt_audit(older_than)", "OD-35, OD-24"),
    Category("conversation", "conversations and their messages: text, emoji, shared location (lat/lng/accuracy), "
             "order / receipt REFERENCES (kind + id only), system lines of calls; sender name / title / photo "
             "snapshots of shop members", "customers, shop members", "PostgreSQL sf_conversations, sf_messages",
             "the customer ↔ shop conversation itself; history and reopening",
             "the customer; members of that shop with customers.conversation.read; nobody else (row-level security)",
             "kept (no period approved); a party cannot delete or edit a message",
             "delete_conversations(inactive_for) — messages, then the conversation; "
             "redact_locations(older_than) — null the coordinates of location messages", "OD-35, OD-24"),
    Category("attachment_image", "images shared in a conversation (re-encoded; EXIF / GPS removed)",
             "customers, shop members", "PostgreSQL sf_attachments (metadata) + private directory released/<id>",
             "show a product, a fault, a place", "the parties of the conversation (as above), only when scanned clean",
             "kept (no period approved)", "delete_attachments(kind=image, older_than) — file, then row state",
             "OD-35, OD-24"),
    Category("attachment_audio", "voice notes (as recorded)", "customers, shop members",
             "PostgreSQL sf_attachments (metadata) + private directory released/<id>",
             "speak instead of type", "the parties of the conversation, only when scanned clean",
             "kept (no period approved)", "delete_attachments(kind=audio, older_than)", "OD-35, OD-37, OD-24"),
    Category("attachment_quarantine", "uploads that were found unsafe or could not be scanned",
             "the uploader", "private directory quarantine/<id> + sf_attachments (state infected / scan_failed)",
             "keep unsafe content away from recipients; evidence for abuse handling",
             "nobody through the application (never served); operators with file access",
             "kept (no period approved)", "purge_quarantine(older_than)", "OD-24 (and M13's quarantine policy)"),
    Category("call_metadata", "that a customer called a shop: when, who answered, how it ended, duration — NO audio, "
             "NO SDP, NO network candidate", "customers, shop members", "PostgreSQL sf_calls",
             "show missed / past calls in the conversation; abuse handling",
             "the customer; members of that shop with customers.conversation.read / customers.call.answer",
             "kept (no period approved)", "delete_call_metadata(older_than)", "OD-37, OD-24"),
    Category("call_signalling", "WebRTC session descriptions and ICE candidates (contain IP addresses) of a call "
             "being set up", "the two parties", "Redis only: sf:call:{id}:{side} (TTL 180 s)",
             "let the two browsers connect", "the other party of that call",
             "deleted when the call ends; expires after 180 s regardless", "none needed (volatile)", "— "),
    Category("call_media", "the audio of a call", "the two parties", "NOWHERE — browser to browser (or through a "
             "TURN relay that forwards encrypted packets); no server of this system receives or stores it",
             "the conversation by voice", "the two parties, live", "never stored: no recording exists",
             "none possible", "OD-37 (recording: NONE unless decided otherwise)"),
    Category("blocks", "that a customer blocked / muted a shop, or a shop blocked a customer", "customers, shops",
             "PostgreSQL sf_blocks", "enforce the block / mute",
             "the customer; members of that shop (any shop-floor right)",
             "kept while in force; deleted when undone", "none while in force", "OD-24 (after an account closes)"),
    Category("reports", "a report of a conversation / message / prompt: reason, optional note (≤ 500 chars)",
             "reporter, reported party", "PostgreSQL sf_reports", "moderation",
             "the reporter; Weespas staff / admin (moderation queue)", "kept (no period approved)",
             "delete_reports(resolved_before)", "OD-24"),
    Category("member_grants", "that a person was verified by Commerce as an authorised member of a shop, for one "
             "right, until when", "shop members", "PostgreSQL sf_member_grants",
             "let the database enforce shop isolation", "the member themself",
             "expires after 60 s; refreshed while the member works; deleted when Commerce refuses",
             "purge_expired_grants() — housekeeping, not privacy-relevant", "—"),
    Category("settings", "shop_presence_visibility, share_phone_with_shops", "every user",
             "PostgreSQL users (two columns)", "the customer's own visibility choices",
             "the user; the application (to decide what a shop sees)", "kept with the account",
             "account erasure (existing deletion-request process)", "OD-36, OD-25 (defaults)"),
    Category("erasure_queue", "ids of attachment files still to be deleted after an account was erased — no "
             "personal data", "—", "PostgreSQL sf_erased_files", "finish an erasure (files cannot be deleted by the "
             "database)", "the application", "rows are removed as soon as the files are (normally at once)",
             "erasure.purge_files() — runs after every account deletion; idempotent", "—"),
    Category("rate_counters", "counters of prompts / messages / attachments / calls / reports per person",
             "customers, shop members", "Redis sf:limit:* (TTL = the window, ≤ 1 h)", "abuse control",
             "nobody (internal)", "expire with their window", "none needed (volatile)", "limits: NEEDS OWNER DECISION"),
)

NOT_BUILT = (
    "No job below is scheduled. No Celery beat entry, no cron, no start-up hook refers to this module.",
)
ERASURE = ("Account erasure DOES reach the shop floor: deleting the users row (the existing admin / deletion-request "
           "path) removes or anonymises the person's sf_* rows in the same transaction and their attachment files "
           "right after it (shopfloor/erasure.py).")


def plan(db, *, conversation_inactive_days: Optional[int] = None, attachment_days: Optional[int] = None,
         call_days: Optional[int] = None, prompt_audit_days: Optional[int] = None) -> dict:
    """DRY RUN — what each job would remove today for the periods given (None: not evaluated). Counts only."""
    now = m.utcnow()
    out: dict = {"dry_run": True, "deletes_anything": False, "evaluated_at": now.isoformat()}
    if conversation_inactive_days is not None:
        cut = now - timedelta(days=conversation_inactive_days)
        out["conversations"] = db.query(m.Conversation).filter(
            (m.Conversation.last_message_at < cut) | (m.Conversation.last_message_at.is_(None)
                                                      & (m.Conversation.created_at < cut))).count()
    if attachment_days is not None:
        cut = now - timedelta(days=attachment_days)
        out["attachments"] = db.query(m.Attachment).filter(m.Attachment.created_at < cut).count()
    if call_days is not None:
        out["calls"] = db.query(m.Call).filter(m.Call.created_at < now - timedelta(days=call_days)).count()
    if prompt_audit_days is not None:
        out["prompt_audit"] = db.query(m.Prompt).filter(
            m.Prompt.created_at < now - timedelta(days=prompt_audit_days)).count()
    return out


class RetentionNotApproved(RuntimeError):
    pass


def run(*_args, **_kwargs):
    """There is no approved retention period (OD-24): nothing is deleted. Always raises."""
    raise RetentionNotApproved("OD-24 is open: no shop-floor retention job may delete anything. Use plan() for a "
                               "dry run; activating a job is a reviewed code change after the Owner's decision.")


if __name__ == "__main__":
    print(json.dumps({"inventory": [asdict(c) for c in INVENTORY], "not_built": list(NOT_BUILT),
                      "erasure": ERASURE}, indent=2,
                     ensure_ascii=False))
