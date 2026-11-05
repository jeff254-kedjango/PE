"""RETIRED (M3, SECURITY.md §11.12): there is no revocation propagation any more.

Commerce and InSAR used to authorize from a Redis copy of session state that this worker kept
up to date. They now ask the session authority (services/session_authority.py) on every
protected request, so a revocation is enforced everywhere at its database commit and no worker
is involved. This entry point is kept only so an existing process definition does not crash-loop:

    python -m PE.weespas.workers.revocation_worker [--once]

retires the pre-M3 checkpoint (so un-upgraded commerce / InSAR instances fail closed), logs that
the worker is retired, and exits 0. Remove the process definition.
"""
from __future__ import annotations

import logging
import sys

logger = logging.getLogger(__name__)


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO)
    from PE.weespas.services import revocation_outbox
    state = revocation_outbox.fence_legacy_store()
    logger.warning("revocation_worker is retired (SECURITY.md §11.12): nothing to propagate. "
                   "Legacy checkpoint: %s. Remove this process definition.", state)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
