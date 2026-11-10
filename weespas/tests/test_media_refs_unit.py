"""Database → uploaded-media references (ops/backup/media_refs.py) and the recovered application's
media checks (ops/backup/app_check.media_checks), on SQLite with a real StaticFiles mount.

The PostgreSQL / full-drill versions of the same checks run in tests/postgres/test_media_recovery.py.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import String, create_engine, text
from starlette.staticfiles import StaticFiles

from PE.ops.backup import app_check
from PE.ops.backup import media_refs as MR
from PE.weespas.core.database import Base

from .media_fixture import write_tree


@pytest.mark.parametrize("value,kind", [
    ("/uploads/images/a.jpg", "local"), ("/uploads/trade/videos/x y.mp4", "local"),
    ("/uploads/../etc/passwd", "escape"), ("/uploads/images/../../x", "escape"), ("/uploads/a\\..\\b", "escape"),
    ("/uploads/", "escape"), ("/uploads//x", "escape"),
    ("https://images.unsplash.com/p.jpg", "external"), ("HTTP://cdn.example.com/x", "external"),
    ("uploads/images/a.jpg", "unrecognised"), ("data:image/png;base64,AAAA", "unrecognised"),
    (" /uploads/a.jpg", "unrecognised"), (None, "unrecognised"),
])
def test_classification(value, kind):
    assert MR.classify(value)[0] == kind


def test_every_media_column_of_the_models_is_checked():
    """Drift guard: a model column that can hold a media URL must be in media_refs.COLUMNS."""
    import PE.weespas.main  # noqa: F401  (registers every model)
    from PE.weespas.scripts.audit_media_urls import _columns
    listed = {(c.table, c.url_col) for c in MR.COLUMNS}
    for name, _kind, _id, col in _columns():
        assert tuple(name.split(".")) in listed, name
    words = ("url", "avatar", "picture", "icon", "image", "photo", "logo", "thumbnail", "banner")
    for table in Base.metadata.sorted_tables:
        for col in table.columns:
            if isinstance(col.type, String) and any(w in col.name for w in words) \
                    and not col.name.endswith(("_id", "_hash")):
                assert (table.name, col.name) in listed or (table.name, col.name) in _NOT_MEDIA, (table.name, col.name)
    for c in MR.COLUMNS:
        assert c.table in Base.metadata.tables and c.url_col in Base.metadata.tables[c.table].columns


# Columns whose names look like media but hold something else (reviewed by hand).
_NOT_MEDIA = {("property_images", "original_filename"), ("property_images", "alt_text")}


def _tally(rows):
    t = MR.Tally()
    cols = {c.url_col + "@" + c.table: c for c in MR.COLUMNS}
    for key, rid, value, size in rows:
        t.add(cols[key], rid, value, size)
    return t


def test_check_against_root_resolves_beneath_the_root_only(tmp_path):
    root = tmp_path / "restored"
    write_tree(root, {"images/a.jpg": b"A" * 10, "videos/v.mp4": b"V" * 20})
    (tmp_path / "secret").write_bytes(b"outside")
    os.symlink(tmp_path / "secret", root / "images" / "link.jpg")       # resolves OUTSIDE the root
    os.symlink(tmp_path, root / "escape")
    inv = {"images/a.jpg": [10, hashlib.sha256(b"A" * 10).hexdigest()],
           "videos/v.mp4": [20, hashlib.sha256(b"V" * 20).hexdigest()]}
    ok = _tally([("url@property_images", "1", "/uploads/images/a.jpg", 10),
                 ("thumbnail_url@property_images", "1", "/uploads/images/a.jpg", None),
                 ("url@property_videos", "2", "/uploads/videos/v.mp4", 20),
                 ("icon_url@property_categories", "3", "https://cdn.example.com/i.png", None)])
    r = MR.check_against_root(ok, str(root), inv)
    assert r["ok"] and r["resolved"] == 2 and r["sha256_checked"] == 2 and r["external"] == 1 and r["references"] == 4
    for bad, field in ((("url@property_images", "9", "/uploads/images/missing.jpg", None), "missing"),
                       (("url@property_images", "9", "/uploads/images/link.jpg", None), "missing"),
                       (("url@property_images", "9", "/uploads/escape/secret", None), "missing"),
                       (("url@property_images", "9", "/uploads/../secret", None), "path_escapes"),
                       (("url@property_images", "9", "/uploads/images/a.jpg", 11), "size_mismatch")):
        r = MR.check_against_root(_tally([bad]), str(root), inv)
        assert not r["ok"] and r[field] == 1, (bad, r)
    (root / "videos" / "v.mp4").write_bytes(b"W" * 20)                  # same size, other bytes
    r = MR.check_against_root(_tally([("url@property_videos", "2", "/uploads/videos/v.mp4", 20)]), str(root), inv)
    assert not r["ok"] and r["sha256_mismatch"] == 1


def test_backup_time_reference_check_against_the_inventory():
    t = _tally([("url@property_images", "1", "/uploads/images/a.jpg", 10),
                ("avatar@users", "u", "/uploads/avatars/u.png", None),
                ("icon_url@property_categories", "c", "https://x.example/i.png", None)])
    inv = {"images/a.jpg": (10, "0" * 64), "avatars/u.png": (5, "0" * 64), "trade/images/t.webp": (1, "0" * 64)}
    r = MR.against_inventory(t, inv)
    assert (r["missing"], r["size_mismatch"], r["external"], r["unreferenced_archive_files"]) == (0, 0, 1, 1)
    r = MR.against_inventory(t, {"images/a.jpg": (9, "0" * 64)})
    assert r["missing"] == 1 and r["size_mismatch"] == 1


@pytest.fixture
def sqlite_db(tmp_path):
    import PE.weespas.main  # noqa: F401
    eng = create_engine(f"sqlite:///{tmp_path / 'r.sqlite3'}")
    Base.metadata.create_all(eng, tables=[Base.metadata.tables[t] for t in
                                          ("property_categories", "agents", "properties", "property_images",
                                           "property_videos", "users")])
    with eng.begin() as c:
        c.execute(text("INSERT INTO property_categories (id, name, slug, icon_url) VALUES ('c', 'C', 'c', "
                       "'https://cdn.example.com/i.png')"))
        c.execute(text("INSERT INTO properties (id, title, price, listing_type, category_id, verification_status) "
                       "VALUES ('p', 't', 1, 'RENT', 'c', 'pending')"))
        c.execute(text("INSERT INTO property_images (id, property_id, url, thumbnail_url, file_size) VALUES "
                       "('i1', 'p', '/uploads/images/a.jpg', '/uploads/images/a.webp', 7)"))
        c.execute(text("INSERT INTO property_videos (id, property_id, url, file_size) VALUES "
                       "('v1', 'p', '/uploads/videos/v.mp4', 9)"))
        c.execute(text("INSERT INTO agents (id, agent_name, agent_phone_number, agent_profile_picture) VALUES "
                       "('a1', 'A', '1', '/uploads/avatars/a1.png')"))
    yield eng
    eng.dispose()


def _app(root: Path) -> FastAPI:
    app = FastAPI()
    app.mount("/uploads", StaticFiles(directory=str(root)), name="uploads")
    return app


def _media_root(tmp_path) -> tuple[Path, dict]:
    files = {"images/a.jpg": b"jpegjpg", "images/a.webp": b"webpw", "videos/v.mp4": b"mp4mp4mp4",
             "avatars/a1.png": b"png", "trade/images/t.webp": b"t"}
    root = tmp_path / "restored"
    write_tree(root, files)
    return root, {p: [len(b), hashlib.sha256(b).hexdigest()] for p, b in files.items()}


def test_media_checks_pass_on_a_complete_restored_root(tmp_path, sqlite_db):
    root, inv = _media_root(tmp_path)
    app = _app(root)
    with TestClient(app) as c, sqlite_db.connect() as conn:
        r = app_check.media_checks(app, conn, c, str(root), inv, schema=None)
    assert r["ok"], r
    assert r["mount_is_restored_root"] and r["missing"] == 0 and r["path_escapes"] == 0
    assert r["local_files_referenced"] == 4 and r["sha256_checked"] == 4 and r["external"] == 1
    assert r["served_files_checked"] == 4 and r["missing_file_status"] == 404 and r["traversal_status"] != 200
    assert set(r["by_domain"]) == {"property_images", "property_videos", "avatars", "category_icons"}
    assert "trade/images" in r["unreferenced_domains"]


def test_media_checks_fail_on_a_missing_or_escaping_reference_or_a_wrong_mount(tmp_path, sqlite_db):
    root, inv = _media_root(tmp_path)
    (root / "videos" / "v.mp4").unlink()
    app = _app(root)
    with TestClient(app) as c, sqlite_db.connect() as conn:
        r = app_check.media_checks(app, conn, c, str(root), inv, schema=None)
    assert not r["ok"] and r["missing"] == 1 and r["by_domain"]["property_videos"]["missing"] == 1

    root2, inv2 = _media_root(tmp_path / "second")
    with sqlite_db.begin() as conn:
        conn.execute(text("UPDATE agents SET agent_profile_picture = '/uploads/../../etc/passwd'"))
    app = _app(root2)
    with TestClient(app) as c, sqlite_db.connect() as conn:
        r = app_check.media_checks(app, conn, c, str(root2), inv2, schema=None)
    assert not r["ok"] and r["path_escapes"] == 1

    other = tmp_path / "original-uploads"
    write_tree(other, {"images/a.jpg": b"jpegjpg"})
    app = _app(other)                                                   # serves the WRONG directory
    with TestClient(app) as c, sqlite_db.connect() as conn:
        r = app_check.media_checks(app, conn, c, str(root2), inv2, schema=None)
    assert not r["ok"] and not r["mount_is_restored_root"]
