"""Media URLs a client may store: listing ``media_urls`` and shop ``avatar_url`` / ``banner_url``.

A stored media URL is loaded by every buyer's browser, so the API only stores a relative
``/uploads/...`` path or an absolute URL on a configured ``MEDIA_ORIGINS`` origin
(core/media_policy.py). Covered here:

  * the policy function, against the cases shared with the frontend and with weespas
    (weespas-frontend/src/utils/trustedMedia.vectors.json);
  * ``MEDIA_ORIGINS`` parsing and the fail-fast settings check;
  * every write route that carries a media URL — POST /shops, POST /shops/{id}/listings,
    POST /posts, PATCH /listings/{id} — through the real HTTP layer with real RS256 tokens;
  * legacy rows: a disallowed URL already in the database is neither rewritten nor dropped.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from PE.commerce.core import media_policy
from PE.commerce.core.config import Settings, settings
from PE.commerce.core.database import get_db
from PE.commerce.core.media_policy import (
    MAX_MEDIA_URL_LENGTH,
    is_allowed_media_url,
    media_url_problem,
    parse_media_origins,
    validated_media_url,
)
from PE.commerce.main import app
from PE.commerce.models.listing import Listing
from PE.commerce.models.seller import Shop
from PE.commerce.schemas.catalog import MAX_MEDIA_URLS, ListingCreate, ListingUpdate, PostCreate, ShopCreate

_PE = Path(__file__).resolve().parents[2]
_KEYS = Path(__file__).resolve().parents[3] / "PE" / "dev" / "keys"
_PRIVATE = (_KEYS / "insar_jwt_private.pem").read_text()
_VECTORS = json.loads((_PE / "weespas-frontend" / "src" / "utils" / "trustedMedia.vectors.json").read_text(encoding="utf-8"))

CDN = "https://cdn.weespas.example"
CDN_ORIGINS = f"{CDN}, https://media.weespas.example:8443"

# What a hostile client might send in place of an upload path. None may be stored — with or
# without a media origin configured.
DISALLOWED = [
    ("external https host", "https://evil.example/pixel.png"),
    ("external http host", "http://evil.example/pixel.png"),
    ("external IP address", "http://203.0.113.7/pixel.png"),
    ("the dev seed data's image host", "https://images.unsplash.com/photo-1?w=500"),
    ("protocol-relative URL", "//evil.example/pixel.png"),
    ("protocol-relative URL to the configured host", "//cdn.weespas.example/a.webp"),
    ("protocol-relative, backslashes", "\\\\evil.example\\pixel.png"),
    ("lookalike: configured host as a subdomain label", "https://cdn.weespas.example.evil.example/a.png"),
    ("lookalike: configured host as a path segment", "https://evil.example/cdn.weespas.example/a.png"),
    ("lookalike: configured host as the user name", "https://cdn.weespas.example@evil.example/a.png"),
    ("lookalike: configured host:port as credentials", "https://cdn.weespas.example:443@evil.example/a.png"),
    ("lookalike: trailing dot", "https://cdn.weespas.example./a.png"),
    ("lookalike: subdomain of the configured host", "https://img.cdn.weespas.example/a.png"),
    ("configured host over http", "http://cdn.weespas.example/a.png"),
    ("configured host on another port", "https://cdn.weespas.example:8443/a.png"),
    ("credentials on the configured host", "https://user:pw@cdn.weespas.example/a.png"),
    ("javascript:", "javascript:alert(1)"),
    ("data: image", "data:image/png;base64,iVBORw0KGgo="),
    ("blob:", "blob:https://cdn.weespas.example/1234"),
    ("file:", "file:///etc/passwd"),
    ("vbscript:", "vbscript:msgbox(1)"),
    ("ftp:", "ftp://cdn.weespas.example/a.png"),
    ("malformed: scheme only", "https://"),
    ("malformed: space in host", "https://evil example/a.png"),
    ("malformed: out-of-range port", "https://cdn.weespas.example:99999/a.png"),
    ("malformed: single slash", "https:/cdn.weespas.example/a.png"),
    ("malformed: newline in scheme", "ht\ntps://cdn.weespas.example/a.png"),
    ("upload path without its leading slash", "uploads/trade/images/a.png"),
    ("a path outside /uploads/", "/api/v1/orders"),
    ("dot-segments out of /uploads/", "/uploads/../api/v1/orders"),
    ("encoded dot-segments", "/uploads/%2e%2e/api/v1/orders"),
    ("a space in the path", "/uploads/trade/images/a b.png"),
    ("non-ASCII", "/uploads/trade/images/é.png"),
    ("over-long", "/uploads/" + "a" * MAX_MEDIA_URL_LENGTH),
]


# ─────────────────────────── the policy function ───────────────────────────

def _backend_origins(config: dict) -> frozenset:
    try:
        return parse_media_origins(config.get("mediaOrigins", ""))
    except ValueError:
        # An allow-list with entries that are not bare origins: the service refuses to start
        # with it (see test_settings_refuse_*). Nothing is allowed under it.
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
    theirs = (_PE / "weespas" / "core" / "media_policy.py").read_bytes()
    assert ours == theirs, "core/media_policy.py must be the same file in weespas and commerce"


def test_upload_paths_are_allowed_without_any_configuration():
    for url in ("/uploads/trade/images/a.webp", "/uploads/trade/videos/clip.mp4", "/uploads/images/x.png?v=2"):
        assert media_url_problem(url) is None


@pytest.mark.parametrize("label,url", DISALLOWED, ids=[d[0] for d in DISALLOWED])
def test_disallowed_values_are_refused_with_and_without_a_media_origin(label, url):
    assert not is_allowed_media_url(url)
    assert not is_allowed_media_url(url, parse_media_origins(CDN_ORIGINS))


@pytest.mark.parametrize("value", [None, 7, 1.5, True, [], {}, b"/uploads/a.png", ""])
def test_non_string_and_empty_values_are_refused(value):
    assert not is_allowed_media_url(value, parse_media_origins(CDN_ORIGINS))


def test_validated_media_url_trims_and_never_echoes_the_rejected_value():
    assert validated_media_url("  /uploads/a.webp \n") == "/uploads/a.webp"
    with pytest.raises(ValueError) as err:
        validated_media_url("https://evil.example/secret-token-123")
    assert "evil.example" not in str(err.value) and "secret-token-123" not in str(err.value)


# ─────────────────────────── MEDIA_ORIGINS ───────────────────────────

def test_parse_media_origins_normalises_exact_origins():
    assert parse_media_origins("") == frozenset()
    assert parse_media_origins(None) == frozenset()
    assert parse_media_origins(" , ,") == frozenset()
    assert parse_media_origins("HTTPS://CDN.Weespas.Example:443/ , http://media.test:8080") == frozenset(
        {"https://cdn.weespas.example", "http://media.test:8080"}
    )


@pytest.mark.parametrize("entry", [
    "*", "*.weespas.example", "https://*.weespas.example", "cdn.weespas.example",
    "https://cdn.weespas.example/images", "https://cdn.weespas.example/?x=1",
    "https://user:pw@cdn.weespas.example", "ftp://cdn.weespas.example", "data:", "https://",
    "https://cdn.weespas.example:99999", "https://[::1]", "https://cdn.weespas.example//",
])
def test_parse_media_origins_refuses_anything_that_is_not_a_bare_origin(entry):
    with pytest.raises(ValueError):
        parse_media_origins(entry)
    with pytest.raises(ValueError):
        parse_media_origins(f"{CDN}, {entry}")


def test_settings_default_to_no_media_origin_and_refuse_a_bad_list():
    assert Settings.model_fields["media_origins"].default == ""
    assert Settings(_env_file=None, database_url="sqlite://", media_origins=CDN_ORIGINS).media_origins_set == frozenset(
        {CDN, "https://media.weespas.example:8443"}
    )
    for bad in ("*", "https://cdn.weespas.example/images", "cdn.weespas.example"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, database_url="sqlite://", media_origins=bad)


# ─────────────────────────── schemas ───────────────────────────

def _shop(**over):
    return {"name": "Mama Mboga", "lat": -1.29, "lng": 36.82, "display_name": "Mama A", **over}


def test_schemas_accept_upload_paths():
    urls = ["/uploads/trade/images/a.webp", "/uploads/trade/videos/clip.mp4"]
    assert ListingCreate(title="t", price_cents=1, media_urls=urls).media_urls == urls
    assert PostCreate(body="hello", lat=0, lng=0, media_urls=urls).media_urls == urls
    assert ListingUpdate(media_urls=urls).media_urls == urls
    assert ListingUpdate(media_urls=[]).media_urls == []
    shop = ShopCreate(**_shop(avatar_url="/uploads/trade/images/logo.png", banner_url=" /uploads/trade/images/cover.jpg "))
    assert shop.avatar_url == "/uploads/trade/images/logo.png"
    assert shop.banner_url == "/uploads/trade/images/cover.jpg"
    # "no image" is still expressible.
    assert ShopCreate(**_shop()).avatar_url is None
    assert ShopCreate(**_shop(avatar_url=None, banner_url="")).banner_url == ""


@pytest.mark.parametrize("label,url", DISALLOWED, ids=[d[0] for d in DISALLOWED])
def test_schemas_refuse_disallowed_urls_in_every_media_field(label, url, monkeypatch):
    monkeypatch.setattr(settings, "media_origins", CDN_ORIGINS)  # refused even with a CDN configured
    for build in (
        lambda: ListingCreate(title="t", price_cents=1, media_urls=[url]),
        lambda: ListingCreate(title="t", price_cents=1, media_urls=["/uploads/trade/images/ok.png", url]),
        lambda: PostCreate(body="hello", lat=0, lng=0, media_urls=[url]),
        lambda: ListingUpdate(media_urls=[url]),
        lambda: ShopCreate(**_shop(avatar_url=url)),
        lambda: ShopCreate(**_shop(banner_url=url)),
    ):
        with pytest.raises(ValidationError):
            build()


def test_schemas_accept_a_configured_origin_only_while_it_is_configured(monkeypatch):
    url = f"{CDN}/shops/7/cover.webp"
    with pytest.raises(ValidationError):
        ListingCreate(title="t", price_cents=1, media_urls=[url])
    monkeypatch.setattr(settings, "media_origins", CDN_ORIGINS)
    assert ListingCreate(title="t", price_cents=1, media_urls=[url]).media_urls == [url]
    assert ShopCreate(**_shop(avatar_url=url)).avatar_url == url
    assert ListingUpdate(media_urls=["https://media.weespas.example:8443/a.mp4"]).media_urls


def test_media_urls_must_be_strings_and_the_list_is_bounded():
    for bad in ([7], [None], [["/uploads/a.png"]], [{"url": "/uploads/a.png"}], [""], ["   "]):
        with pytest.raises(ValidationError):
            ListingCreate(title="t", price_cents=1, media_urls=bad)
    ok = [f"/uploads/trade/images/{i}.webp" for i in range(MAX_MEDIA_URLS)]
    assert len(ListingCreate(title="t", price_cents=1, media_urls=ok).media_urls) == MAX_MEDIA_URLS
    with pytest.raises(ValidationError):
        ListingCreate(title="t", price_cents=1, media_urls=ok + ["/uploads/trade/images/extra.webp"])


# ─────────────────────────── HTTP routes ───────────────────────────

def _auth(sub="seller-A"):
    payload = {
        "sub": sub, "role": "user", "scope": "commerce_trade", "scopes": ["read:feed", "create:trades"],
        "exp": datetime.now(timezone.utc) + timedelta(minutes=10),
    }
    return {"Authorization": f"Bearer {jwt.encode(payload, _PRIVATE, algorithm='RS256')}"}


@pytest.fixture
def client(db_session):
    """Real-auth client (no principal override) bound to the SQLite test session."""
    app.dependency_overrides.clear()

    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _make_shop(client, **over):
    return client.post("/api/v1/shops", json=_shop(**over), headers=_auth())


def _make_listing(client, shop_id, **over):
    body = {"title": "Maize flour 2kg", "price_cents": 12000, "stock_qty": 3, **over}
    return client.post(f"/api/v1/shops/{shop_id}/listings", json=body, headers=_auth())


def _post(client, **over):
    return client.post("/api/v1/posts", json={"body": "Fresh sukuma today", "lat": -1.29, "lng": 36.82, **over}, headers=_auth())


def test_routes_store_upload_paths(client):
    shop = _make_shop(client, avatar_url="/uploads/trade/images/logo.png", banner_url="/uploads/trade/images/cover.jpg")
    assert shop.status_code == 201, shop.text
    assert shop.json()["avatar_url"] == "/uploads/trade/images/logo.png"

    media = ["/uploads/trade/images/a.webp", "/uploads/trade/videos/clip.mp4"]
    listing = _make_listing(client, shop.json()["id"], media_urls=media)
    assert listing.status_code == 201, listing.text
    assert listing.json()["media_urls"] == media

    post = _post(client, media_urls=["/uploads/trade/images/p.webp"])
    assert post.status_code == 201, post.text
    assert post.json()["media_urls"] == ["/uploads/trade/images/p.webp"]

    patched = client.patch(f"/api/v1/listings/{listing.json()['id']}",
                           json={"media_urls": ["/uploads/trade/images/b.webp"]}, headers=_auth())
    assert patched.status_code == 200, patched.text
    assert patched.json()["media_urls"] == ["/uploads/trade/images/b.webp"]


@pytest.mark.parametrize("label,url", DISALLOWED, ids=[d[0] for d in DISALLOWED])
def test_routes_refuse_disallowed_urls_and_store_nothing(client, db_session, label, url, monkeypatch):
    monkeypatch.setattr(settings, "media_origins", CDN_ORIGINS)
    shop = _make_shop(client).json()
    listing = _make_listing(client, shop["id"], media_urls=["/uploads/trade/images/original.webp"]).json()

    refusals = [
        _make_shop(client, name="Second", avatar_url=url),
        _make_shop(client, name="Third", banner_url=url),
        _make_listing(client, shop["id"], title="Hostile", media_urls=[url]),
        _make_listing(client, shop["id"], title="Mixed", media_urls=["/uploads/trade/images/ok.webp", url]),
        _post(client, media_urls=[url]),
        client.patch(f"/api/v1/listings/{listing['id']}", json={"media_urls": [url]}, headers=_auth()),
    ]
    for response in refusals:
        assert response.status_code == 422, response.text

    # Nothing was written, and the listing kept its original media.
    db_session.expire_all()
    assert db_session.query(Shop).count() == 1
    assert [l.title for l in db_session.query(Listing).all()] == ["Maize flour 2kg"]
    assert json.loads(db_session.query(Listing).one().media_urls) == ["/uploads/trade/images/original.webp"]


def test_routes_accept_a_configured_origin_and_refuse_it_when_unconfigured(client, monkeypatch):
    url = f"{CDN}/shops/7/cover.webp"
    shop = _make_shop(client).json()
    assert _make_listing(client, shop["id"], media_urls=[url]).status_code == 422  # fail-closed default

    monkeypatch.setattr(settings, "media_origins", CDN_ORIGINS)
    created = _make_listing(client, shop["id"], media_urls=[url])
    assert created.status_code == 201, created.text
    assert created.json()["media_urls"] == [url]
    assert _make_shop(client, name="CDN shop", avatar_url=url, banner_url=url).status_code == 201
    # A lookalike of the configured origin is still refused.
    assert _make_listing(client, shop["id"], media_urls=[f"{CDN}.evil.example/a.webp"]).status_code == 422


@pytest.mark.parametrize("header,value", [
    ("Host", "evil.example"),
    ("X-Forwarded-Host", "evil.example"),
    ("Origin", "https://evil.example"),
    ("Referer", "https://evil.example/"),
    ("Forwarded", "host=evil.example;proto=https"),
])
def test_the_allowed_origins_come_from_configuration_never_from_request_headers(client, header, value):
    shop = _make_shop(client).json()
    response = client.post(
        f"/api/v1/shops/{shop['id']}/listings",
        json={"title": "Hostile", "price_cents": 1, "media_urls": ["https://evil.example/pixel.png"]},
        headers={**_auth(), header: value},
    )
    assert response.status_code == 422, response.text


def test_the_error_names_the_field_and_the_rule(client):
    shop = _make_shop(client).json()
    response = _make_listing(client, shop["id"], media_urls=["/uploads/trade/images/ok.webp", "https://evil.example/x.png"])
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert any(d["loc"][-2:] == ["media_urls", 1] for d in detail), detail
    assert any("approved media origin" in d["msg"] for d in detail), detail


def test_legacy_rows_with_a_disallowed_url_are_left_as_they_are(client, db_session):
    """A URL stored before the check existed is not rewritten, dropped or hidden by the API: the
    frontend refuses to load it (placeholder), and scripts/audit_media_urls.py reports it."""
    shop = _make_shop(client).json()
    listing = _make_listing(client, shop["id"], media_urls=["/uploads/trade/images/a.webp"]).json()
    legacy = ["https://images.unsplash.com/photo-1?w=500", "/uploads/trade/images/a.webp"]
    row = db_session.query(Listing).filter(Listing.id == listing["id"]).one()
    row.media_urls = json.dumps(legacy)
    shop_row = db_session.query(Shop).filter(Shop.id == shop["id"]).one()
    shop_row.avatar_url = "https://images.unsplash.com/logo.png"
    db_session.commit()

    mine = client.get("/api/v1/shops/mine", headers=_auth())
    assert mine.status_code == 200, mine.text
    served = mine.json()["shops"][0]
    assert served["shop"]["avatar_url"] == "https://images.unsplash.com/logo.png"
    assert served["listings"][0]["media_urls"] == legacy

    # Editing an unrelated field does not require (or perform) a media rewrite…
    retitled = client.patch(f"/api/v1/listings/{listing['id']}", json={"title": "Renamed"}, headers=_auth())
    assert retitled.status_code == 200, retitled.text
    assert retitled.json()["media_urls"] == legacy
    # …but the legacy value cannot be written back through the API.
    resubmitted = client.patch(f"/api/v1/listings/{listing['id']}", json={"media_urls": legacy}, headers=_auth())
    assert resubmitted.status_code == 422
    db_session.expire_all()
    assert json.loads(db_session.query(Listing).filter(Listing.id == listing["id"]).one().media_urls) == legacy


# ─────────────────────────── legacy rows: the read-only audit ───────────────────────────

def test_audit_reports_legacy_urls_and_changes_nothing(client, db_session):
    from PE.commerce.scripts.audit_media_urls import audit, report

    shop = _make_shop(client, avatar_url="/uploads/trade/images/logo.png").json()
    fine = _make_listing(client, shop["id"], media_urls=["/uploads/trade/images/a.webp", "/uploads/trade/videos/c.mp4"]).json()
    legacy = _make_listing(client, shop["id"], title="Legacy").json()
    db_session.query(Listing).filter(Listing.id == legacy["id"]).update(
        {"media_urls": json.dumps(["https://images.unsplash.com/photo-1", "/uploads/trade/images/ok.webp",
                                   f"{CDN}/x.webp", "javascript:alert(1)"])})
    db_session.query(Shop).filter(Shop.id == shop["id"]).update({"banner_url": "//evil.example/banner.png"})
    db_session.commit()
    snapshot = lambda: (  # noqa: E731
        sorted((l.id, l.media_urls) for l in db_session.query(Listing).all()),
        sorted((s.id, s.avatar_url, s.banner_url) for s in db_session.query(Shop).all()),
    )
    before = snapshot()

    findings = audit(db_session)
    assert sorted((f.column, f.where) for f in findings) == [
        ("listings.media_urls[]", "(javascript: URL)"),
        ("listings.media_urls[]", CDN),
        ("listings.media_urls[]", "https://images.unsplash.com"),
        ("shops.banner_url", "(protocol-relative URL)"),
    ]
    assert {f.row_id for f in findings if f.column.startswith("listings")} == {legacy["id"]}
    assert fine["id"] not in {f.row_id for f in findings}
    assert CDN not in {f.where for f in audit(db_session, parse_media_origins(CDN_ORIGINS))}
    assert not db_session.new and not db_session.dirty and not db_session.deleted
    text = report(findings, list_rows=True)
    assert "nothing was changed" in text and "photo-1" not in text
    db_session.expire_all()
    assert snapshot() == before
