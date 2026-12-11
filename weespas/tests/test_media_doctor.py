"""scripts/media_doctor.py — the read-only media continuity check.

Everything here is a TEST FIXTURE in a temporary directory / temporary SQLite file. No application
media or application database is read or changed.
"""
import json
import sqlite3

import pytest

from PE.weespas.core.config import settings
from PE.weespas.scripts import media_doctor


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.delenv("PRIVATE_DOCUMENT_DIR", raising=False)
    monkeypatch.delenv("COMMERCE_CHECK_DATABASE_URL", raising=False)
    monkeypatch.setattr(settings, "upload_dir", None)
    monkeypatch.setattr(settings, "private_document_dir", None)
    media = tmp_path / "media"
    for sub in ("images", "videos", "avatars", "trade/images", "trade/videos"):
        (media / sub).mkdir(parents=True)
    monkeypatch.setenv("UPLOAD_DIR", str(media))
    return media


def _database(tmp_path, rows):
    path = tmp_path / "fixture.db"
    con = sqlite3.connect(path)
    con.execute("create table property_images (id integer primary key, url text, thumbnail_url text, file_size integer)")
    con.executemany("insert into property_images (url, thumbnail_url, file_size) values (?, ?, ?)", rows)
    con.commit()
    con.close()
    return f"sqlite:///{path}"


def test_report_flags_an_empty_root(root):
    out, code = media_doctor.report(None, use_database=False)
    assert code == 1 and not out["ok"]
    assert any("holds no files" in f for f in out["findings"])


def test_report_counts_resolved_and_missing_references(root, tmp_path):
    (root / "images" / "present.webp").write_bytes(b"fixture")
    url = _database(tmp_path, [("/uploads/images/present.webp", None, 7),
                               ("/uploads/images/absent.webp", None, None),
                               ("https://images.example/remote.jpg", None, None)])
    result = media_doctor.reference_check("weespas", url, str(root))
    assert result["local_files_referenced"] == 2
    assert result["resolved"] == 1 and result["missing"] == 1 and result["external"] == 1


def test_reference_check_does_not_change_the_database(root, tmp_path):
    url = _database(tmp_path, [("/uploads/images/absent.webp", None, None)])
    before = (tmp_path / "fixture.db").read_bytes()
    media_doctor.reference_check("weespas", url, str(root))
    assert (tmp_path / "fixture.db").read_bytes() == before


def test_unreachable_database_is_incomplete_and_never_prints_the_url(root, monkeypatch, capsys):
    (root / "images" / "a.webp").write_bytes(b"fixture")
    secret = "postgresql://someone:hunter2-secret@127.0.0.1:1/nowhere"
    monkeypatch.setattr(settings, "database_url", secret)
    code = media_doctor.main(["report"])
    printed = capsys.readouterr().out
    assert code == 2
    assert "hunter2-secret" not in printed and "someone:" not in printed
    assert "could not be read" in printed


def test_inventory_and_compare(root, tmp_path):
    (root / "images" / "a.webp").write_bytes(b"one")
    (root / "videos" / "b.mp4").write_bytes(b"two-two")
    before = media_doctor.inventory(str(root))
    assert before["file_count"] == 2 and before["total_bytes"] == 10
    assert before["by_type"] == {".mp4": 1, ".webp": 1}
    assert before["files"]["images/a.webp"][0] == 3 and len(before["files"]["images/a.webp"][1]) == 64

    same = media_doctor.compare(before, media_doctor.inventory(str(root)))
    assert same["ok"] and same["identical"] == 2

    (root / "videos" / "b.mp4").write_bytes(b"changed")       # same size, different bytes
    (root / "images" / "a.webp").unlink()
    different = media_doctor.compare(before, media_doctor.inventory(str(root)))
    assert not different["ok"]
    assert different["missing_in_after"] == 1 and different["changed"] == 1


def test_inventory_never_overwrites_an_existing_manifest(root, tmp_path, capsys):
    out = tmp_path / "manifest.json"
    out.write_text("keep me")
    assert media_doctor.main(["inventory", "--root", str(root), "--out", str(out)]) == 2
    assert out.read_text() == "keep me"
    capsys.readouterr()


def test_inventory_leaves_the_tree_untouched(root):
    (root / "avatars" / "c.jpg").write_bytes(b"fixture")
    listing = sorted(p.as_posix() for p in root.rglob("*"))
    media_doctor.inventory(str(root))
    assert sorted(p.as_posix() for p in root.rglob("*")) == listing
