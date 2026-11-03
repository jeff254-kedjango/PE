"""Media URLs a client may store through the Weespas API — today, the profile avatar.

``PATCH /auth/me`` takes an ``avatar`` string. It is shown to every other user who sees this
account (staff directory, search, agent profile, a shop's live viewers), so it may only be a
relative ``/uploads/...`` path — what ``POST /me/avatar`` returns and the frontend PATCHes
back — or a URL on a configured ``MEDIA_ORIGINS`` origin (core/media_policy.py).

Also here: the policy function against the cases shared with the frontend and with commerce
(weespas-frontend/src/utils/trustedMedia.vectors.json), and ``MEDIA_ORIGINS`` handling.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from PE.weespas.core import media_policy
from PE.weespas.core.config import Settings, settings
from PE.weespas.core.database import get_db
from PE.weespas.core.media_policy import (
    MAX_MEDIA_URL_LENGTH,
    is_allowed_media_url,
    media_url_problem,
    parse_media_origins,
    validated_media_url,
)
from PE.weespas.main import app
from PE.weespas.models.user import User
from PE.weespas.schemas.auth import UserUpdateRequest
from PE.weespas.services.auth_service import create_access_token
from tests.auth_helpers import make_user, memory_sessionmaker

API = "/api/v1"
_PE = Path(__file__).resolve().parents[2]
_VECTORS = json.loads((_PE / "weespas-frontend" / "src" / "utils" / "trustedMedia.vectors.json").read_text(encoding="utf-8"))

CDN = "https://cdn.weespas.example"
CDN_ORIGINS = f"{CDN}, https://media.weespas.example:8443"

DISALLOWED = [
    ("external https host", "https://evil.example/pixel.png"),
    ("external http host", "http://evil.example/pixel.png"),
    ("the dev seed data's image host", "https://images.unsplash.com/photo-1?w=500"),
    ("protocol-relative URL", "//evil.example/pixel.png"),
    ("protocol-relative URL to the configured host", "//cdn.weespas.example/a.webp"),
    ("lookalike: configured host as a subdomain label", "https://cdn.weespas.example.evil.example/a.png"),
    ("lookalike: configured host as the user name", "https://cdn.weespas.example@evil.example/a.png"),
    ("lookalike: trailing dot", "https://cdn.weespas.example./a.png"),
    ("configured host over http", "http://cdn.weespas.example/a.png"),
    ("credentials on the configured host", "https://user:pw@cdn.weespas.example/a.png"),
    ("javascript:", "javascript:alert(1)"),
    ("data: image", "data:image/png;base64,iVBORw0KGgo="),
    ("blob:", "blob:https://cdn.weespas.example/1234"),
    ("file:", "file:///etc/passwd"),
    ("vbscript:", "vbscript:msgbox(1)"),
    ("malformed: scheme only", "https://"),
    ("malformed: space in host", "https://evil example/a.png"),
    ("upload path without its leading slash", "uploads/avatars/a.png"),
    ("a path outside /uploads/", "/api/v1/auth/me"),
    ("dot-segments out of /uploads/", "/uploads/../api/v1/auth/me"),
    ("encoded dot-segments", "/uploads/%2E%2e/api/v1/auth/me"),
    ("backslashes", "\\\\evil.example\\a.png"),
    ("a newline", "/uploads/avatars/a.png\nX: y"),
]


# ─────────────────────────── the policy function ───────────────────────────

def _backend_origins(config: dict) -> frozenset:
    try:
        return parse_media_origins(config.get("mediaOrigins", ""))
    except ValueError:
        # Entries that are not bare origins: the service refuses to start with such a list
        # (see test_settings_*). Nothing is allowed under it.
        return frozenset()


@pytest.mark.parametrize("case", _VECTORS["cases"], ids=lambda c: f"[{c['config']}] {c['why']}")
def test_shared_vector(case):
    origins = _backend_origins(_VECTORS["configs"][case["config"]])
    candidate = case["url"].strip()
    assert is_allowed_media_url(candidate, origins) is case["backend"], media_url_problem(candidate, origins)


def test_shared_vectors_are_complete_and_backend_is_never_looser_than_frontend():
    cases = _VECTORS["cases"]
    assert len(cases) >= 90
    assert sum(1 for c in cases if c["backend"]) > 8
    assert [c for c in cases if c["backend"] and c["frontend"] is None] == []
    with pytest.raises(ValueError):
        parse_media_origins(_VECTORS["configs"]["badlist"]["mediaOrigins"])


def test_policy_module_is_identical_in_weespas_and_commerce():
    ours = Path(media_policy.__file__).read_bytes()
    theirs = (_PE / "commerce" / "core" / "media_policy.py").read_bytes()
    assert ours == theirs, "core/media_policy.py must be the same file in weespas and commerce"


@pytest.mark.parametrize("label,url", DISALLOWED, ids=[d[0] for d in DISALLOWED])
def test_disallowed_values_are_refused_with_and_without_a_media_origin(label, url):
    assert not is_allowed_media_url(url)
    assert not is_allowed_media_url(url, parse_media_origins(CDN_ORIGINS))


def test_length_limit_and_non_strings():
    assert is_allowed_media_url("/uploads/" + "a" * (MAX_MEDIA_URL_LENGTH - len("/uploads/")))
    assert not is_allowed_media_url("/uploads/" + "a" * MAX_MEDIA_URL_LENGTH)
    for value in (None, 7, [], {}, b"/uploads/a.png", ""):
        assert not is_allowed_media_url(value)
    with pytest.raises(ValueError) as err:
        validated_media_url("https://evil.example/secret-token-123")
    assert "evil.example" not in str(err.value)


# ─────────────────────────── MEDIA_ORIGINS ───────────────────────────

def test_parse_media_origins():
    assert parse_media_origins("") == frozenset()
    assert parse_media_origins("HTTPS://CDN.Weespas.Example:443/ , http://media.test:8080") == frozenset(
        {"https://cdn.weespas.example", "http://media.test:8080"}
    )
    for bad in ("*", "*.weespas.example", "https://*.weespas.example", "cdn.weespas.example",
                "https://cdn.weespas.example/images", "https://user:pw@cdn.weespas.example",
                "ftp://cdn.weespas.example", "https://", "https://cdn.weespas.example:99999"):
        with pytest.raises(ValueError):
            parse_media_origins(bad)


def test_settings_default_to_no_media_origin_and_refuse_a_bad_list():
    assert Settings.model_fields["media_origins"].default == ""
    assert Settings(_env_file=None, media_origins=CDN_ORIGINS).media_origins_set == frozenset(
        {CDN, "https://media.weespas.example:8443"}
    )
    for bad in ("*", "https://cdn.weespas.example/images", "cdn.weespas.example"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, media_origins=bad)


# ─────────────────────────── the profile-update schema ───────────────────────────

def test_avatar_accepts_an_upload_path_and_can_still_be_cleared():
    assert UserUpdateRequest(avatar="/uploads/avatars/u1-abc.webp").avatar == "/uploads/avatars/u1-abc.webp"
    assert UserUpdateRequest(avatar="  /uploads/avatars/u1-abc.webp ").avatar == "/uploads/avatars/u1-abc.webp"
    assert UserUpdateRequest(avatar=None).avatar is None
    assert UserUpdateRequest(avatar="").avatar == ""
    assert UserUpdateRequest(name="No avatar field").avatar is None


@pytest.mark.parametrize("label,url", DISALLOWED, ids=[d[0] for d in DISALLOWED])
def test_avatar_refuses_disallowed_urls(label, url, monkeypatch):
    monkeypatch.setattr(settings, "media_origins", CDN_ORIGINS)  # refused even with a CDN configured
    with pytest.raises(ValidationError):
        UserUpdateRequest(avatar=url)


def test_avatar_accepts_a_configured_origin_only_while_it_is_configured(monkeypatch):
    url = f"{CDN}/avatars/u1.webp"
    with pytest.raises(ValidationError):
        UserUpdateRequest(avatar=url)
    monkeypatch.setattr(settings, "media_origins", CDN_ORIGINS)
    assert UserUpdateRequest(avatar=url).avatar == url


# ─────────────────────────── PATCH /auth/me through HTTP ───────────────────────────

@pytest.fixture
def ctx(auth_redis):
    SM = memory_sessionmaker()

    def _override_db():
        db = SM()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    try:
        with SM() as db:
            user = make_user(db)
            uid = user.id
        headers = {"Authorization": f"Bearer {create_access_token(uid)}"}
        yield SimpleNamespace(client=TestClient(app), SM=SM, uid=uid, headers=headers)
    finally:
        app.dependency_overrides.pop(get_db, None)


def _stored_avatar(ctx):
    with ctx.SM() as db:
        return db.query(User).filter(User.id == ctx.uid).one().avatar


def test_patch_me_stores_an_upload_path(ctx):
    r = ctx.client.patch(f"{API}/auth/me", json={"avatar": "/uploads/avatars/u1-abc.webp"}, headers=ctx.headers)
    assert r.status_code == 200, r.text
    assert r.json()["avatar"] == "/uploads/avatars/u1-abc.webp"
    assert _stored_avatar(ctx) == "/uploads/avatars/u1-abc.webp"
    # …and it can be cleared again.
    assert ctx.client.patch(f"{API}/auth/me", json={"avatar": None}, headers=ctx.headers).status_code == 200
    assert _stored_avatar(ctx) is None


@pytest.mark.parametrize("label,url", DISALLOWED, ids=[d[0] for d in DISALLOWED])
def test_patch_me_refuses_a_disallowed_avatar_and_keeps_the_old_one(ctx, label, url, monkeypatch):
    monkeypatch.setattr(settings, "media_origins", CDN_ORIGINS)
    assert ctx.client.patch(f"{API}/auth/me", json={"avatar": "/uploads/avatars/original.webp"},
                            headers=ctx.headers).status_code == 200
    r = ctx.client.patch(f"{API}/auth/me", json={"avatar": url, "name": "Changed"}, headers=ctx.headers)
    assert r.status_code == 422, r.text
    assert _stored_avatar(ctx) == "/uploads/avatars/original.webp"
    with ctx.SM() as db:  # the rest of the refused request was not applied either
        assert db.query(User).filter(User.id == ctx.uid).one().name == "Test User"


def test_patch_me_accepts_a_configured_origin_and_refuses_it_when_unconfigured(ctx, monkeypatch):
    url = f"{CDN}/avatars/u1.webp"
    assert ctx.client.patch(f"{API}/auth/me", json={"avatar": url}, headers=ctx.headers).status_code == 422
    monkeypatch.setattr(settings, "media_origins", CDN_ORIGINS)
    r = ctx.client.patch(f"{API}/auth/me", json={"avatar": url}, headers=ctx.headers)
    assert r.status_code == 200, r.text
    assert _stored_avatar(ctx) == url


@pytest.mark.parametrize("header,value", [
    ("Host", "evil.example"),
    ("X-Forwarded-Host", "evil.example"),
    ("Origin", "https://evil.example"),
    ("Forwarded", "host=evil.example;proto=https"),
])
def test_the_allowed_origins_never_come_from_request_headers(ctx, header, value):
    r = ctx.client.patch(f"{API}/auth/me", json={"avatar": "https://evil.example/a.png"},
                         headers={**ctx.headers, header: value})
    assert r.status_code == 422, r.text
    assert _stored_avatar(ctx) is None


def test_other_profile_fields_are_unaffected(ctx):
    r = ctx.client.patch(f"{API}/auth/me", json={"name": "New Name"}, headers=ctx.headers)
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "New Name"


def test_a_legacy_avatar_is_left_as_it_is(ctx):
    """An avatar stored before the check existed is not rewritten or dropped by the API: the
    frontend refuses to load it (initials instead), and scripts/audit_media_urls.py reports it."""
    with ctx.SM() as db:
        db.query(User).filter(User.id == ctx.uid).update({"avatar": "https://images.unsplash.com/face.png"})
        db.commit()
    me = ctx.client.get(f"{API}/auth/me", headers=ctx.headers)
    assert me.status_code == 200, me.text
    assert me.json()["avatar"] == "https://images.unsplash.com/face.png"
    # Updating another field neither requires nor performs a rewrite.
    assert ctx.client.patch(f"{API}/auth/me", json={"name": "Still Me"}, headers=ctx.headers).status_code == 200
    assert _stored_avatar(ctx) == "https://images.unsplash.com/face.png"


# ─────────────────────────── legacy rows: the read-only audit ───────────────────────────

def test_audit_reports_legacy_urls_and_changes_nothing(ctx):
    from PE.weespas.models.property import Agent
    from PE.weespas.scripts.audit_media_urls import audit, report

    with ctx.SM() as db:
        db.query(User).filter(User.id == ctx.uid).update({"avatar": "https://images.unsplash.com/face.png"})
        make_user(db).avatar = "/uploads/avatars/fine.webp"
        db.add(Agent(agent_name="Seeded", agent_phone_number="+254700000001",
                     agent_profile_picture="//evil.example/a.png"))
        db.add(Agent(agent_name="CDN", agent_phone_number="+254700000002",
                     agent_profile_picture=f"{CDN}/agents/2.webp"))
        db.commit()

    with ctx.SM() as db:
        before = sorted((u.id, u.avatar) for u in db.query(User).all())
        findings = audit(db)
        assert sorted((f.column, f.where) for f in findings) == [
            ("agents.agent_profile_picture", "(protocol-relative URL)"),
            ("agents.agent_profile_picture", CDN),
            ("users.avatar", "https://images.unsplash.com"),
        ]
        # With the CDN configured, its row is no longer reported.
        assert sorted(f.where for f in audit(db, parse_media_origins(CDN_ORIGINS))) == [
            "(protocol-relative URL)", "https://images.unsplash.com",
        ]
        assert not db.new and not db.dirty and not db.deleted
        text = report(findings, list_rows=True)
        assert "nothing was changed" in text and "https://images.unsplash.com" in text
        assert "face.png" not in text  # origins only: the report does not reproduce stored URLs
        assert report([]) .startswith("No stored media URL")

    with ctx.SM() as db:
        assert sorted((u.id, u.avatar) for u in db.query(User).all()) == before


# ─────────────────────────── the three configurations agree ───────────────────────────

def test_check_media_origins_detects_drift_between_deployables(tmp_path, capsys):
    from PE.weespas.scripts.check_media_origins import main, read_env_value

    def env(name: str, text: str) -> str:
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def run(frontend: str, weespas: str, commerce: str) -> int:
        return main(["--frontend", env("fe.env", frontend), "--weespas", env("w.env", weespas), "--commerce", env("c.env", commerce)])

    assert read_env_value(Path(env("x.env", "# c\nA=1\nexport MEDIA_ORIGINS='https://a.example'\nMEDIA_ORIGINS=https://b.example\n")),
                          "MEDIA_ORIGINS") == "https://b.example"

    # Nothing configured anywhere, and the same set written differently, both agree.
    assert run("VITE_API_BASE_URL=/api/v1\n", "DATABASE_URL=x\n", "") == 0
    assert run(f"VITE_MEDIA_ORIGINS={CDN}, https://media.weespas.example:8443\n",
               "MEDIA_ORIGINS=https://media.weespas.example:8443,HTTPS://CDN.weespas.example:443/\n",
               f'MEDIA_ORIGINS="{CDN_ORIGINS}"\n') == 0
    assert "agree" in capsys.readouterr().out

    # An origin present in one place only.
    assert run(f"VITE_MEDIA_ORIGINS={CDN}\n", "", f"MEDIA_ORIGINS={CDN}\n") == 1
    assert f"weespas MEDIA_ORIGINS" in capsys.readouterr().out
    assert run("", "", f"MEDIA_ORIGINS={CDN}\n") == 1
    # An entry that is not a bare origin is reported, whichever file it is in.
    assert run("VITE_MEDIA_ORIGINS=https://*.weespas.example\n", "", "") == 1
    assert "not an origin" in capsys.readouterr().out
    # A missing file is a distinct failure.
    assert main(["--frontend", str(tmp_path / "nope.env"), "--weespas", env("w.env", ""), "--commerce", env("c.env", "")]) == 2


def test_the_committed_env_templates_do_not_trust_any_extra_origin():
    """The shipped templates enable no media origin: the default everywhere is fail-closed."""
    from PE.weespas.scripts.check_media_origins import read_env_value

    for relative, key in [
        ("weespas-frontend/.env.example", "VITE_MEDIA_ORIGINS"),
        ("deploy/weespas-frontend.env.prod.example", "VITE_MEDIA_ORIGINS"),
        ("weespas/.env.example", "MEDIA_ORIGINS"),
        ("commerce/.env.example", "MEDIA_ORIGINS"),
        ("deploy/weespas.env.prod.example", "MEDIA_ORIGINS"),
    ]:
        assert read_env_value(_PE / relative, key) == "", f"{relative} must not enable {key} by default"
    # …and the production template names no API host either: a build must be told, not guess.
    assert read_env_value(_PE / "deploy/weespas-frontend.env.prod.example", "VITE_API_BASE_URL") == ""
