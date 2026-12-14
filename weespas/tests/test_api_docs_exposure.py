"""A production instance serves no interactive docs and no OpenAPI schema (the full route and request map,
/internal/* included); development and test keep them. Fresh interpreter: the app object is built at import."""
import os
import secrets
import subprocess
import sys
from pathlib import Path

import pytest

_PE_PARENT = str(Path(__file__).resolve().parents[2].parent)
_PROBE = "from PE.weespas.main import app; print(app.openapi_url, app.docs_url, app.redoc_url)"


def _docs(app_env: str) -> str:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "/tmp"),
           "PYTHONPATH": _PE_PARENT, "PYTHONDONTWRITEBYTECODE": "1", "APP_ENV": app_env,
           "SECRET_KEY": secrets.token_urlsafe(48), "DATABASE_URL": "postgresql+psycopg2://nobody@127.0.0.1:1/none"}
    out = subprocess.run([sys.executable, "-c", _PROBE], env=env, cwd=str(Path(__file__).resolve().parents[1]),
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    return out.stdout.strip().splitlines()[-1]


@pytest.mark.parametrize("app_env", ["production", "staging"])
def test_production_serves_no_docs_or_schema(app_env):
    assert _docs(app_env) == "None None None"


def test_development_keeps_the_docs():
    assert _docs("development") == "/openapi.json /docs /redoc"
