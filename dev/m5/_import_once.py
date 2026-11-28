"""SUPERSEDED in M5.1c by dev/m5/_bench_unit.py (started by dev/m5/compare_import.py).

This M5.1b unit started the importer with `python -m PE.twin.identity` in whatever directory it was run from and with
whatever PYTHONPATH it inherited: Python puts the current directory first on sys.path, so the "baseline" and the
"candidate" could both import a third checkout, and nothing recorded which files were loaded. Its measurements could
not be attributed to a source tree. It is kept only so that nothing silently falls back to it.
"""
import sys

if __name__ == "__main__":
    sys.exit("dev/m5/_import_once.py is superseded: use dev/m5/compare_import.py (unit: dev/m5/_bench_unit.py), which "
             "materialises both source trees and verifies the files every process imported")
