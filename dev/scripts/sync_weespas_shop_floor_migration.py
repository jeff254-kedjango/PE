"""(Re)generate Weespas migration e3f4a5b6c7d8 (the shop floor, M12 / WP-C12) from the model modules — a migration
must not import application code, so the table DDL (weespas/shopfloor/models.py) and the row-security SQL
(weespas/shopfloor/security.py) are INLINED in it, verbatim. Development helper, valid only while e3f4a5b6c7d8 is
unreleased; once released, a change needs a NEW revision instead.

    PYTHONPATH=<parent of PE> python PE/dev/scripts/sync_weespas_shop_floor_migration.py [--check]

tests/postgres/test_shop_floor_row_security.py asserts that the migration's SQL equals the modules' and that a
migrated database equals a freshly created one.
"""
from __future__ import annotations

import os
import pprint
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:////tmp/pe-sync-shop-floor-migration.sqlite3")   # never opened
os.environ.setdefault("SECRET_KEY", "generator-only")
os.environ.setdefault("APP_ENV", "test")

from PE.weespas.shopfloor import models as m  # noqa: E402
from PE.weespas.shopfloor import security  # noqa: E402
from PE.weespas.core.database import Base  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "weespas/migrations/versions/e3f4a5b6c7d8_shop_floor.py"

USER_COLUMNS = ("shop_presence_visibility", "share_phone_with_shops")


def _context():
    from alembic.autogenerate.api import AutogenContext
    from alembic.migration import MigrationContext
    mc = MigrationContext.configure(dialect_name="postgresql")
    return AutogenContext(mc, opts={"sqlalchemy_module_prefix": "sa.", "alembic_module_prefix": "op.",
                                    "user_module_prefix": None, "render_as_batch": False, "include_schemas": False,
                                    "render_item": None, "upgrade_token": "upgrades",
                                    "downgrade_token": "downgrades"})


def _indent(code: str, by: int) -> str:
    pad = " " * by
    return "\n".join(pad + line if line else line for line in code.splitlines())


def schema_code() -> str:
    """The body of upgrade() that creates what is absent: Alembic's own rendering of the models (op.add_column /
    op.create_table / op.create_index), each guarded by "only when absent"."""
    from alembic.autogenerate import render
    from alembic.operations import ops
    from PE.weespas.models.user import User
    ac = _context()
    out = []
    for name in USER_COLUMNS:
        code = render.render_op_text(ac, ops.AddColumnOp.from_column_and_tablename(None, "users", User.__table__.c[name]))
        out.append(f'    if "{name}" not in user_columns:\n{_indent(code, 8)}')
    for name in m.TABLES:
        table = Base.metadata.tables[name]
        block = [render.render_op_text(ac, ops.CreateTableOp.from_table(table))]
        for index in sorted(table.indexes, key=lambda i: i.name):
            block.append(render.render_op_text(ac, ops.CreateIndexOp.from_index(index)))
        out.append(f'    if "{name}" not in have:\n{_indent(chr(10).join(block), 8)}')
    return "\n".join(out) + "\n"


HEADER = '''"""the digital shop floor: tables sf_*, their row-level security, and the two shop-visibility settings on users

Commerce M12 / WP-C12 (docs/commerce/wp-c12-acceptance-record.md; weespas/shopfloor/**). ADDITIVE:

  * users.shop_presence_visibility ('pseudonymous' by default) and users.share_phone_with_shops (false by default):
    what a person lets SHOPS see. The defaults are the fail-closed interim of the open Owner decisions OD-36 / OD-25:
    a shop sees "a visitor", and no phone number leaves Weespas without the explicit setting (PRIV-SHOP-07);
  * nine tables — sf_member_grants, sf_conversations, sf_prompts (NO content column: the body of an unopened prompt
    lives 10 s in Redis and nowhere else), sf_messages, sf_attachments, sf_calls (metadata only; CHECK: only a
    customer starts a call), sf_blocks, sf_reports, sf_erased_files (the file to-do list of account erasure);
  * ENABLE + FORCE ROW LEVEL SECURITY on all nine, with policies decided by the DATABASE-VERIFIED user of the
    transaction (weespas_doc_user() — revision d2e3f4a5b6c7) and the member grants the server writes after Commerce
    authorised the person for the shop. A transaction without a verified principal sees and writes nothing;
  * ACCOUNT ERASURE: trigger trg_users_sf_erase (BEFORE DELETE on users) → sf_erase_user() removes / anonymises the
    person's shop-floor rows in the transaction that deletes the account — the existing erasure path (the admin /
    deletion-request routes delete the users row). SECURITY DEFINER, search_path pinned, no EXECUTE for anyone.

Idempotent and a repair (the pattern of c1d2e3f4a5b6): tables and columns are created only when absent (a
development create_all may have made them), functions are CREATE OR REPLACE, every policy is dropped and recreated
in this transaction, row security is enabled and forced again, and ANY other policy on the nine tables is dropped
(permissive policies are OR-ed: an extra one could only widen access). Rows are never read or rewritten.

Nothing is imported from the application (a migration must not): the table definitions below are Alembic's own
rendering of weespas/shopfloor/models.py (op.create_table / op.create_index / op.add_column — so the baseline
contract of scripts/legacy_adoption.py reads them from this file like every other revision's), and ROW_SECURITY_SQL
is, statement for statement, the SQL of weespas/shopfloor/security.py and erasure.py. Generated by
dev/scripts/sync_weespas_shop_floor_migration.py; tests/postgres/test_shop_floor_row_security.py asserts that this
file is what the generator produces and that an upgraded database equals a freshly installed one.

DOWNGRADE KEEPS EVERYTHING, like c1d2e3f4a5b6 and d2e3f4a5b6c7: the tables hold people's conversations (records the
previous release simply does not read) and the two users columns hold privacy choices; dropping them would destroy
data and — for share_phone_with_shops — would make the previous release send every phone number to Commerce again.
The previous release ignores all of it. A warning is logged.

Revision ID: e3f4a5b6c7d8
Revises: d2e3f4a5b6c7
Create Date: 2026-12-17
"""
import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e3f4a5b6c7d8'
down_revision: Union[str, Sequence[str], None] = 'd2e3f4a5b6c7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

log = logging.getLogger("alembic.runtime.migration")

'''

FOOTER = '''

def _drop_foreign_policies(bind) -> None:
    """Any policy on a shop-floor table that this revision does not define (an extra permissive policy widens)."""
    rows = bind.execute(sa.text(
        "SELECT c.relname, p.polname FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = current_schema() AND c.relname = ANY(:t)"),
        {"t": list(POLICIES)}).fetchall()
    for table, policy in rows:
        if policy not in POLICIES[table]:
            bind.execute(sa.text(f'DROP POLICY "{policy}" ON "{table}"'))


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        # SQLite (tests / single-user development): create_all builds the tables and columns; no row security there
        return
    inspector = sa.inspect(bind)
    have = set(inspector.get_table_names())
    user_columns = {c["name"] for c in inspector.get_columns("users")}
SCHEMA_CODE_PLACEHOLDER
    for stmt in ROW_SECURITY_SQL:
        bind.execute(sa.text(stmt))
    _drop_foreign_policies(bind)


def downgrade() -> None:
    log.warning("e3f4a5b6c7d8 downgrade: the shop-floor tables, their row security and the users columns "
                "shop_presence_visibility / share_phone_with_shops are KEPT (conversations are records; the privacy "
                "settings must not be lost). The previous release ignores them.")
'''


def render() -> str:
    def block(name: str, value) -> str:
        return f"{name} = " + pprint.pformat(value, width=118) + "\n"
    policies = {t: tuple(n for n, _letter in spec) for t, spec in security.POLICY_SPEC.items()}
    return (HEADER + block("ROW_SECURITY_SQL", tuple(security.ROW_SECURITY_SQL)) + "\n" + block("POLICIES", policies)
            + FOOTER.replace("SCHEMA_CODE_PLACEHOLDER\n", schema_code()))


def main(argv: list[str]) -> int:
    text = render()
    if "--check" in argv:
        if not MIGRATION.exists() or MIGRATION.read_text() != text:
            print(f"{MIGRATION} is not what the models generate: run this script without --check")
            return 1
        print("in sync")
        return 0
    MIGRATION.write_text(text)
    print(f"wrote {MIGRATION}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
