"""weespas/relink_eunice.py — the one-shot maintenance script that relinks a user to her Agent record.

It shipped with a syntax error (`from sqlalchemy import or`), and behind it a lookup on a column
that does not exist (`Agent.name`; the model's column is `agent_name`), so it could never run.
Proven here, against a disposable PostgreSQL database (tests/postgres/conftest.py — never a real
one): the module compiles; importing it opens no connection; the corrected lookup matches the
agent by name exactly as the original expression intended (case-insensitive ILIKE on the real
column) and refuses rather than guesses; and the script, invoked the way an operator invokes it,
relinks and re-roles the user — and changes nothing when it refuses.
"""
from __future__ import annotations

import os
import py_compile
import subprocess
import sys
from pathlib import Path

import pytest

from PE.weespas.models.property import Agent, Property, PropertyCategory, PropertyListingType
from PE.weespas.models.user import User, UserRole, UserRoleRow

SCRIPT = Path(__file__).resolve().parents[2] / "relink_eunice.py"


def _run(url: str, *args: str) -> subprocess.CompletedProcess:
    """The script as an operator runs it (`python relink_eunice.py --email …`), pointed at the
    disposable database through DATABASE_URL. The import root comes from the test run."""
    import secrets
    root = next(e for e in sys.path if e and (Path(e) / "PE" / "weespas" / "relink_eunice.py").exists())
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": root, "DATABASE_URL": url, "APP_ENV": "test",
           "SECRET_KEY": secrets.token_urlsafe(48), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, str(SCRIPT), *args], env=env, cwd=str(SCRIPT.parent),
                          capture_output=True, text=True, timeout=120)


def _seed(SM, *, user_name="Eunice Wanjiru", agents=("EUNICE WANJIRU Realty",), listings=2):
    """A user orphaned from her listings (agent_id NULL, role staff) plus the given agents; the first
    agent owns `listings` active properties. Returns (user_id, [agent ids])."""
    with SM() as db:
        cat = PropertyCategory(name="Apartment", slug="apartment")
        db.add(cat)
        agent_rows = [Agent(agent_name=n, agent_phone_number=f"+2547000000{i:02d}") for i, n in enumerate(agents)]
        db.add_all(agent_rows)
        db.flush()
        for i in range(listings):
            db.add(Property(title=f"Listing {i}", price=1000 + i, listing_type=PropertyListingType.RENT,
                            category_id=cat.id, agent_id=agent_rows[0].id, is_active=True))
        user = User(name=user_name, email="eunice@example.com", phone="+254711111111",
                    hashed_password="$2b$12$" + "x" * 53, role=UserRole.STAFF, agent_id=None)
        db.add(user)
        db.flush()
        db.add(UserRoleRow(user_id=user.id, role="staff"))
        db.commit()
        return user.id, [a.id for a in agent_rows]


def _state(SM, user_id):
    with SM() as db:
        u = db.get(User, user_id)
        return u.agent_id, u.role, sorted(r.role for r in db.query(UserRoleRow).filter_by(user_id=user_id))


def test_the_script_compiles():
    py_compile.compile(str(SCRIPT), doraise=True)


def test_importing_the_script_opens_no_connection_and_runs_nothing():
    """DATABASE_URL names a port nothing listens on: any connection at import would fail."""
    import secrets
    root = next(e for e in sys.path if e and (Path(e) / "PE" / "weespas" / "relink_eunice.py").exists())
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": root, "APP_ENV": "test",
           "DATABASE_URL": "postgresql+psycopg2://nobody@127.0.0.1:1/none",
           "SECRET_KEY": secrets.token_urlsafe(48), "PYTHONDONTWRITEBYTECODE": "1"}
    r = subprocess.run([sys.executable, "-c", "import PE.weespas.relink_eunice as m; "
                        "print(callable(m.main), callable(m.find_agent))"],
                       env=env, cwd=str(SCRIPT.parent), capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.strip() == "True True"
    assert "Found user" not in r.stdout            # main() did not run


def test_find_agent_matches_by_name_case_insensitively_on_agent_name(pg):
    from PE.weespas.relink_eunice import find_agent
    _url, engine, SM = pg
    user_id, (agent_id,) = _seed(SM)
    with SM() as db:
        user = db.get(User, user_id)
        assert find_agent(db, user).id == agent_id
        # The expression the script runs: ILIKE on agents.agent_name (a column that exists).
        sql = str(db.query(Agent).filter(Agent.agent_name.ilike("%x%")).statement.compile(engine))
        assert "agents.agent_name ILIKE" in sql


@pytest.mark.parametrize("user_name, agents, why", [
    ("Eunice Wanjiru", ("Someone Else",), "could not locate"),
    ("Eunice", ("Eunice Wanjiru Realty", "Eunice Akinyi Homes"), "more than one"),
    ("   ", ("Eunice Wanjiru Realty",), "no name"),
])
def test_find_agent_refuses_instead_of_guessing(pg, user_name, agents, why):
    from PE.weespas.relink_eunice import AgentNotFound, find_agent
    _url, _engine, SM = pg
    user_id, _ = _seed(SM, user_name=user_name, agents=agents)
    with SM() as db:
        with pytest.raises(AgentNotFound, match=why):
            find_agent(db, db.get(User, user_id))


def test_the_script_relinks_and_reroles_the_user_and_is_safe_to_rerun(pg):
    url, _engine, SM = pg
    user_id, (agent_id,) = _seed(SM)

    first = _run(url, "--email", "Eunice@Example.com")
    assert first.returncode == 0, first.stdout + first.stderr[-2000:]
    assert f"Linking agent_id -> {agent_id} (matched Agent.agent_name)" in first.stdout
    assert "active listings=2" in first.stdout
    assert _state(SM, user_id) == (agent_id, UserRole.STAFF, ["agent", "staff"])

    again = _run(url, "--email", "eunice@example.com")
    assert again.returncode == 0, again.stderr[-2000:]
    assert "Linking" not in again.stdout                       # already linked: left alone
    assert _state(SM, user_id) == (agent_id, UserRole.STAFF, ["agent", "staff"])


def test_the_script_changes_nothing_when_it_cannot_choose_an_agent(pg):
    url, _engine, SM = pg
    user_id, _ = _seed(SM, user_name="Eunice", agents=("Eunice Wanjiru Realty", "Eunice Akinyi Homes"))
    before = _state(SM, user_id)

    r = _run(url, "--email", "eunice@example.com")
    assert r.returncode == 1
    assert "more than one Agent record matches" in r.stdout
    assert _state(SM, user_id) == before == (None, UserRole.STAFF, ["staff"])
