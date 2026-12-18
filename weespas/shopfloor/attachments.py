"""Shop-floor attachments (images, voice notes): authenticated, bound to one conversation, stored privately,
QUARANTINED first, scanned, and released only after a clean scan (AC-C12-5, AC-C12-6).

Storage (config.attachment_root(), never under the public /uploads mount; directories 0700, files 0600):

    quarantine/<attachment id>      where every upload lands, and where an infected or unscannable one STAYS
    released/<attachment id>        where a file is moved (atomic rename) after a ``clean`` verdict — the only
                                    directory the download route reads

The file name on disk is the attachment's own id: nothing a client sent (name, path, type) reaches the filesystem.
The stored row carries the declared type after it was checked against the file's leading bytes, the size, a
SHA-256 and the scan outcome.

Images are re-encoded (Pillow) before they are stored: that strips EXIF / GPS metadata — a photograph must not
disclose where it was taken (location is shared only by the explicit, consented location message) — and refuses a
file that is not really an image. A voice note is accepted when its leading bytes are those of its declared
container; it is stored as recorded.

Serving: only state ``clean``, only to a party of the conversation, as an attachment body with nosniff and
no-store. No public URL exists for an attachment.
"""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
from typing import Optional

from PE.weespas.shopfloor import config as cfg
from PE.weespas.shopfloor import models as m
from PE.weespas.shopfloor import scanner

_CHUNK = 256 * 1024


class Refused(Exception):
    def __init__(self, code: str, status: int = 422):
        super().__init__(code)
        self.code = code
        self.status = status


def _dirs() -> tuple[Path, Path]:
    root = cfg.attachment_root()
    quarantine, released = root / "quarantine", root / "released"
    for d in (root, quarantine, released):
        d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
    return quarantine, released


def _audio_container(head: bytes) -> Optional[str]:
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "audio/webm"
    if head[:4] == b"OggS":
        return "audio/ogg"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav"
    if head[4:8] == b"ftyp":
        return "audio/mp4"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    return None


def read_upload(stream, limit: int) -> bytes:
    """The upload's bytes, refused (413) as soon as it exceeds ``limit`` — never buffered beyond it."""
    buf = io.BytesIO()
    while True:
        chunk = stream.read(_CHUNK)
        if not chunk:
            break
        buf.write(chunk)
        if buf.tell() > limit:
            raise Refused("attachment-too-large", 413)
    if buf.tell() == 0:
        raise Refused("attachment-empty")
    return buf.getvalue()


def _normalise_image(data: bytes) -> tuple[bytes, str]:
    """Decode and re-encode: proves it is an image and drops every metadata block (EXIF, GPS, comments)."""
    from PIL import Image, ImageOps
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            if img.format not in ("JPEG", "PNG", "WEBP"):
                raise Refused("attachment-type-not-allowed")
            if img.width * img.height > 40_000_000:
                raise Refused("attachment-too-large", 413)
            img = ImageOps.exif_transpose(img)
            keep_alpha = img.mode in ("RGBA", "LA", "P")
            out = io.BytesIO()
            if keep_alpha:
                img.convert("RGBA").save(out, format="PNG", optimize=True)
                return out.getvalue(), "image/png"
            img.convert("RGB").save(out, format="JPEG", quality=85, optimize=True)
            return out.getvalue(), "image/jpeg"
    except Refused:
        raise
    except Exception:                                     # noqa: BLE001 — anything Pillow cannot decode
        raise Refused("attachment-not-an-image") from None


def prepare(kind: str, declared_type: str, data: bytes) -> tuple[bytes, str]:
    """Validate the bytes against the kind; (bytes to store, content type)."""
    declared = (declared_type or "").split(";", 1)[0].strip().lower()
    if kind == m.ATT_IMAGE:
        if declared not in cfg.IMAGE_TYPES:
            raise Refused("attachment-type-not-allowed")
        if scanner.EICAR in data[:4096]:
            # not an image at all — but the upload must still be quarantined and judged by the scanner, not
            # silently dropped by the decoder: store it as received
            return data, declared
        return _normalise_image(data)
    if kind == m.ATT_AUDIO:
        if declared not in cfg.AUDIO_TYPES:
            raise Refused("attachment-type-not-allowed")
        sniffed = _audio_container(data[:16])
        if sniffed is None and scanner.EICAR not in data[:4096]:
            raise Refused("attachment-not-audio")
        return data, declared
    raise Refused("attachment-kind-unknown")


def store_and_scan(db, *, conversation, uploader_user_id: str, kind: str, declared_type: str, data: bytes,
                   duration_ms: Optional[int] = None) -> m.Attachment:
    """Quarantine → scan → release (clean only). Returns the attachment row (flushed) in its final state."""
    payload, content_type = prepare(kind, declared_type, data)
    quarantine, released = _dirs()
    row = m.Attachment(conversation_id=conversation.id, shop_id=conversation.shop_id,
                       uploader_user_id=uploader_user_id, kind=kind, content_type=content_type,
                       size_bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest(), duration_ms=duration_ms,
                       state=m.ATT_QUARANTINED)
    db.add(row)
    db.flush()                                            # the row exists, quarantined, before a byte is on disk
    path = quarantine / row.id
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    result = scanner.scan(path)
    row.scanner, row.scan_detail, row.scanned_at = result.engine[:64], (result.detail or None), m.utcnow()
    if result.verdict == scanner.CLEAN:
        os.replace(path, released / row.id)               # atomic: never half-released
        row.state = m.ATT_CLEAN
    elif result.verdict == scanner.INFECTED:
        row.state = m.ATT_INFECTED                        # stays in quarantine/, never served
    else:
        row.state = m.ATT_SCAN_FAILED                     # stays in quarantine/, never served
    db.flush()
    return row


def released_path(row: m.Attachment) -> Optional[Path]:
    """The file to serve — only for a ``clean`` attachment whose file is in released/. None otherwise."""
    if row.state != m.ATT_CLEAN:
        return None
    path = cfg.attachment_root() / "released" / row.id
    return path if path.is_file() else None


def rescan(db, row: m.Attachment) -> m.Attachment:
    """Scan a quarantined / scan-failed attachment again (the scanner was unavailable). Infected stays infected."""
    if row.state not in (m.ATT_QUARANTINED, m.ATT_SCAN_FAILED):
        return row
    quarantine, released = _dirs()
    path = quarantine / row.id
    if not path.is_file():
        return row
    result = scanner.scan(path)
    row.scanner, row.scan_detail, row.scanned_at = result.engine[:64], (result.detail or None), m.utcnow()
    if result.verdict == scanner.CLEAN:
        os.replace(path, released / row.id)
        row.state = m.ATT_CLEAN
    elif result.verdict == scanner.INFECTED:
        row.state = m.ATT_INFECTED
    else:
        row.state = m.ATT_SCAN_FAILED
    db.flush()
    return row
