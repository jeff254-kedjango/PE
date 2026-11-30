"""The avatar backfill re-encodes only the formats the upload route accepts (M5.2 WS1 residual hardening).

It writes "the same format as the file on disk". The upload route trusts the DECLARED content type, so a stored
avatar can be a TIFF under a .jpg name — and Pillow 12.3.0's TIFF writer has an open HIGH advisory
(GHSA-xcvg-w56q-r89m; the fixed release needs Python >= 3.11). Such a file is reported and left byte-identical.
"""
import hashlib

from PIL import Image

from PE.weespas.scripts import backfill_avatar_downscale as B


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def query(self, *a):
        return self

    def filter(self, *a):
        return self

    def all(self):
        return self.rows

    def close(self):
        pass


def _run(monkeypatch, files: dict, dry_run: bool = False) -> dict:
    monkeypatch.setattr(B, "SessionLocal", lambda: _Rows([(name, name) for name in files]))
    monkeypatch.setattr(B, "_safe_path", lambda url: files[url])
    return B.backfill(dry_run=dry_run)


def test_only_avatar_formats_are_rewritten_and_anything_else_is_left_untouched(tmp_path, monkeypatch, capsys):
    big = (B.AVATAR_MAX_EDGE * 4, B.AVATAR_MAX_EDGE * 2)
    files = {}
    for name, fmt in (("a.jpg", "JPEG"), ("b.png", "PNG"), ("c.webp", "WEBP")):
        files[name] = tmp_path / name
        Image.new("RGB", big, (120, 30, 30)).save(files[name], fmt)
    # a TIFF and a BMP that carry an avatar's file name (the route trusts the declared type, not the bytes)
    for name, fmt in (("really-a-tiff.jpg", "TIFF"), ("really-a-bmp.png", "BMP")):
        files[name] = tmp_path / name
        Image.new("RGB", big, (30, 120, 30)).save(files[name], fmt)
    before = {n: hashlib.sha256(p.read_bytes()).hexdigest() for n, p in files.items()}

    tally = _run(monkeypatch, files)

    assert tally["resized"] == 3 and tally["unreadable"] == 2
    for name in ("a.jpg", "b.png", "c.webp"):
        with Image.open(files[name]) as img:
            assert max(img.size) <= B.AVATAR_MAX_EDGE and img.format in B.WRITABLE_FORMATS
    for name, fmt in (("really-a-tiff.jpg", "TIFF"), ("really-a-bmp.png", "BMP")):
        assert hashlib.sha256(files[name].read_bytes()).hexdigest() == before[name]      # byte-identical
        with Image.open(files[name]) as img:
            assert img.format == fmt
        assert not files[name].with_name(name + ".tmp").exists()                         # nothing was written beside it
    out = capsys.readouterr().out
    assert "really-a-tiff.jpg" in out and "is not an avatar format" in out
    assert B.WRITABLE_FORMATS == {"JPEG", "PNG", "WEBP", "AVIF"} and "TIFF" not in B.WRITABLE_FORMATS


def test_a_dry_run_reports_the_refusal_without_writing(tmp_path, monkeypatch):
    p = tmp_path / "x.jpg"
    Image.new("RGB", (B.AVATAR_MAX_EDGE * 3, B.AVATAR_MAX_EDGE * 3)).save(p, "TIFF")
    digest = hashlib.sha256(p.read_bytes()).hexdigest()
    tally = _run(monkeypatch, {"x.jpg": p}, dry_run=True)
    assert tally["unreadable"] == 1 and tally["resized"] == 0
    assert hashlib.sha256(p.read_bytes()).hexdigest() == digest
