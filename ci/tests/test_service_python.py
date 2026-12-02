"""Every service's lock is for the Python that ci/lib.sh records for it — and none for an end-of-life one.

    python3 -m unittest discover -s ci/tests -t .

ci/lib.sh pe_python_version is the ONE place a service's interpreter is recorded; the first line of each lock
(ci/constraints/<svc>.txt, written by ci/lock-python.sh) states the version it was generated on, and pe_setup_venv
refuses a pair that disagrees. This test holds the same agreement without building anything, and keeps the table
complete: until 2026-12-02 InSAR, mobility and the tools fell through to a default (PE_PYTHON_VERSION, 3.10) that
outlived the interpreter's support.
"""
from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

CI = Path(__file__).resolve().parents[1]
SERVICES = ("weespas", "commerce", "twin", "insar", "mobility", "tools")
# https://devguide.python.org/versions/ — end of life: 3.9 on 2025-10-31, 3.10 on 2026-10-01.
END_OF_LIFE = {"3.8", "3.9", "3.10"}


def recorded(service: str, env: dict | None = None) -> subprocess.CompletedProcess:
    script = f'source "{CI}/lib.sh" >/dev/null 2>&1; pe_python_version "$1"'
    with tempfile.TemporaryDirectory(prefix="pe-service-python-") as work:      # lib.sh makes its reports directory here
        return subprocess.run(["bash", "-c", script, "probe", service], capture_output=True, text=True,
                              env={"PATH": "/usr/bin:/bin", "PE_WORK": work, **(env or {})})


class ServicePython(unittest.TestCase):
    def test_each_lock_is_for_the_python_recorded_for_its_service(self):
        for service in SERVICES:
            with self.subTest(service=service):
                r = recorded(service)
                self.assertEqual(r.returncode, 0, r.stderr)
                first = (CI / "constraints" / f"{service}.txt").read_text().splitlines()[0]
                stated = re.search(r"— Python (\d+\.\d+)\. ", first)
                self.assertIsNotNone(stated, first)
                self.assertEqual(stated.group(1), r.stdout.strip())

    def test_no_service_is_on_an_end_of_life_python(self):
        for service in SERVICES:
            with self.subTest(service=service):
                self.assertNotIn(recorded(service).stdout.strip(), END_OF_LIFE)

    def test_the_environment_cannot_move_a_service_to_another_python(self):
        # PE_PYTHON_VERSION used to select the interpreter of InSAR, mobility and the tools.
        for service in SERVICES:
            with self.subTest(service=service):
                self.assertEqual(recorded(service, {"PE_PYTHON_VERSION": "3.10"}).stdout, recorded(service).stdout)

    def test_a_service_without_an_entry_is_refused_not_defaulted(self):
        r = recorded("no-such-service")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
