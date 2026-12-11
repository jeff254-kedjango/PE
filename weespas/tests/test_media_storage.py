"""Media continuity: where media is read from, and how it is delivered.

Every stored media reference is ``/uploads/<...>``; the file behind it is ``<media root>/<...>``.
These tests pin the things whose failure shows up only as "the images are gone":

  * the media root does not depend on the working directory of the process, nor on any particular
    user's home directory;
  * ``UPLOAD_DIR`` / ``PRIVATE_DOCUMENT_DIR`` are honoured (absolute and relative);
  * a reference maps to a file UNDER the root whatever the root directory is called (the delete
    paths used ``root.parent / url``, which is only right when the root is literally ``uploads``);
  * a reference cannot name a file outside the root;
  * the ``/uploads`` mount answers byte-range requests the way a ``<video>`` element needs
    (206, Content-Range, Accept-Ranges, 416), with the right content types;
  * a reference whose file is missing is a 404 that is LOGGED, and an empty or foreign media
    root is reported at start-up — never silently replaced by something else.

ALL BYTES HERE ARE TEST FIXTURES written to temporary directories (or to a uniquely named
``_fixture-…`` subdirectory that is removed afterwards). None of it is application media, and
nothing in this file restores, moves or deletes application media.
"""
import logging
import os
import uuid
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from PE.weespas.core import media_storage

# A fixture "video": not decodable, only long enough to slice. Delivery, not decoding, is under test.
_FIXTURE_VIDEO = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 16
_FIXTURE_JPEG = b"\xff\xd8\xff\xe0" + b"FIXTURE-NOT-A-REAL-PHOTO" + b"\xff\xd9"


@pytest.fixture
def clean_env(monkeypatch):
    monkeypatch.delenv("UPLOAD_DIR", raising=False)
    monkeypatch.delenv("PRIVATE_DOCUMENT_DIR", raising=False)
    from PE.weespas.core.config import settings
    monkeypatch.setattr(settings, "upload_dir", None)
    monkeypatch.setattr(settings, "private_document_dir", None)
    return monkeypatch


class TestMediaRoot:
    def test_default_root_is_the_package_uploads_directory_whatever_the_cwd(self, clean_env, tmp_path):
        package = Path(media_storage.__file__).resolve().parent.parent
        before = media_storage.upload_root()
        clean_env.chdir(tmp_path)
        assert media_storage.upload_root() == before == package / "uploads"
        assert media_storage.upload_root().is_absolute()
        # and nothing was created in the working directory as a side effect
        assert not (tmp_path / "uploads").exists()

    def test_default_private_root_is_not_inside_the_served_root(self, clean_env):
        private, public = media_storage.private_document_root(), media_storage.upload_root()
        assert private.is_absolute()
        assert public not in (private, *private.parents)

    def test_absolute_env_value_is_used_as_given(self, clean_env, tmp_path):
        clean_env.setenv("UPLOAD_DIR", str(tmp_path / "shared-media"))
        clean_env.setenv("PRIVATE_DOCUMENT_DIR", str(tmp_path / "private"))
        assert media_storage.upload_root() == tmp_path / "shared-media"
        assert media_storage.private_document_root() == tmp_path / "private"
        assert media_storage.upload_root_source() == "UPLOAD_DIR"

    def test_relative_env_value_is_made_absolute_from_the_cwd(self, clean_env, tmp_path):
        clean_env.chdir(tmp_path)
        clean_env.setenv("UPLOAD_DIR", "media")
        assert media_storage.upload_root() == Path(os.path.abspath("media"))
        assert media_storage.upload_root().is_absolute()

    def test_value_from_the_settings_file_is_used_when_the_environment_has_none(self, clean_env, tmp_path):
        """weespas/.env reaches the application through the settings, not through os.environ."""
        from PE.weespas.core.config import settings
        clean_env.setattr(settings, "upload_dir", str(tmp_path / "from-dotenv"))
        assert media_storage.upload_root() == tmp_path / "from-dotenv"
        clean_env.setenv("UPLOAD_DIR", str(tmp_path / "from-environment"))
        assert media_storage.upload_root() == tmp_path / "from-environment"

    def test_settings_accept_the_storage_names_in_an_env_file(self, tmp_path):
        """Regression: a UPLOAD_DIR line in weespas/.env was an 'extra input' and stopped start-up."""
        from PE.weespas.core.config import Settings
        env = tmp_path / ".env"
        env.write_text("UPLOAD_DIR=/srv/weespas-media\nPRIVATE_DOCUMENT_DIR=/srv/weespas-private\n")
        loaded = Settings(_env_file=str(env))
        assert loaded.upload_dir == "/srv/weespas-media"
        assert loaded.private_document_dir == "/srv/weespas-private"

    def test_blank_env_value_falls_back_to_the_default(self, clean_env):
        default = media_storage.upload_root()
        clean_env.setenv("UPLOAD_DIR", "   ")
        assert media_storage.upload_root() == default

    def test_no_source_file_names_a_home_directory_as_a_media_location(self):
        """The application must not depend on any one person's home directory."""
        package = Path(media_storage.__file__).resolve().parent.parent
        offenders = []
        for path in package.rglob("*.py"):
            if "tests" in path.parts or ".venv" in path.parts:
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                code = line.split("#", 1)[0]
                if "/home/" in code and ("upload" in code.lower() or "media" in code.lower()):
                    offenders.append(f"{path.relative_to(package)}:{n}: {line.strip()}")
        assert offenders == []

    def test_ensure_upload_tree_creates_every_subdirectory_the_endpoints_write_to(self, clean_env, tmp_path):
        clean_env.setenv("UPLOAD_DIR", str(tmp_path / "m"))
        root = media_storage.ensure_upload_tree()
        assert root == tmp_path / "m"
        for sub in media_storage.SUBDIRECTORIES:
            assert (root / sub).is_dir()


class TestReferenceToFile:
    @pytest.mark.parametrize("reference, relative", [
        ("/uploads/images/a.webp", "images/a.webp"),
        ("/uploads/videos/b.mp4", "videos/b.mp4"),
        ("/uploads/avatars/c.jpg", "avatars/c.jpg"),
        ("/uploads/trade/videos/d.webm", "trade/videos/d.webm"),
        ("/uploads/images/a.webp?v=3", "images/a.webp"),
    ])
    def test_reference_maps_under_the_root(self, tmp_path, reference, relative):
        assert media_storage.path_for_reference(reference, tmp_path) == tmp_path / relative

    def test_root_need_not_be_called_uploads(self, tmp_path):
        """Regression: deletion built the path as ``root.parent / url`` — with a media root of
        ``/srv/weespas-media`` that pointed at ``/srv/uploads/...``, a file that does not exist
        (so the stored file was never removed) or, worse, an unrelated one."""
        root = tmp_path / "weespas-media"
        (root / "images").mkdir(parents=True)
        (root / "images" / "a.webp").write_bytes(b"fixture")
        found = media_storage.path_for_reference("/uploads/images/a.webp", root)
        assert found == root / "images" / "a.webp" and found.is_file()

    @pytest.mark.parametrize("reference", [
        None, "", "images/a.webp", "https://images.example/a.jpg", "/uploads/", "/uploads",
        "/uploads/../secrets.txt", "/uploads/images/../../etc/passwd", "/uploads/./a.webp",
        "/uploads/images/..\\..\\x", "/private_documents/plan.pdf", "/uploadsx/images/a.webp",
    ])
    def test_non_local_or_escaping_references_map_to_nothing(self, tmp_path, reference):
        assert media_storage.path_for_reference(reference, tmp_path) is None

    def test_a_symlink_leaving_the_root_is_refused(self, tmp_path):
        root = tmp_path / "root"
        (root / "images").mkdir(parents=True)
        outside = tmp_path / "outside.txt"
        outside.write_text("not media")
        (root / "images" / "link.webp").symlink_to(outside)
        assert media_storage.path_for_reference("/uploads/images/link.webp", root) is None


class TestStorageReport:
    def test_counts_files_by_subdirectory(self, clean_env, tmp_path):
        clean_env.setenv("UPLOAD_DIR", str(tmp_path))
        media_storage.ensure_upload_tree()
        (tmp_path / "images" / "a.webp").write_bytes(b"fixture")
        (tmp_path / "trade" / "videos" / "b.mp4").write_bytes(b"fixture")
        report = media_storage.describe_storage()
        assert report["upload_root"] == str(tmp_path)
        assert report["files"] == 2
        assert report["files_by_subdirectory"]["images"] == 1
        assert report["files_by_subdirectory"]["trade/videos"] == 1
        assert report["files_by_subdirectory"]["avatars"] == 0

    def test_empty_root_is_logged_as_a_warning_at_start_up(self, clean_env, tmp_path, caplog):
        clean_env.setenv("UPLOAD_DIR", str(tmp_path))
        with caplog.at_level(logging.INFO):
            media_storage.log_storage(logging.getLogger("test.media"))
        text = caplog.text
        assert "media.storage root=" in text
        assert "media.storage.empty" in text

    def test_root_in_another_users_home_is_reported(self, clean_env, tmp_path):
        home = tmp_path / "home"
        (home / "me").mkdir(parents=True)
        (home / "someone-else" / "uploads").mkdir(parents=True)
        clean_env.setenv("HOME", str(home / "me"))
        clean_env.setenv("UPLOAD_DIR", str(home / "someone-else" / "uploads"))
        warnings = media_storage.describe_storage()["warnings"]
        assert any("another user's home directory" in w and "someone-else" in w for w in warnings)

    def test_root_in_own_home_or_outside_any_home_is_not_reported(self, clean_env, tmp_path):
        home = tmp_path / "home"
        (home / "me" / "uploads").mkdir(parents=True)
        (tmp_path / "srv" / "media").mkdir(parents=True)
        clean_env.setenv("HOME", str(home / "me"))
        for root in (home / "me" / "uploads", tmp_path / "srv" / "media"):
            clean_env.setenv("UPLOAD_DIR", str(root))
            assert not any("another user's home" in w for w in media_storage.describe_storage()["warnings"])

    def test_media_left_in_the_working_directory_is_reported_not_served_silently(self, clean_env, tmp_path):
        (tmp_path / "cwd" / "uploads" / "images").mkdir(parents=True)
        (tmp_path / "cwd" / "uploads" / "images" / "a.webp").write_bytes(b"fixture")
        clean_env.chdir(tmp_path / "cwd")
        clean_env.setenv("UPLOAD_DIR", str(tmp_path / "elsewhere"))
        warnings = media_storage.describe_storage()["warnings"]
        assert any("not served" in w for w in warnings)


@pytest.fixture
def mount(tmp_path):
    """A MediaFiles mount (the class main.py mounts at /uploads) over a temporary fixture root."""
    for sub in media_storage.SUBDIRECTORIES:
        (tmp_path / sub).mkdir(parents=True)
    (tmp_path / "videos" / "fixture.mp4").write_bytes(_FIXTURE_VIDEO)
    (tmp_path / "trade" / "videos" / "fixture.webm").write_bytes(_FIXTURE_VIDEO)
    (tmp_path / "images" / "fixture.jpg").write_bytes(_FIXTURE_JPEG)
    app = Starlette(routes=[Mount("/uploads", app=media_storage.MediaFiles(directory=str(tmp_path)))])
    return TestClient(app)


class TestDelivery:
    def test_whole_file_declares_type_length_and_range_support(self, mount):
        r = mount.get("/uploads/videos/fixture.mp4")
        assert r.status_code == 200
        assert r.headers["content-type"] == "video/mp4"
        assert r.headers["accept-ranges"] == "bytes"
        assert int(r.headers["content-length"]) == len(_FIXTURE_VIDEO)
        assert r.content == _FIXTURE_VIDEO

    def test_webm_and_jpeg_content_types(self, mount):
        assert mount.get("/uploads/trade/videos/fixture.webm").headers["content-type"] == "video/webm"
        assert mount.get("/uploads/images/fixture.jpg").headers["content-type"] == "image/jpeg"

    def test_first_range_request_is_partial_content(self, mount):
        """What a <video> element sends first: ``Range: bytes=0-``."""
        r = mount.get("/uploads/videos/fixture.mp4", headers={"Range": "bytes=0-"})
        size = len(_FIXTURE_VIDEO)
        assert r.status_code == 206
        assert r.headers["content-range"] == f"bytes 0-{size - 1}/{size}"
        assert r.headers["content-type"] == "video/mp4"
        assert r.content == _FIXTURE_VIDEO

    def test_seek_range_returns_exactly_the_requested_bytes(self, mount):
        r = mount.get("/uploads/videos/fixture.mp4", headers={"Range": "bytes=1000-1999"})
        assert r.status_code == 206
        assert r.headers["content-range"] == f"bytes 1000-1999/{len(_FIXTURE_VIDEO)}"
        assert int(r.headers["content-length"]) == 1000
        assert r.content == _FIXTURE_VIDEO[1000:2000]

    def test_suffix_range(self, mount):
        r = mount.get("/uploads/videos/fixture.mp4", headers={"Range": "bytes=-100"})
        assert r.status_code == 206
        assert r.content == _FIXTURE_VIDEO[-100:]

    def test_range_past_the_end_is_416_with_the_size(self, mount):
        size = len(_FIXTURE_VIDEO)
        r = mount.get("/uploads/videos/fixture.mp4", headers={"Range": f"bytes={size + 10}-"})
        assert r.status_code == 416
        assert r.headers["content-range"] == f"bytes */{size}"

    def test_head_reports_length_without_a_body(self, mount):
        r = mount.head("/uploads/videos/fixture.mp4")
        assert r.status_code == 200
        assert int(r.headers["content-length"]) == len(_FIXTURE_VIDEO)
        assert r.content == b""

    def test_missing_file_is_404_and_logged_once(self, mount, caplog):
        with caplog.at_level(logging.WARNING, logger=media_storage.__name__):
            assert mount.get("/uploads/images/gone.webp").status_code == 404
            assert mount.get("/uploads/images/gone.webp").status_code == 404
        hits = [r for r in caplog.records if "media.file_missing" in r.getMessage()]
        assert len(hits) == 1
        assert "reference=/uploads/images/gone.webp" in hits[0].getMessage()

    def test_traversal_out_of_the_root_is_not_served(self, mount, tmp_path):
        (tmp_path.parent / "outside.txt").write_text("not media")
        assert mount.get("/uploads/../outside.txt").status_code == 404
        assert mount.get("/uploads/%2e%2e/outside.txt").status_code == 404

    def test_directories_are_not_listed(self, mount):
        assert mount.get("/uploads/images/").status_code == 404
        assert mount.get("/uploads/").status_code == 404


class TestApplicationMount:
    """The real application: /uploads is a MediaFiles mount over the resolved media root, private
    documents are not under it, and a real request through the app gets byte ranges."""

    def _mount(self):
        from PE.weespas.main import app
        for route in app.routes:
            if getattr(route, "path", None) == "/uploads":
                return app, route.app
        raise AssertionError("the application has no /uploads mount")

    def test_mount_is_the_logging_mount_over_an_absolute_root(self):
        _, files = self._mount()
        assert isinstance(files, media_storage.MediaFiles)
        assert Path(files.directory).is_absolute()

    def test_private_documents_are_not_reachable_through_the_mount(self):
        _, files = self._mount()
        served = Path(files.directory).resolve()
        private = media_storage.private_document_root().resolve()
        assert served not in (private, *private.parents)

    def test_range_request_through_the_real_application(self):
        app, files = self._mount()
        sub = f"_fixture-{uuid.uuid4().hex[:8]}"
        directory = Path(files.directory) / sub
        directory.mkdir(parents=True)
        try:
            (directory / "fixture.mp4").write_bytes(_FIXTURE_VIDEO)
            r = TestClient(app).get(f"/uploads/{sub}/fixture.mp4", headers={"Range": "bytes=10-19"})
            assert r.status_code == 206
            assert r.headers["content-range"] == f"bytes 10-19/{len(_FIXTURE_VIDEO)}"
            assert r.headers["content-type"] == "video/mp4"
            assert r.content == _FIXTURE_VIDEO[10:20]
        finally:
            (directory / "fixture.mp4").unlink(missing_ok=True)
            directory.rmdir()
