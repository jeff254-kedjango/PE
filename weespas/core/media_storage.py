"""Where Weespas media lives on disk — one definition, used by everything that writes, serves or deletes it.

What is stored and how it is found
----------------------------------
A media reference in the database is an origin-relative URL path: ``/uploads/images/<name>``,
``/uploads/videos/<name>``, ``/uploads/avatars/<name>``, ``/uploads/trade/{images,videos}/<name>``
(property photographs and videos, profile pictures, shop / listing / advertisement media). It never
holds a host, a home directory or a filesystem path. The file behind it is ``<media root>/<the part
after /uploads/>``, and ``main.py`` serves the media root at ``/uploads``. So whether existing media
is displayed depends on exactly one thing outside the database: that the media root this process
resolves is the directory that holds the files.

The media root
--------------
* ``UPLOAD_DIR`` set (process environment first, else ``weespas/.env``) -> that directory (a
  relative value is taken from the working directory, as it always was; it is made absolute once,
  here).
* ``UPLOAD_DIR`` unset -> ``<this package>/uploads`` — the directory the development launchers
  have always used (``dev/weespas-backend.sh`` starts the API from the package directory).

Before this module the unset default was the bare relative path ``uploads``: every process took it
from ITS OWN working directory. The API, the Celery workers and any script started from another
directory then read and wrote different directories, each silently created empty — and an empty
media root answers 404 for every stored reference without a word in the log. The default is now
the same directory whatever the working directory is, the root in use is logged at start-up with
what it holds, and a reference whose file is missing is logged when it is asked for.

Private property documents (floor plans, …) are NOT under the media root: they live in
``PRIVATE_DOCUMENT_DIR`` (default ``<this package>/private_documents``), are never served by the
``/uploads`` mount, and are released only by the authorised endpoint
(``services/property_document_service.py``). This module only says where that directory is.

Nothing here moves, copies, renames or deletes a file.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

logger = logging.getLogger(__name__)

ENV_UPLOAD_DIR = "UPLOAD_DIR"
ENV_PRIVATE_DOCUMENT_DIR = "PRIVATE_DOCUMENT_DIR"
#: The URL prefix of every local media reference, and the path the media root is served at.
URL_PREFIX = "/uploads/"
#: The subdirectories the upload endpoints write to (relative to the media root).
SUBDIRECTORIES = ("images", "videos", "avatars", "trade/images", "trade/videos")

_PACKAGE_DIR = Path(__file__).resolve().parent.parent


def _from_settings(name: str) -> str:
    """The value weespas/.env gives ``name`` (core/config.py declares both names so that the
    settings loader accepts them). Empty when the settings cannot be loaded — a script that only
    needs to know where the media is must not require the whole application configuration."""
    try:
        from PE.weespas.core.config import settings
    except Exception:  # noqa: BLE001 - incomplete configuration: the environment and the default still apply
        return ""
    return (getattr(settings, name.lower(), None) or "").strip()


def _from_environment(name: str) -> Optional[Path]:
    """``name`` from the process environment, else from weespas/.env (through the settings)."""
    raw = (os.getenv(name) or "").strip() or _from_settings(name)
    if not raw:
        return None
    # abspath, not resolve(): an operator's symlink (uploads -> a mounted volume) is kept as given
    return Path(os.path.abspath(os.path.expanduser(raw)))


def upload_root() -> Path:
    """The public media root: the directory served at ``/uploads``. Absolute. Read at call time."""
    return _from_environment(ENV_UPLOAD_DIR) or (_PACKAGE_DIR / "uploads")


def upload_root_source() -> str:
    return ENV_UPLOAD_DIR if _from_environment(ENV_UPLOAD_DIR) else "default (<weespas package>/uploads)"


def private_document_root() -> Path:
    """The private document directory (never served statically). Absolute. Read at call time."""
    return _from_environment(ENV_PRIVATE_DOCUMENT_DIR) or (_PACKAGE_DIR / "private_documents")


def path_for_reference(reference: Optional[str], root: Optional[Path] = None) -> Optional[Path]:
    """The file a stored LOCAL media reference names, or None when the reference is not a local
    one (an absolute URL, empty) or would leave the media root.

    ``/uploads/images/a.webp`` -> ``<root>/images/a.webp``. The path is built from the reference's
    own segments under the root — never from the root's parent — so it is right whatever the media
    root directory is called."""
    if not reference or not isinstance(reference, str) or not reference.startswith(URL_PREFIX):
        return None
    relative = reference[len(URL_PREFIX):].split("?", 1)[0].split("#", 1)[0]
    parts = [p for p in relative.split("/") if p]
    if not parts or any(p in (".", "..") or "\\" in p or "\x00" in p for p in parts):
        return None
    base = (root or upload_root())
    candidate = base.joinpath(*parts)
    try:
        candidate.resolve().relative_to(base.resolve())
    except (OSError, ValueError):
        return None
    return candidate


def ensure_upload_tree() -> Path:
    """Create the media root and the subdirectories the upload endpoints write to. Returns the root."""
    root = upload_root()
    for sub in SUBDIRECTORIES:
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def _other_users_home(path: Path) -> Optional[str]:
    """The home directory ``path`` lies in when that is not the home of the user running this
    process — e.g. media still read from the account the checkout was copied from."""
    try:
        own = Path.home().resolve()
        resolved = path.resolve()
    except (OSError, RuntimeError):
        return None
    for parent in (resolved, *resolved.parents):
        if parent.parent == own.parent and parent != own and own.parent != own.parent.parent:
            return str(parent)
    return None


def _count_files(root: Path, limit: int = 200_000) -> dict:
    """Files under each upload subdirectory (bounded: a very large tree stops at ``limit``)."""
    counts: dict = {}
    total = 0
    truncated = False
    if root.is_dir():
        for sub in SUBDIRECTORIES:
            n = 0
            directory = root / sub
            if directory.is_dir():
                for entry in os.scandir(directory):
                    if entry.is_file(follow_symlinks=True):
                        n += 1
                        total += 1
                        if total >= limit:
                            truncated = True
                            break
            counts[sub] = n
            if truncated:
                break
    return {"by_subdirectory": counts, "files": total, "truncated": truncated}


def describe_storage() -> dict:
    """What this process will read and write, and anything about it that needs attention. Read-only."""
    root, private = upload_root(), private_document_root()
    files = _count_files(root)
    warnings = []
    for label, path in (("media root", root), ("private document directory", private)):
        foreign = _other_users_home(path)
        if foreign:
            warnings.append(f"the {label} {path} is inside another user's home directory ({foreign}): "
                            "the application depends on that account's files")
    if root.is_dir() and not os.access(root, os.W_OK):
        warnings.append(f"the media root {root} is not writable: uploads will fail")
    legacy = Path(os.path.abspath("uploads"))
    if legacy != root and legacy.is_dir() and _count_files(legacy)["files"] > 0:
        warnings.append(f"media files exist in {legacy} (the working directory's uploads/), which is not the "
                        f"media root in use ({root}): they are not served. Set {ENV_UPLOAD_DIR} to that directory "
                        "to serve them.")
    return {
        "upload_root": str(root), "upload_root_source": upload_root_source(), "upload_root_exists": root.is_dir(),
        "files": files["files"], "files_by_subdirectory": files["by_subdirectory"], "files_truncated": files["truncated"],
        "private_document_root": str(private),
        "private_document_root_source": ENV_PRIVATE_DOCUMENT_DIR if _from_environment(ENV_PRIVATE_DOCUMENT_DIR)
        else "default (<weespas package>/private_documents)",
        "private_document_root_exists": private.is_dir(),
        "warnings": warnings,
    }


def log_storage(log: logging.Logger = logger) -> dict:
    """Say, once at start-up, which media root is in use and what it holds — so that an empty or
    wrong root is visible in the log instead of showing only as broken images."""
    report = describe_storage()
    log.info("media.storage root=%s source=%s files=%d by_subdirectory=%s private_root=%s",
             report["upload_root"], report["upload_root_source"], report["files"],
             report["files_by_subdirectory"], report["private_document_root"])
    if report["files"] == 0:
        log.warning("media.storage.empty root=%s — the media root holds no files: every stored /uploads/ "
                    "reference will answer 404 until the media is in this directory (or %s names the "
                    "directory that holds it).", report["upload_root"], ENV_UPLOAD_DIR)
    for warning in report["warnings"]:
        log.warning("media.storage.warning %s", warning)
    return report


class MediaFiles(StaticFiles):
    """The ``/uploads`` mount: Starlette's StaticFiles (content types, conditional requests, byte
    ranges) that also LOGS a request for a file that is not there.

    A database reference whose file is missing is a data-continuity fault (the media was not
    restored, or another directory is being served); without this it is visible only as a broken
    image in someone's browser. Each missing path is logged once per process."""

    _MAX_REMEMBERED = 2000

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._missing: set = set()

    async def get_response(self, path: str, scope):
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code == 404 and path not in self._missing and len(self._missing) < self._MAX_REMEMBERED:
                self._missing.add(path)
                logger.warning("media.file_missing reference=%s%s root=%s", URL_PREFIX, path, self.directory)
            raise
