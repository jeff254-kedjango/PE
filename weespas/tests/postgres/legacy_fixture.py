"""A SYNTHETIC legacy Weespas database shaped like the observed `commercial` development database.

What was observed (docs/production-readiness/DATABASE_REMEDIATION_REPORT.md §3): 9 tables, 657 rows —

    addresses 109 · agents 10 · contact_submissions 8 · deletion_requests 0 · properties 109 ·
    property_categories 13 · property_images 181 · property_videos 213 · users 14

no alembic_version, and a `users` table WITHOUT the five pending-contact columns
(pending_phone, pending_email, pending_contact_otp_hash, pending_contact_expires_at,
pending_contact_kind). Those five were introduced together with seven others by the hand-run
weespas/add_profile_fields.py, so a database lacking them is modelled as never having run that
script (the twelve are absent). `users.role` is VARCHAR(20) NOT NULL DEFAULT 'user', as the hand-run
add_roles.py created it (the models declare a PostgreSQL ENUM): the type-family check must accept it.
Only the absence of the five pending columns is EVIDENCE; the rest of the shape is inferred from the
scripts and is stated as such in the report.

Nothing here comes from the real database: no names, contacts, password hashes or media URLs. Every
value is generated (example.invalid addresses, +254700000xxx numbers, "synthetic-hash-…" strings).
Every foreign key points at an existing row, so referential-integrity checks are meaningful.

`build(url, variant)`:
  "observed"  the 9-table shape above (the primary fixture);
  "partial"   a later, partially initialised legacy shape — 12 of the 17 baseline tables (adds
              user_sessions, user_roles, favorites) and users WITH the pending-contact columns but
              still without the notify_* / profile preference columns.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import create_engine, text

OBSERVED_COUNTS = {
    "addresses": 109, "agents": 10, "contact_submissions": 8, "deletion_requests": 0,
    "properties": 109, "property_categories": 13, "property_images": 181, "property_videos": 213,
    "users": 14,
}
OBSERVED_TOTAL = 657
assert sum(OBSERVED_COUNTS.values()) == OBSERVED_TOTAL

PROFILE_COLUMNS = ("notify_inquiries_sms", "notify_inquiries_email", "notify_digest_email", "notify_push",
                   "default_radius_km", "preferred_listing_type", "language")
PENDING_COLUMNS = ("pending_phone", "pending_email", "pending_contact_otp_hash",
                   "pending_contact_expires_at", "pending_contact_kind")
MIGRATION_ADDED = {"users": ("phone_verified_at", "auth_epoch",
                             # e3f4a5b6c7d8 (WP-C12): a pre-Alembic database cannot carry these either
                             "shop_presence_visibility", "share_phone_with_shops"),
                   "properties": ("verification_status", "verified_at")}

# Users holding a legacy plaintext login code (c9d0e1f2a3b4 must clear exactly these).
OTP_USERS = {"u-03": ("123456", True), "u-07": ("654321", True), "u-11": (None, True)}
T0 = dt.datetime(2025, 3, 1, 9, 0, tzinfo=dt.timezone.utc)


def _metadata():
    import PE.weespas.main  # noqa: F401  (registers every model)
    from PE.weespas.core.schema_check import _metadata as md
    return md()


def _schema(conn, variant: str) -> None:
    md = _metadata()
    names = list(OBSERVED_COUNTS)
    if variant == "partial":
        names += ["user_sessions", "user_roles", "favorites"]
    tables = [t for t in md.sorted_tables if t.name in names]
    md.create_all(conn, tables=tables)
    drop = {t: list(c) for t, c in MIGRATION_ADDED.items()}
    drop["users"] += list(PROFILE_COLUMNS)
    if variant == "observed":
        drop["users"] += list(PENDING_COLUMNS)
    for t, cols in drop.items():
        for c in cols:
            conn.execute(text(f'ALTER TABLE {t} DROP COLUMN IF EXISTS "{c}"'))
    # users.role as the hand-run add_roles.py made it (VARCHAR, not the models' ENUM).
    conn.execute(text("ALTER TABLE users ALTER COLUMN role DROP DEFAULT"))
    conn.execute(text("ALTER TABLE users ALTER COLUMN role TYPE VARCHAR(20) USING role::text"))
    conn.execute(text("ALTER TABLE users ALTER COLUMN role SET DEFAULT 'user'"))
    conn.execute(text("DROP TYPE IF EXISTS userrole"))


def _rows():
    """Deterministic synthetic rows with valid relationships (exact observed cardinalities)."""
    cats = [{"id": f"cat-{i:02d}", "name": f"Category {i:02d}", "slug": f"category-{i:02d}",
             "description": f"Synthetic category {i}", "display_order": i, "is_active": True}
            for i in range(1, 14)]
    agents = [{"id": f"ag-{i:02d}", "agent_name": f"Synthetic Agent {i:02d}",
               "agent_phone_number": f"+254700001{i:03d}", "email": f"agent{i:02d}@example.invalid",
               "bio": f"Synthetic bio {i}", "is_verified": i % 2 == 0, "is_active": True}
              for i in range(1, 11)]
    props = []
    for i in range(1, 110):
        props.append({
            "id": f"p-{i:03d}", "title": f"Synthetic listing {i:03d}", "description": f"Description {i}",
            "price": Decimal(f"{10000 + i * 137}.50"), "currency": "KES",
            "listing_type": "RENT" if i % 3 else "SALE",
            "category_id": cats[i % 13]["id"],
            "agent_id": agents[i % 10]["id"] if i % 11 else None,      # some listings have no agent
            "is_engineer_certified": i % 5 == 0, "is_featured": i % 17 == 0, "is_active": i % 23 != 0,
            "bedrooms": i % 6, "bathrooms": 1 + i % 3, "size": f"{40 + i} sqm", "size_numeric": 40.0 + i,
            "view_count": i * 3, "created_at": T0 + dt.timedelta(hours=i)})
    addrs = [{"id": f"a-{i:03d}", "property_id": f"p-{i:03d}", "location_name": f"Synthetic Estate {i % 20}",
              "street_address": f"{i} Example Road", "city": "Nairobi", "county": "Nairobi",
              "country": "Kenya", "latitude": Decimal("-1.200000") - Decimal(i) / Decimal(10000),
              "longitude": Decimal("36.800000") + Decimal(i) / Decimal(10000)} for i in range(1, 110)]
    imgs = [{"id": f"img-{i:03d}", "property_id": f"p-{(i % 109) + 1:03d}",
             "url": f"https://media.example.invalid/img/{i:03d}.jpg", "order": i // 109,
             "is_main": i <= 109, "mime_type": "image/jpeg", "file_size": 1000 + i} for i in range(1, 182)]
    vids = [{"id": f"vid-{i:03d}", "property_id": f"p-{(i * 7 % 109) + 1:03d}",
             "url": f"https://media.example.invalid/vid/{i:03d}.mp4", "title": f"Tour {i}",
             "duration": 30 + i, "order": i % 3, "mime_type": "video/mp4"} for i in range(1, 214)]
    users = []
    for i in range(1, 15):
        uid = f"u-{i:02d}"
        code, exp = OTP_USERS.get(uid, (None, False))
        users.append({
            "id": uid, "name": f"Synthetic User {i:02d}", "email": f"user{i:02d}@example.invalid",
            "phone": f"+254700000{i:03d}", "hashed_password": f"synthetic-hash-{i:02d}",
            "role": "agent" if i in (2, 4, 6) else ("admin" if i == 1 else "user"),
            "agent_id": {2: "ag-01", 4: "ag-02", 6: "ag-03"}.get(i), "is_public_profile": i % 2 == 0,
            "otp_code": code, "otp_expires_at": (T0 + dt.timedelta(minutes=5)) if exp else None,
            "is_active": i != 13, "last_seen_at": T0 + dt.timedelta(days=i),
            "created_at": T0 + dt.timedelta(days=i)})
    contacts = [{"id": f"c-{i}", "inquiry_purpose": "viewing" if i % 2 else "general",
                 "description": f"Synthetic inquiry {i}", "full_name": f"Synthetic Visitor {i}",
                 "email": f"visitor{i}@example.invalid", "phone": f"+254700002{i:03d}",
                 "message": f"Synthetic message {i}", "is_read": i % 3 == 0,
                 "property_id": f"p-{i * 9:03d}" if i % 4 else None, "created_at": T0 + dt.timedelta(days=i)}
                for i in range(1, 9)]
    return [("property_categories", cats), ("agents", agents), ("properties", props), ("addresses", addrs),
            ("property_images", imgs), ("property_videos", vids), ("users", users),
            ("contact_submissions", contacts)]


def _insert(conn, table: str, rows: list[dict]) -> None:
    if not rows:
        return
    cols = list(rows[0])
    q = ", ".join(f'"{c}"' for c in cols)
    v = ", ".join(f":{c}" for c in cols)
    conn.execute(text(f"INSERT INTO {table} ({q}) VALUES ({v})"), rows)  # nosec B608: fixed fixture names


def build(url: str, variant: str = "observed") -> dict:
    """Create the legacy schema and data in the (empty) database at `url`; return the counts."""
    eng = create_engine(url)
    try:
        with eng.begin() as conn:
            _schema(conn, variant)
            for table, rows in _rows():
                _insert(conn, table, rows)
            if variant == "partial":
                _insert(conn, "user_roles", [{"user_id": "u-02", "role": "agent"}, {"user_id": "u-01", "role": "admin"}])
                _insert(conn, "user_sessions", [{"id": f"s-{i}", "user_id": f"u-{i:02d}",
                                                 "session_token": f"synthetic-token-{i}"} for i in range(1, 4)])
                _insert(conn, "favorites", [{"id": "f-1", "user_id": "u-05", "property_id": "p-005"}])
        with eng.connect() as conn:
            return counts(conn)
    finally:
        eng.dispose()


def counts(conn) -> dict:
    return {t: conn.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in OBSERVED_COUNTS}  # nosec B608


# Relationships the fixture creates; each must hold before AND after adoption.
RELATIONSHIPS = (
    ("properties.category_id → property_categories", "SELECT count(*) FROM properties p LEFT JOIN property_categories c ON c.id = p.category_id WHERE c.id IS NULL"),
    ("properties.agent_id → agents", "SELECT count(*) FROM properties p LEFT JOIN agents a ON a.id = p.agent_id WHERE p.agent_id IS NOT NULL AND a.id IS NULL"),
    ("addresses.property_id → properties", "SELECT count(*) FROM addresses x LEFT JOIN properties p ON p.id = x.property_id WHERE p.id IS NULL"),
    ("property_images.property_id → properties", "SELECT count(*) FROM property_images x LEFT JOIN properties p ON p.id = x.property_id WHERE p.id IS NULL"),
    ("property_videos.property_id → properties", "SELECT count(*) FROM property_videos x LEFT JOIN properties p ON p.id = x.property_id WHERE p.id IS NULL"),
    ("users.agent_id → agents", "SELECT count(*) FROM users u LEFT JOIN agents a ON a.id = u.agent_id WHERE u.agent_id IS NOT NULL AND a.id IS NULL"),
    ("contact_submissions.property_id → properties", "SELECT count(*) FROM contact_submissions x LEFT JOIN properties p ON p.id = x.property_id WHERE x.property_id IS NOT NULL AND p.id IS NULL"),
)
# How many rows each relationship links (so "0 orphans" is not vacuous).
LINKED = {
    "properties.category_id → property_categories": 109, "properties.agent_id → agents": 100,
    "addresses.property_id → properties": 109, "property_images.property_id → properties": 181,
    "property_videos.property_id → properties": 213, "users.agent_id → agents": 3,
    "contact_submissions.property_id → properties": 6,
}


def relationship_report(conn) -> dict:
    out = {}
    for name, sql in RELATIONSHIPS:
        child = name.split(".")[0]
        col = name.split(".")[1].split(" ")[0]
        linked = conn.execute(text(f"SELECT count(*) FROM {child} WHERE {col} IS NOT NULL")).scalar()  # nosec B608
        out[name] = {"orphans": conn.execute(text(sql)).scalar(), "linked": linked}
    return out


def business_snapshot(conn) -> dict:
    """Every row of every legacy table, all ORIGINAL columns except the scrubbed secrets, keyed by id."""
    from PE.weespas.scripts.legacy_adoption import SCRUBBED_COLUMNS
    snap = {}
    for t in OBSERVED_COUNTS:
        cols = [r[0] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=:t "
            "ORDER BY ordinal_position"), {"t": t})]
        cols = [c for c in cols if c not in SCRUBBED_COLUMNS.get(t, ())]
        rows = conn.execute(text(f"SELECT {', '.join(chr(34) + c + chr(34) for c in cols)} FROM {t}")).mappings()  # nosec B608
        snap[t] = {"columns": cols, "rows": {r["id"]: {c: (str(r[c]) if r[c] is not None else None) for c in cols}
                                              for r in rows}}
    return snap
