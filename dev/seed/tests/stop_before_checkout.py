"""TEST-ONLY launcher: the development seeder, KILLED between the basket and the checkout of one planned order.

    <commerce venv python> dev/seed/tests/stop_before_checkout.py --apply --phase commerce --workers 1 …
    PE_SEED_TEST_STOP_BEFORE_CHECKOUT=<order index>

It is ``python -m PE.dev.seed`` with one difference, applied in this process and (because the workers are spawned and
re-import the launching script) in every worker: when the seeder is about to send the checkout of that order — its
basket lines are already stored — the worker SIGKILLs the seeder process and itself. Nothing is rolled back, no
manifest is closed: exactly what an operator's kill, a power loss or the end of a time budget leaves behind. The
seeder's own code is not changed by this file and has no such switch.
"""
import multiprocessing
import os
import signal
import sys

from PE.dev.seed import commerce as _commerce

_call = _commerce.App.call


def _call_or_die(self, method, path, who, *, op=None, **kw):
    target = os.environ.get("PE_SEED_TEST_STOP_BEFORE_CHECKOUT")
    if target and op == f"checkout:{target}":
        if multiprocessing.parent_process() is not None:
            os.kill(os.getppid(), signal.SIGKILL)
        os.kill(os.getpid(), signal.SIGKILL)
    return _call(self, method, path, who, op=op, **kw)


_commerce.App.call = _call_or_die

if __name__ == "__main__":
    from PE.dev.seed.__main__ import main
    sys.exit(main())
