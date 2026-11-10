"""Test helpers for the uploaded-media backup / restore (ops/backup/media_archive.py).

  * build_archive(): a media archive written member by member with tarfile — exactly as the real
    writer would, or deliberately malformed / malicious (the corruption and traversal tests);
  * write_tree() / tree_digest(): a media directory from {path: bytes} and its {path: sha256};
  * seed_media_rows(): database rows that reference uploaded files, in every Weespas media column
    domain (property images / videos, avatars, an external category icon).
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
from pathlib import Path

from PE.ops.backup import media_archive as MA

BINDING = {"set_id": "weespas-test", "service": "weespas", "database_sha256_plain": "ab" * 32}


def inventory_bytes(file_map: dict[str, bytes], dirs: list[str], binding: dict = BINDING, **override) -> bytes:
    files = file_map
    inv = {"format": MA.INVENTORY_FORMAT, **binding, "file_count": len(files), "dir_count": len(dirs),
           "total_bytes": sum(len(b) for b in files.values()), "dirs": dirs,
           "files": [[p, len(b), hashlib.sha256(b).hexdigest()] for p, b in files.items()]}
    inv.update(override)
    return json.dumps(inv, ensure_ascii=False).encode()


def dirs_of(files) -> list[str]:
    out = set()
    for p in files:
        parts = p.split("/")
        for i in range(1, len(parts)):
            out.add("/".join(parts[:i]))
    return sorted(out)


def build_archive(path: Path, files: dict[str, bytes], *, dirs: list[str] | None = None,
                  inventory: bytes | None = None, extra=None, skip_inventory: bool = False,
                  binding: dict = BINDING, raw_members=None, level: int = 0) -> dict:
    """Write a media archive to `path`; returns the manifest "media" entry describing it (as the real
    backup would record it — computed from what is written, so a malicious archive still has matching
    checksums and only its CONTENT is wrong). `extra(tf)` may add members before the inventory;
    `raw_members` = [(TarInfo, bytes|None)] replaces the regular file/dir members entirely."""
    dirs = dirs_of(files) if dirs is None else dirs
    inv = inventory if inventory is not None else inventory_bytes(files, dirs, binding)
    with open(path, "wb") as raw:
        gz = __import__("gzip").GzipFile(fileobj=raw, mode="wb", compresslevel=level, mtime=0)
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tf:
            if raw_members is not None:
                for ti, data in raw_members:
                    tf.addfile(ti, io.BytesIO(data) if data is not None else None)
            else:
                for d in dirs:
                    ti = tarfile.TarInfo(MA.FILES_PREFIX + d)
                    ti.type = tarfile.DIRTYPE
                    tf.addfile(ti)
                for p, b in files.items():
                    ti = tarfile.TarInfo(MA.FILES_PREFIX + p)
                    ti.size = len(b)
                    tf.addfile(ti, io.BytesIO(b))
            if extra:
                extra(tf)
            if not skip_inventory:
                ti = tarfile.TarInfo(MA.INVENTORY_NAME)
                ti.size = len(inv)
                tf.addfile(ti, io.BytesIO(inv))
        gz.close()
    data = path.read_bytes()
    return {"format": MA.ARCHIVE_FORMAT, "files": len(files), "dirs": len(dirs),
            "content_bytes": sum(len(b) for b in files.values()),
            "inventory_sha256": hashlib.sha256(inv).hexdigest(),
            "sha256_plain": hashlib.sha256(data).hexdigest(), "bytes_plain": len(data)}


def write_tree(root: Path, files: dict[str, bytes], empty_dirs=()) -> None:
    for p, b in files.items():
        f = root / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b)
    for d in empty_dirs:
        (root / d).mkdir(parents=True, exist_ok=True)


def tree_digest(root: Path) -> dict:
    """{relative path: sha256 | "<dir>" | "<symlink>"} of everything under root (no symlink followed)."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for n in dirnames + filenames:
            p = Path(dirpath) / n
            rel = str(p.relative_to(root))
            if p.is_symlink():
                out[rel] = "<symlink>"
            elif p.is_dir():
                out[rel] = "<dir>"
            else:
                out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def sample_media() -> dict[str, bytes]:
    """Every local media category of the application, with the awkward cases."""
    return {
        "images/0a1b2c.jpg": os.urandom(70_000),
        "images/0a1b2c.webp": os.urandom(20_000),
        "videos/vid one.mp4": os.urandom(1_500_000),
        "videos/vid one.jpg": os.urandom(9_000),
        "avatars/user-1-abcd1234.png": os.urandom(4_000),
        "avatars/zero-byte.webp": b"",
        "trade/images/ünïcödé ñame.webp": os.urandom(3_000),
        "trade/videos/short.webm": os.urandom(400_000),
        "/".join(["deep"] * 30) + "/leaf.bin": b"deep",
    }


def seed_media_rows(engine_url: str, owner_role: str | None, files: dict[str, int], *,
                    user_id: str | None = None, external_icon: bool = True) -> dict:
    """Rows referencing the given {relative path: size} files by category: images/* → property_images
    (url + file_size, thumbnail_url = url), videos/*.jpg → property_videos.thumbnail_url of the
    preceding video, videos/* → property_videos (url + file_size), avatars/* → agents (and the first
    one → users.avatar of user_id). trade/* gets no row (its references live in commerce). Returns
    the number of references written per domain."""
    import uuid

    from sqlalchemy import create_engine, insert, text
    from sqlalchemy.orm import sessionmaker

    from PE.weespas.models.property import Agent, Property, PropertyCategory, PropertyImage, PropertyListingType, PropertyVideo
    eng = create_engine(engine_url)
    counts = {"property_images": 0, "property_videos": 0, "avatars": 0, "category_icons": 0}
    tag = uuid.uuid4().hex[:8]
    with sessionmaker(bind=eng)() as db:
        if owner_role:
            db.execute(text(f"SET ROLE {owner_role}"))
        cat = PropertyCategory(id=f"cat-{tag}", name=f"Recovery {tag}", slug=f"recovery-{tag}",
                               icon_url="https://images.example.com/icon.png" if external_icon else None)
        db.add(cat)
        db.flush()
        counts["category_icons"] += 1 if external_icon else 0
        prop = Property(id=f"prop-{tag}", title="Recovery fixture", price=1, listing_type=PropertyListingType.RENT,
                        category_id=cat.id)
        db.add(prop)
        db.flush()
        images, videos, agents = [], [], []
        last_video = None
        for rel, size in sorted(files.items()):
            url = "/uploads/" + rel
            if rel.startswith("images/"):
                images.append({"id": f"img-{tag}-{len(images)}", "property_id": prop.id, "url": url,
                               "thumbnail_url": url, "file_size": size, "order": len(images)})
                counts["property_images"] += 2
            elif rel.startswith("videos/") and rel.endswith(".jpg") and last_video is not None:
                last_video["thumbnail_url"] = url
                counts["property_videos"] += 1
            elif rel.startswith("videos/"):
                last_video = {"id": f"vid-{tag}-{len(videos)}", "property_id": prop.id, "url": url,
                              "thumbnail_url": None, "file_size": size, "order": len(videos)}
                videos.append(last_video)
                counts["property_videos"] += 1
            elif rel.startswith("avatars/"):
                agents.append({"id": f"agent-{tag}-{len(agents)}", "agent_name": "Agent",
                               "agent_phone_number": f"+2547{int(tag, 16) % 10**4:04d}{len(agents):05d}",
                               "agent_profile_picture": url})
                counts["avatars"] += 1
        for model, rows in ((PropertyImage, images), (PropertyVideo, videos), (Agent, agents)):
            for i in range(0, len(rows), 2000):
                if rows[i:i + 2000]:
                    db.execute(insert(model), rows[i:i + 2000])
        if user_id and agents:
            db.execute(text("UPDATE users SET avatar = :a WHERE id = :u"),
                       {"a": agents[0]["agent_profile_picture"], "u": user_id})
            counts["avatars"] += 1
        db.commit()
    eng.dispose()
    return counts
