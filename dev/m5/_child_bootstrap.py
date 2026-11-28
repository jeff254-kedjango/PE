"""Run `python -m <module>` so that the process REPORTS which files its code was loaded from (M5.1c).

    PE_IMPORT_ORIGINS_OUT=/path/origins.json  python _child_bootstrap.py PE.twin.identity import RUN_DIR …

The harness copies this file into a neutral directory (one that contains no package `PE`) and starts it from there:
`sys.path[0]` is then that directory, and the package can only come from PYTHONPATH — which the harness sets to ONE
variant root. At exit (also on sys.exit and on an exception) the process writes, for every loaded module of the
package, the file it came from, together with sys.path, the working directory and the interpreter. The harness
checks them (source_identity.check_origins): a run whose modules did not all come from its variant is invalid.

This file imports nothing of the package itself and is the same for every variant.
"""
import atexit
import importlib.util
import json
import os
import runpy
import sys

MAIN: dict = {}


def _report() -> None:
    out = os.environ.get("PE_IMPORT_ORIGINS_OUT")
    if not out:
        return
    mods = {name: getattr(m, "__file__", None) for name, m in sorted(sys.modules.items())
            if m is not None and (name == "PE" or name.startswith("PE."))}
    mods.update(MAIN)                    # the module run as __main__ is not in sys.modules under its own name
    top = sys.modules.get("PE")
    doc = {"pid": os.getpid(), "argv": sys.argv, "cwd": os.getcwd(), "executable": sys.executable, "sys_path": list(sys.path),
           "pythonpath_env": os.environ.get("PYTHONPATH"), "main_module": MAIN,
           # PE is a namespace package (no __init__.py): EVERY directory it is assembled from is reported
           "package_path": [str(p) for p in getattr(top, "__path__", [])] if top is not None else [],
           "modules": mods}
    tmp = out + ".tmp"
    with open(tmp, "w") as f:
        json.dump(doc, f, indent=1)
    os.replace(tmp, out)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: _child_bootstrap.py MODULE [ARGS…]")
    atexit.register(_report)
    module = sys.argv[1]
    spec = importlib.util.find_spec(module)
    if spec is not None and spec.submodule_search_locations is not None:      # a package: its __main__ is what runs
        spec = importlib.util.find_spec(module + ".__main__")
    if spec is not None:
        MAIN[spec.name] = spec.origin
    sys.argv = [module] + sys.argv[2:]
    runpy.run_module(module, run_name="__main__", alter_sys=True)
