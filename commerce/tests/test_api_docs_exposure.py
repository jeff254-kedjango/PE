"""A production instance serves no interactive docs and no OpenAPI schema (the full route and request map); development
keeps them. Fresh interpreter per case: the app object is built at import."""
import os
import subprocess
import sys
from pathlib import Path


_HERE = Path(__file__).resolve()
_PROBE = "from PE.commerce.main import app; print(app.openapi_url, app.docs_url, app.redoc_url)"


def _docs(value: str) -> str:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "/tmp"),
           "PYTHONPATH": os.pathsep.join([str(_HERE.parents[3]), str(_HERE.parents[1])]),
           "PYTHONDONTWRITEBYTECODE": "1", "COMMERCE_ENV": value, "DATABASE_URL": "postgresql+psycopg2://nobody@127.0.0.1:1/none"}
    out = subprocess.run([sys.executable, "-c", _PROBE], env=env, cwd=str(_HERE.parents[1]),
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    return out.stdout.strip().splitlines()[-1]


def test_production_serves_no_docs_or_schema():
    assert _docs("production") == "None None None"


def test_development_keeps_the_docs():
    assert _docs("development") == "/openapi.json /docs /redoc"
