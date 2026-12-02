"""ci/scripts/check_python_lock.py — an environment must HOLD what its requirements name.

    python3 -m unittest discover -s ci/tests -t .

Found 2026-12-02: a `pip install` that timed out left an empty virtualenv; nothing installed contradicted the lock,
so the check passed and ci/lib.sh stamped the environment as good — the next step died on a missing program. The
check now fails when a top-level requirement is not installed. The cases run the check as ci/lib.sh does: with the
interpreter of a (here: freshly made, empty) virtualenv.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "scripts" / "check_python_lock.py"


class LockCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp(prefix="pe-lock-check-"))
        cls.venv = cls.dir / "venv"                                # holds pip and setuptools only: an "empty" environment
        subprocess.run([sys.executable, "-m", "venv", str(cls.venv)], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def check(self, requirements: str, pins: str):
        (self.dir / "constraints.txt").write_text("# LOCK for a test — Python 0.0. \n" + pins)
        (self.dir / "requirements.txt").write_text(requirements)
        return subprocess.run([str(self.venv / "bin" / "python"), str(CHECK), str(self.venv), str(self.dir / "constraints.txt"),
                               str(self.dir / "requirements.txt")], capture_output=True, text=True)

    def test_an_environment_whose_install_failed_does_not_pass(self):
        r = self.check("pe-surely-not-installed==1.0\n", "pe-surely-not-installed==1.0\n")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("pe-surely-not-installed is required but not installed", r.stdout)

    def test_a_pin_nothing_requires_may_be_absent(self):
        r = self.check("", "pe-surely-not-installed==1.0\n")           # e.g. a platform-specific transitive pin
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_requirement_whose_marker_does_not_apply_here_may_be_absent(self):
        r = self.check('pe-surely-not-installed==1.0; python_version < "3.0"\n', "pe-surely-not-installed==1.0\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
