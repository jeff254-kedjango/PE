"""Cross-set reference check of the COMMERCE database against a restored Weespas media root
(ops/backup/media_refs.py COMMERCE_COLUMNS + `python -m PE.ops.backup.media_refs check`).

Commerce is a separate database with its own backup set; its listings.media_urls (JSON array),
shops.avatar_url and shops.banner_url point into the Weespas media root (/uploads/trade/...). The
check runs here on SQLite tables with the same columns; a drift guard parses commerce's model source
(it has its own virtualenv, so it is not imported) and fails if a media column appears that is not
listed.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from PE.ops.backup import media_refs as MR

from .media_fixture import write_tree

COMMERCE = Path(__file__).resolve().parents[2] / "commerce"


def _model_columns(path: Path) -> dict[str, set[str]]:
    """{table: {column names}} from SQLAlchemy declarative classes in a model file (static)."""
    out: dict[str, set[str]] = {}
    for node in ast.walk(ast.parse(path.read_text())):
        if not isinstance(node, ast.ClassDef):
            continue
        table, cols = None, set()
        for st in node.body:
            if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                name = st.targets[0].id
                if name == "__tablename__" and isinstance(st.value, ast.Constant):
                    table = st.value.value
                elif isinstance(st.value, ast.Call) and getattr(st.value.func, "id", "") == "Column":
                    cols.add(name)
        if table:
            out[table] = cols
    return out


def test_every_commerce_media_column_is_checked():
    models = {}
    for f in (COMMERCE / "models").glob("*.py"):
        models.update(_model_columns(f))
    listed = {(c.table, c.url_col) for c in MR.COMMERCE_COLUMNS}
    for table, col in listed:
        assert col in models.get(table, set()), (table, col)               # the columns really exist
    words = ("url", "avatar", "banner", "image", "photo", "logo", "thumbnail", "media", "picture")
    for table, cols in models.items():
        for col in cols:
            if any(w in col for w in words) and not col.endswith(("_id", "_hash")):
                assert (table, col) in listed or (table, col) in _NOT_MEDIA, (table, col)


_NOT_MEDIA: set = set()


@pytest.fixture
def commerce_db(tmp_path):
    url = f"sqlite:///{tmp_path / 'commerce.sqlite3'}"
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE listings (id TEXT PRIMARY KEY, media_urls TEXT)"))
        c.execute(text("CREATE TABLE shops (id TEXT PRIMARY KEY, avatar_url TEXT, banner_url TEXT, hero_media TEXT)"))
        c.execute(text("INSERT INTO listings VALUES ('l1', :m)"),
                  {"m": json.dumps(["/uploads/trade/images/a.webp", "/uploads/trade/videos/v one.mp4",
                                    "https://cdn.example.com/x.jpg"])})
        c.execute(text("INSERT INTO listings VALUES ('l2', NULL)"))
        c.execute(text("INSERT INTO shops VALUES ('s1', '/uploads/trade/images/logo.png', NULL, NULL)"))
        c.execute(text("INSERT INTO shops VALUES ('s2', 'https://cdn.example.com/s.png', "
                       "'/uploads/trade/images/banner.jpg', :h)"),
                  {"h": json.dumps([{"kind": "image", "url": "/uploads/trade/images/hero.webp", "alt": "Front"},
                                    {"kind": "video", "url": "/uploads/trade/videos/hero.mp4", "alt": None},
                                    {"kind": "image", "url": "https://cdn.example.com/h.jpg"}])})
    yield url, eng
    eng.dispose()


def _root(tmp_path) -> tuple[Path, dict]:
    files = {"trade/images/a.webp": b"webp", "trade/videos/v one.mp4": b"mp4" * 10,
             "trade/images/logo.png": b"png", "trade/images/banner.jpg": b"jpg",
             "trade/images/hero.webp": b"hero", "trade/videos/hero.mp4": b"mp4hero"}
    root = tmp_path / "restored" / "uploads"
    write_tree(root, files)
    return root, {p: [len(b), hashlib.sha256(b).hexdigest()] for p, b in files.items()}


def _check(url, eng, root, inv=None):
    with eng.connect() as c:
        tally = MR.collect(lambda col: c.execute(text(MR.select_sql(col, None))), {"listings", "shops"},
                           MR.COMMERCE_COLUMNS)
    return MR.check_against_root(tally, str(root), inv)


def test_all_commerce_references_resolve_and_external_urls_are_not_local(tmp_path, commerce_db):
    url, eng = commerce_db
    root, inv = _root(tmp_path)
    r = _check(url, eng, root, inv)
    assert r["ok"], r
    assert r["local_files_referenced"] == 6 and r["resolved"] == 6 and r["sha256_checked"] == 6
    assert r["external"] == 3 and r["missing"] == 0 and r["path_escapes"] == 0 and r["malformed"] == 0
    assert set(r["by_domain"]) == {"commerce_listing_media", "commerce_shop_avatars", "commerce_shop_banners",
                                   "commerce_shop_hero"}
    assert r["by_domain"]["commerce_shop_hero"]["references"] == 3
    assert r["by_domain"]["commerce_shop_hero"]["local"] == 2
    assert r["by_domain"]["commerce_listing_media"]["references"] == 3


@pytest.mark.parametrize("bad,field", [
    ('["/uploads/trade/images/gone.webp"]', "missing"),
    ('["/uploads/../../etc/passwd"]', "path_escapes"),
    ('["/uploads/trade\\\\..\\\\x"]', "path_escapes"),
    ("not json", "malformed"),
    ('{"url": "/uploads/trade/images/a.webp"}', "malformed"),
])
def test_missing_escaping_and_malformed_listing_media_fail(tmp_path, commerce_db, bad, field):
    url, eng = commerce_db
    with eng.begin() as c:
        c.execute(text("INSERT INTO listings VALUES ('bad', :m)"), {"m": bad})
    root, inv = _root(tmp_path)
    r = _check(url, eng, root, inv)
    assert not r["ok"] and r[field] == 1, r


def test_a_shop_image_symlinked_outside_the_root_is_not_resolved(tmp_path, commerce_db):
    url, eng = commerce_db
    root, inv = _root(tmp_path)
    (root / "trade/images/logo.png").unlink()
    (tmp_path / "outside.png").write_bytes(b"png")
    os.symlink(tmp_path / "outside.png", root / "trade/images/logo.png")
    r = _check(url, eng, root, None)
    assert not r["ok"] and r["missing"] == 1 and r["by_domain"]["commerce_shop_avatars"]["missing"] == 1


def test_the_cli_checks_a_restored_commerce_database(tmp_path, commerce_db):
    url, _eng = commerce_db
    root, inv = _root(tmp_path)
    invf = tmp_path / "inv.json"
    invf.write_text(json.dumps(inv))
    env = {**os.environ, "COMMERCE_CHECK_DATABASE_URL": url}
    argv = [sys.executable, "-m", "PE.ops.backup.media_refs", "check", "--service", "commerce",
            "--media-root", str(root), "--inventory", str(invf)]
    r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=120)
    out = json.loads(r.stdout.splitlines()[-1])
    assert r.returncode == 0 and out["ok"] and out["resolved"] == 6 and out["tables_missing"] == []
    (root / "trade/images/a.webp").unlink()
    r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 1 and json.loads(r.stdout.splitlines()[-1])["missing"] == 1
    env.pop("COMMERCE_CHECK_DATABASE_URL")
    r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 2 and "not set" in r.stdout


def test_the_weespas_columns_are_unchanged_and_separate():
    assert {c.table for c in MR.COLUMNS}.isdisjoint({c.table for c in MR.COMMERCE_COLUMNS})
    assert all(c.kind == "url" for c in MR.COLUMNS)
    assert MR.SERVICE_COLUMNS["weespas"] is MR.COLUMNS


@pytest.mark.parametrize("value", ["not json", json.dumps({"url": "/uploads/x"}), json.dumps(["/uploads/trade/images/a.webp"])])
def test_a_malformed_hero_media_value_is_a_finding_not_a_silent_skip(tmp_path, commerce_db, value):
    url, eng = commerce_db
    with eng.begin() as c:
        c.execute(text("UPDATE shops SET hero_media = :h WHERE id = 's2'"), {"h": value})
    root, _ = _root(tmp_path)
    r = _check(url, eng, root)
    assert r["by_domain"]["commerce_shop_hero"]["malformed"] == 1
    assert any("not a JSON array of media objects" in f for f in r["findings"])
