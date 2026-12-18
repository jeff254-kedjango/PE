"""AC-C12-5 — every attachment is scanned before release; a test-malware file (EICAR) is quarantined, never
delivered. AC-C12-6 (first half) — a voice note sent is playable later by the recipient only.
(M12 / WP-C12 §7.5, §7.6.) Real files in a temporary private directory, the real pipeline, the local test engine
(EICAR only — see shopfloor/scanner.py for what it does NOT prove) and a fake clamd speaking the INSTREAM protocol
on a local socket. Component tests (tests/shopfloor_support.py)."""
from __future__ import annotations

import io
import os
import socket
import struct
import threading

from PE.weespas.shopfloor import attachments, config as cfg, models as m, scanner

from tests.shopfloor_support import API, WEBM, png, world  # noqa: F401


def _setup(world):
    shop = world.commerce.shop("shop-a", "Duka A")
    member, customer = world.user("Member A"), world.user("Customer")
    world.commerce.member(shop, member)
    cid = world.conversation(customer, shop)
    return shop, member, customer, cid


def _files(world):
    root = world.attachment_dir
    return (sorted(p.name for p in (root / "quarantine").glob("*")) if (root / "quarantine").exists() else [],
            sorted(p.name for p in (root / "released").glob("*")) if (root / "released").exists() else [])


def _get(world, user, cid, aid, shop=None):
    base = f"{API}/shops/{shop}/conversations/{cid}" if shop else f"{API}/me/conversations/{cid}"
    return world.client.get(f"{base}/attachments/{aid}", headers=world.h(user))


class RecordingScanner:
    """Wraps the local engine and records, at scan time, where the file was and what the database said."""
    name = "recording(local-test)"

    def __init__(self, world):
        self.world, self.seen = world, []
        self.inner = scanner.LocalTestScanner()

    def scan(self, path):
        row = self.world.db.query(m.Attachment).filter(m.Attachment.id == path.name).one()
        self.seen.append({"id": path.name, "dir": path.parent.name, "state_at_scan": row.state,
                          "released_exists": (path.parent.parent / "released" / path.name).exists()})
        return self.inner.scan(path)


def test_ac_c12_5_every_attachment_is_quarantined_then_scanned_then_released(world):
    shop, member, customer, cid = _setup(world)
    rec = RecordingScanner(world)
    scanner.use(rec)
    image = world.upload(customer, cid, png(), kind="image", content_type="image/png")
    voice = world.upload(member, cid, WEBM, kind="audio", content_type="audio/webm", shop_id=shop,
                         duration_ms=4200, mic_consent="true")
    assert image.status_code == 201 and voice.status_code == 201, (image.text, voice.text)
    # each file was scanned exactly once, WHILE quarantined and BEFORE any released copy existed
    assert len(rec.seen) == 2
    assert all(s["dir"] == "quarantine" and s["state_at_scan"] == "quarantined" and not s["released_exists"]
               for s in rec.seen)
    ids = {image.json()["attachment"]["id"], voice.json()["attachment"]["id"]}
    assert {s["id"] for s in rec.seen} == ids
    quarantine, released = _files(world)
    assert quarantine == [] and set(released) == ids
    rows = world.db.query(m.Attachment).all()
    assert {r.state for r in rows} == {m.ATT_CLEAN} and all(r.scanned_at and r.scanner for r in rows)
    # private storage: owner-only files, outside the public media root, never a public URL
    for name in released:
        assert (os.stat(world.attachment_dir / "released" / name).st_mode & 0o777) == 0o600
    assert world.client.get(f"/uploads/{image.json()['attachment']['id']}").status_code == 404
    assert "url" not in image.json()["attachment"]
    # delivered: the other side sees and downloads it, with safe headers
    got = [x for x in world.read(member, cid, shop) if x["kind"] == "image"][0]
    assert got["attachment"]["available"] is True and got["attachment"]["scan"] == "clean"
    r = _get(world, member, cid, got["attachment"]["id"], shop)
    # (re-encoded on upload — metadata stripped; an opaque picture is stored as JPEG)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert r.headers["x-content-type-options"] == "nosniff" and "no-store" in r.headers["cache-control"]


def test_ac_c12_5_eicar_is_quarantined_and_never_delivered(world):
    shop, member, customer, cid = _setup(world)
    assert len(scanner.EICAR) == 68
    for kind, ctype in (("image", "image/png"), ("audio", "audio/webm")):
        extra = {"mic_consent": "true"} if kind == "audio" else {}
        r = world.upload(customer, cid, scanner.EICAR, kind=kind, content_type=ctype, **extra)
        assert r.status_code == 201, r.text
        doc = r.json()
        # the SENDER is told it was not delivered, and why
        assert doc["status"] == "failed" and doc["failure"] == "attachment-unsafe"
        assert doc["attachment"]["available"] is False and doc["attachment"]["scan"] == "infected"
        aid = doc["attachment"]["id"]
        row = world.db.get(m.Attachment, aid)
        assert row.state == m.ATT_INFECTED and row.scan_detail == "Eicar-Signature"
        # the file is in quarantine/, not in released/
        assert (world.attachment_dir / "quarantine" / aid).is_file()
        assert not (world.attachment_dir / "released" / aid).exists()
        # NEVER delivered: not to the recipient, not even back to the sender, not through another conversation
        assert _get(world, member, cid, aid, shop).status_code == 404
        assert _get(world, customer, cid, aid).status_code == 404
        assert attachments.released_path(row) is None
    # the recipient's conversation shows NO trace of the two messages; no unread, no notification
    assert world.read(member, cid, shop) == []
    conv = world.client.get(f"{API}/shops/{shop}/sync", headers=world.h(member)).json()["conversations"][0]
    assert conv["unread"] == 0
    # the EICAR bytes are nowhere in what the member can fetch
    assert scanner.EICAR.decode() not in world.client.get(
        f"{API}/shops/{shop}/conversations/{cid}/messages", headers=world.h(member)).text
    # a clean one after it is delivered normally (the conversation is not poisoned)
    assert world.upload(customer, cid, png(), kind="image", content_type="image/png").json()["status"] == "sent"
    assert len(world.read(member, cid, shop)) == 1


def test_ac_c12_5_nothing_is_released_when_scanning_fails_or_is_unavailable(world, monkeypatch):
    shop, member, customer, cid = _setup(world)

    class Broken:
        name = "broken"

        def scan(self, path):
            raise RuntimeError("engine crashed")

    class Liar:
        name = "liar"

        def scan(self, path):
            return "clean"                                   # not a ScanResult: not a verdict

    for engine, detail in ((Broken(), "engine-exception"), (Liar(), "invalid-verdict"),
                           (scanner.NoScanner(), "no-scanner-configured")):
        scanner.use(engine)
        r = world.upload(customer, cid, png(), kind="image", content_type="image/png")
        assert r.status_code == 201 and r.json()["status"] == "failed", r.text
        assert r.json()["failure"] == "attachment-not-scanned" and r.json()["attachment"]["available"] is False
        row = world.db.get(m.Attachment, r.json()["attachment"]["id"])
        assert row.state == m.ATT_SCAN_FAILED and row.scan_detail == detail
        assert _get(world, member, cid, row.id, shop).status_code == 404
    assert _files(world)[1] == [] and len(_files(world)[0]) == 3
    assert world.read(member, cid, shop) == []
    # no engine configured at all (the default) → nothing is released
    scanner.use(None)
    monkeypatch.delenv("SHOPFLOOR_SCANNER")
    assert isinstance(scanner.engine(), scanner.NoScanner)
    assert world.upload(customer, cid, png(), kind="image", content_type="image/png").json()["status"] == "failed"
    # PRODUCTION: the test engine is refused — there is no bypass
    monkeypatch.setenv("SHOPFLOOR_SCANNER", "local-test")
    monkeypatch.setattr(cfg, "is_production", lambda: True)
    assert isinstance(scanner.engine(), scanner.NoScanner)
    assert scanner.LocalTestScanner().scan(world.attachment_dir / "quarantine" / row.id).verdict == scanner.ERROR
    r = world.upload(customer, cid, png(), kind="image", content_type="image/png")
    assert r.json()["status"] == "failed" and _files(world)[1] == []
    monkeypatch.setattr(cfg, "is_production", lambda: False)
    # when the scanner is back, a rescan releases the clean ones (and only then are they delivered)
    monkeypatch.setenv("SHOPFLOOR_SCANNER", "local-test")
    waiting = world.db.query(m.Attachment).filter(m.Attachment.state == m.ATT_SCAN_FAILED).all()
    assert len(waiting) == 5
    for a in waiting:
        attachments.rescan(world.db, a)
    world.db.commit()
    assert len(_files(world)[1]) == 5 and len(world.read(member, cid, shop)) == 5


def test_the_clamd_engine_speaks_instream_and_fails_closed(world, tmp_path):
    """The production engine against a fake clamd on a unix socket: OK → clean, FOUND → infected, anything else or
    no daemon → error. (No real ClamAV is installed on this host: this proves the client, not ClamAV.)"""
    sock_path = str(tmp_path / "clamd.sock")
    replies, received = [b"stream: OK\0", b"stream: Win.Test.EICAR_HDB-1 FOUND\0", b"INSTREAM size limit exceeded\0"], []
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(sock_path)
    server.listen(4)

    def serve():
        for reply in replies:
            conn, _ = server.accept()
            with conn:
                assert conn.recv(10) == b"zINSTREAM\0"
                data = b""
                while True:
                    (n,) = struct.unpack("!L", conn.recv(4, socket.MSG_WAITALL))
                    if n == 0:
                        break
                    data += conn.recv(n, socket.MSG_WAITALL)
                received.append(data)
                conn.sendall(reply)

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    sample = tmp_path / "sample.bin"
    sample.write_bytes(b"A" * 100_000)
    engine = scanner.ClamdScanner(f"unix:{sock_path}")
    assert engine.scan(sample) == scanner.ScanResult("clean", "clamd")
    assert engine.scan(sample) == scanner.ScanResult("infected", "clamd", "Win.Test.EICAR_HDB-1")
    assert engine.scan(sample).verdict == "error"
    t.join(5)
    server.close()
    assert received[0] == b"A" * 100_000                          # the whole file was streamed
    assert scanner.ClamdScanner(f"unix:{tmp_path}/absent.sock").scan(sample).verdict == "error"
    assert scanner.ClamdScanner("tcp:scanner.example.com:3310").scan(sample).verdict == "error"   # never leaves the host
    assert scanner.status()["production_grade"] is False          # this run uses the local test engine — and says so


def test_uploads_are_validated_bound_to_the_conversation_and_stripped_of_metadata(world):
    shop, member, customer, cid = _setup(world)
    # not an image / not audio / wrong type / too big / unknown kind
    assert world.upload(customer, cid, b"<html>not a picture</html>", kind="image",
                        content_type="image/png").json()["detail"]["code"] == "attachment-not-an-image"
    assert world.upload(customer, cid, b"plain text pretending", kind="audio", content_type="audio/webm",
                        mic_consent="true").json()["detail"]["code"] == "attachment-not-audio"
    assert world.upload(customer, cid, png(), kind="image", content_type="image/svg+xml").status_code == 422
    assert world.upload(customer, cid, png(), kind="video", content_type="video/mp4").status_code == 422
    big = b"\x1a\x45\xdf\xa3" + b"0" * (cfg.audio_max_bytes() + 10)
    assert world.upload(customer, cid, big, kind="audio", content_type="audio/webm",
                        mic_consent="true").status_code == 413
    assert world.db.query(m.Attachment).count() == 0 and _files(world) == ([], [])
    # EXIF (GPS) does not survive: a photograph must not say where it was taken
    from PIL import Image
    exif = Image.Exif()
    exif[0x010F] = "SECRET-CAMERA-MAKE"
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (1, 2, 3)).save(buf, format="JPEG", exif=exif)
    assert b"SECRET-CAMERA-MAKE" in buf.getvalue()
    aid = world.upload(customer, cid, buf.getvalue(), kind="image", content_type="image/jpeg").json()["attachment"]["id"]
    assert b"SECRET-CAMERA-MAKE" not in (world.attachment_dir / "released" / aid).read_bytes()
    # an attachment belongs to ITS conversation: it cannot be fetched through another one, nor by a stranger
    other_shop = world.commerce.shop("shop-b", "Duka B")
    other_cid = world.conversation(customer, other_shop)
    assert _get(world, customer, other_cid, aid).status_code == 404
    stranger = world.user("Stranger")
    assert _get(world, stranger, cid, aid).status_code == 404
    assert world.client.get(f"{API}/me/conversations/{cid}/attachments/{aid}").status_code == 401


def test_ac_c12_6_a_voice_note_needs_microphone_consent_and_is_playable_later_by_the_recipient_only(world):
    shop, member, customer, cid = _setup(world)
    # the recorder states the user's consent with the upload; without it nothing is stored
    r = world.upload(customer, cid, WEBM, kind="audio", content_type="audio/webm", duration_ms=3000)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "microphone-consent-required"
    assert world.db.query(m.Attachment).count() == 0
    assert world.upload(customer, cid, WEBM, kind="audio", content_type="audio/webm", duration_ms=999_000,
                        mic_consent="true").json()["detail"]["code"] == "voice-note-too-long"
    sent = world.upload(customer, cid, WEBM, kind="audio", content_type="audio/webm;codecs=opus", duration_ms=3000,
                        mic_consent="true")
    assert sent.status_code == 201 and sent.json()["kind"] == "voice_note"
    aid = sent.json()["attachment"]["id"]
    # LATER: the member comes back to the conversation and plays it — byte for byte what was recorded
    world.client.delete(f"{API}/shops/{shop}/presence/me", headers=world.h(customer))
    note = [x for x in world.read(member, cid, shop) if x["kind"] == "voice_note"][0]
    assert note["attachment"]["duration_ms"] == 3000 and note["attachment"]["available"] is True
    played = _get(world, member, cid, aid, shop)
    assert played.status_code == 200 and played.content == WEBM and played.headers["content-type"] == "audio/webm"
    assert _get(world, member, cid, aid, shop).content == WEBM            # and again, later still
    assert _get(world, customer, cid, aid).status_code == 200             # its sender can replay it
    # nobody else: another shop's member, a member without the conversation permission, a stranger, no session
    b = world.commerce.shop("shop-b", "Duka B")
    member_b, bare, stranger = world.user("Member B"), world.user("Bare"), world.user("Stranger")
    world.commerce.member(b, member_b)
    world.commerce.member(shop, bare, "presence")
    assert _get(world, member_b, cid, aid, shop).status_code == 404
    assert _get(world, member_b, cid, aid, b).status_code == 404
    assert _get(world, bare, cid, aid, shop).status_code == 403
    assert _get(world, stranger, cid, aid).status_code == 404
    assert world.client.get(f"{API}/shops/{shop}/conversations/{cid}/attachments/{aid}").status_code == 401
