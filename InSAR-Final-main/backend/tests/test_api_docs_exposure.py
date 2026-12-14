"""A production instance serves no interactive docs and no OpenAPI schema (the full route and request map); development
keeps them. Fresh interpreter per case: the app object is built at import."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve()
_PROBES = ("app.main", "scripts.pipeline.control_api")


def _docs(value: str, module: str) -> str:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "/tmp"),
           "PYTHONPATH": os.pathsep.join([str(_HERE.parents[1]), str(_HERE.parents[1])]),
           "PYTHONDONTWRITEBYTECODE": "1", "INSAR_ENV": value}
    out = subprocess.run([sys.executable, "-c", f"from {module} import app; print(app.openapi_url, app.docs_url, app.redoc_url)"], env=env, cwd=str(_HERE.parents[1]),
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    return out.stdout.strip().splitlines()[-1]


@pytest.mark.parametrize("module", _PROBES)
def test_production_serves_no_docs_or_schema(module):
    assert _docs("production", module) == "None None None"


@pytest.mark.parametrize("module", _PROBES)
def test_development_keeps_the_docs(module):
    assert _docs("development", module) == "/openapi.json /docs /redoc"
