"""The digital shop floor's tables (Commerce M12 / WP-C12), registered where every model is found.

The models, their row-level security and their account-erasure trigger live in the package ``PE.weespas.shopfloor``
(models.py, security.py, erasure.py). Everything that needs "Base.metadata with EVERY model" — production start-up's
schema verification (core/schema_check.py), ``db_migrate install`` (create_all + stamp head), Alembic's environment
(migrations/env.py) — walks THIS package, ``PE.weespas.models``, and nothing else. This module is that registration:
importing it registers the nine ``sf_*`` tables on ``Base.metadata`` AND the ``after_create`` hooks that install
their row security and the erasure trigger on a fresh install — so ``install`` produces exactly what ``upgrade`` to
revision e3f4a5b6c7d8 produces (tests/postgres/test_shop_floor_row_security.py asserts the parity).

Without it (the defect of 2026-12-17, found by the fresh-install stacks): the tables were registered only when
main.py imported the router, so ``install`` stamped e3f4a5b6c7d8 without creating them and start-up then refused the
database.
"""
from PE.weespas.shopfloor import models as _models  # noqa: F401  (the nine sf_* tables)
from PE.weespas.shopfloor import security as _security  # noqa: F401  (after_create: row security + erasure trigger)
from PE.weespas.shopfloor import erasure as _erasure  # noqa: F401  (the erasure hooks of the User mapper)
from PE.weespas.shopfloor.models import (  # noqa: F401
    Attachment, Block, Call, Conversation, ErasedFile, MemberGrant, Message, Prompt, Report,
)
