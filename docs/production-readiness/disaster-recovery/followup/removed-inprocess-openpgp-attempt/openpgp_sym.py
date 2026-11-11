"""Streaming OpenPGP symmetric encryption / decryption of the media artifact, in process (OpenSSL via
`cryptography`), byte-compatible with what `gpg --symmetric` produces and consumes.

Why: the media artifact is the one large stream of a backup set. Encrypting / decrypting it through a
gpg subprocess caps backup and verification at gpg's single stream and a pipe (measured 82-159 MiB/s);
here AES runs on OpenSSL with the GIL released, in its own thread, beside the hashing threads
(ops/backup/media_archive.py). The cryptography is unchanged — exactly what pg_backup asks gpg for:

    SKESK v4   cipher AES-256 (9), S2K type 3 (iterated + salted), SHA-512 (10), 8-byte random salt,
               count byte 0xFF (65 011 712 bytes hashed); the S2K output IS the session key (no ESK)
    SEIPD v1   AES-256-CFB, IV of zeros, 16 random bytes + 2 repeated as prefix (RFC 4880 §5.13),
               MDC: SHA-1 over prefix ‖ plaintext packets ‖ 0xD3 0x14, verified before success
    Literal    format 'b', no file name, date 0; partial body lengths of 1 MiB (streaming)

so `gpg --decrypt` reads what this writes (tests/test_openpgp_sym_unit.py proves both directions with
the real gpg), and the backup itself verifies every new media artifact with gpg, an independent
implementation (pg_backup.verify_set(media_decrypt="gpg")).

The passphrase is the FIRST LINE of the passphrase file without its line ending — what
`gpg --passphrase-file` uses.

Decryption accepts exactly the structure above (old- or new-format packet headers, definite or partial
lengths). Anything else — another cipher, S2K or hash, an encrypted session key, a compressed or
non-literal inner packet, a SEIPD version other than 1 — raises NotHandled BEFORE any plaintext is
returned, and the caller falls back to the gpg subprocess (still fully verified). A wrong passphrase
(the 2-byte quick check) raises WrongPassphrase; a modified ciphertext fails the MDC (IntegrityError)
at the end of the stream — the caller accepts nothing it read until then.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import struct

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

AES256, SHA512, S2K_ITERATED, COUNT_BYTE = 9, 10, 3, 0xFF
TAG_SKESK, TAG_SEIPD, TAG_LITERAL, TAG_MDC = 3, 18, 11, 19
PARTIAL_EXP = 20                              # 1 MiB partial body chunks
PARTIAL = 1 << PARTIAL_EXP
_BLOCK = 16


class OpenPGPError(Exception):
    """Base class."""


class NotHandled(OpenPGPError):
    """A valid-looking OpenPGP message of a shape this module does not decrypt: use gpg."""


class WrongPassphrase(OpenPGPError):
    """The quick check failed: wrong passphrase (or a damaged first block)."""


class IntegrityError(OpenPGPError):
    """Malformed, truncated, or modified ciphertext (MDC mismatch)."""


def read_passphrase(path: str) -> bytes:
    with open(path, "rb") as f:
        data = f.read(1 << 16)
    line = data.split(b"\n", 1)[0]
    if not line:
        raise OpenPGPError("the passphrase file's first line is empty")
    return line


def s2k_count(c: int) -> int:
    return (16 + (c & 15)) << ((c >> 4) + 6)


def s2k_key(passphrase: bytes, salt: bytes, count_byte: int) -> bytes:
    """RFC 4880 §3.7.1.3 iterated + salted S2K with SHA-512 → a 32-byte AES-256 key."""
    count = max(s2k_count(count_byte), len(salt) + len(passphrase))
    unit = salt + passphrase
    h = hashlib.sha512()
    block = unit * max(1, (1 << 16) // len(unit))
    full, rest = divmod(count, len(block))
    for _ in range(full):
        h.update(block)
    h.update((unit * (rest // len(unit) + 1))[:rest])
    return h.digest()[:32]


def _new_len(n: int) -> bytes:
    if n < 192:
        return bytes([n])
    if n < 8384:
        n -= 192
        return bytes([(n >> 8) + 192, n & 0xFF])
    return b"\xff" + struct.pack(">I", n)


# ---- encryption -------------------------------------------------------------------------------------

class _Segments:
    """FIFO of immutable byte segments; take(n) returns memoryviews over them (no copy)."""

    def __init__(self):
        self._q: list = []
        self._head = 0                   # offset into self._q[0]
        self.size = 0

    def append(self, b) -> None:
        if len(b):
            self._q.append(b)
            self.size += len(b)

    def take(self, n: int) -> list:
        out = []
        while n > 0:
            seg = self._q[0]
            avail = len(seg) - self._head
            m = min(n, avail)
            out.append(memoryview(seg)[self._head:self._head + m])
            n -= m
            self.size -= m
            if m == avail:
                self._q.pop(0)
                self._head = 0
            else:
                self._head += m
        return out


class Encryptor:
    """Streaming writer: write(bytes) the clear text, close() — the OpenPGP message goes to
    `sink(list of bytes-like)` (e.g. os.writev). Clear-text blocks are referenced, never copied: pass
    immutable bytes. Memory: about two PARTIAL chunks of references plus one of ciphertext."""

    def __init__(self, passphrase: bytes, sink):
        self._sink = sink
        salt = os.urandom(8)
        key = s2k_key(passphrase, salt, COUNT_BYTE)
        skesk = bytes([4, AES256, S2K_ITERATED, SHA512]) + salt + bytes([COUNT_BYTE])
        self._enc = Cipher(algorithms.AES(key), modes.CFB(bytes(_BLOCK))).encryptor()
        self._mdc = hashlib.sha1()
        self._cipher = _Segments()                         # ciphertext not yet framed (outer)
        self._cipher.append(b"\x01")                       # SEIPD version (clear, part of the body)
        self._outer_started = False
        self._pending_out = [bytes([0xC0 | TAG_SKESK]) + _new_len(len(skesk)) + skesk]
        self._lit = _Segments()                            # literal data not yet framed (inner)
        self._lit_started = False
        prefix = os.urandom(_BLOCK)
        self._inner([prefix + prefix[-2:]])
        self._lit.append(b"b\x00\x00\x00\x00\x00")        # literal body: format, name len 0, date 0
        self.plain_bytes = 0

    def _inner(self, parts) -> None:                       # plaintext of the SEIPD stream, in order
        for b in parts:
            self._mdc.update(b)
            self._cipher.append(self._enc.update(b))
        while self._cipher.size >= PARTIAL:
            head = b"" if self._outer_started else bytes([0xC0 | TAG_SEIPD])
            self._outer_started = True
            self._sink([*self._pending_out, head + bytes([0xE0 | PARTIAL_EXP]), *self._cipher.take(PARTIAL)])
            self._pending_out = []

    def write(self, b) -> int:
        n = len(b)
        self.plain_bytes += n
        self._lit.append(b)
        while self._lit.size >= PARTIAL:                   # a full chunk: its partial length is now true
            head = (b"" if self._lit_started else bytes([0xC0 | TAG_LITERAL])) + bytes([0xE0 | PARTIAL_EXP])
            self._lit_started = True
            self._inner([head, *self._lit.take(PARTIAL)])
        return n

    def close(self) -> None:
        head = b"" if self._lit_started else bytes([0xC0 | TAG_LITERAL])
        self._inner([head + _new_len(self._lit.size), *self._lit.take(self._lit.size)])
        self._mdc.update(b"\xd3\x14")
        tail = b"\xd3\x14" + self._mdc.digest()
        self._cipher.append(self._enc.update(tail))
        self._cipher.append(self._enc.finalize())
        head = b"" if self._outer_started else bytes([0xC0 | TAG_SEIPD])
        n = self._cipher.size
        self._sink([*self._pending_out, head + _new_len(n), *self._cipher.take(n)])
        self._pending_out = []


def writev_all(fd: int, parts) -> None:
    """os.writev until every byte of `parts` is written."""
    parts = [memoryview(p).cast("B") if not isinstance(p, bytes) else p for p in parts if len(p)]
    while parts:
        n = os.writev(fd, parts[:1024])
        while n:
            if n >= len(parts[0]):
                n -= len(parts[0])
                parts.pop(0)
            else:
                parts[0] = memoryview(parts[0])[n:]
                n = 0


# ---- decryption -------------------------------------------------------------------------------------

class _Reader:
    """Reader over a file descriptor (raw ciphertext): small reads are buffered, large ones are read
    straight into a fresh buffer (one copy, from the kernel)."""

    def __init__(self, fd: int):
        self.fd, self.buf, self.pos, self.eof = fd, b"", 0, False
        self._f = os.fdopen(fd, "rb", buffering=0, closefd=False)

    def _fill(self, n: int) -> None:
        while len(self.buf) - self.pos < n and not self.eof:
            b = os.read(self.fd, max(1 << 16, n))
            if not b:
                self.eof = True
                break
            self.buf = self.buf[self.pos:] + b
            self.pos = 0

    def take(self, n: int):
        avail = len(self.buf) - self.pos
        if n <= avail or n < (1 << 16):
            self._fill(n)
            if len(self.buf) - self.pos < n:
                raise IntegrityError("truncated OpenPGP message")
            out = memoryview(self.buf)[self.pos:self.pos + n]
            self.pos += n
            return out
        out = bytearray(n)
        mv = memoryview(out)
        mv[:avail] = memoryview(self.buf)[self.pos:]
        self.buf, self.pos = b"", 0
        k = avail
        while k < n:
            r = self._f.readinto(mv[k:])
            if not r:
                self.eof = True
                raise IntegrityError("truncated OpenPGP message")
            k += r
        return mv

    def take_upto(self, n: int) -> bytes:
        self._fill(n)
        out = self.buf[self.pos:self.pos + n]
        self.pos += len(out)
        return out

    def at_eof(self) -> bool:
        self._fill(1)
        return len(self.buf) - self.pos == 0


def _header(take) -> tuple[int, str, int | None]:
    """(tag, kind, length) of the next packet header; kind: 'definite' | 'partial' | 'indeterminate'."""
    ctb = bytes(take(1))[0]
    if not ctb & 0x80:
        raise IntegrityError("not an OpenPGP packet header")
    if ctb & 0x40:                                 # new format
        tag = ctb & 0x3F
        kind, n = _new_body_len(take)
        return tag, kind, n
    tag, lt = (ctb >> 2) & 0x0F, ctb & 3
    if lt == 3:
        return tag, "indeterminate", None
    n = int.from_bytes(bytes(take((1, 2, 4)[lt])), "big")
    return tag, "definite", n


def _new_body_len(take) -> tuple[str, int]:
    o = bytes(take(1))[0]
    if o < 192:
        return "definite", o
    if o < 224:
        return "definite", ((o - 192) << 8) + bytes(take(1))[0] + 192
    if o == 255:
        return "definite", int.from_bytes(bytes(take(4)), "big")
    return "partial", 1 << (o & 0x1F)


class Decryptor:
    """read(n) the literal data of an OpenPGP symmetric message (structure: see the module docstring).
    The header, key derivation, quick check and the inner literal header are processed in __init__ —
    so NotHandled / WrongPassphrase arrive before any data. IntegrityError (MDC) at the end.
    read() returns bytes-like views over the decrypted chunks (no copy); they stay valid."""

    def __init__(self, fd: int, passphrase: bytes):
        self._r = _Reader(fd)
        tag, kind, n = _header(self._r.take)
        if tag != TAG_SKESK or kind != "definite":
            raise NotHandled(f"first packet is tag {tag}, not a symmetric-key ESK")
        body = bytes(self._r.take(n))
        if len(body) != 13 or body[0] != 4 or body[2] != S2K_ITERATED:
            raise NotHandled("SKESK is not v4 / iterated S2K without an encrypted session key")
        if body[1] != AES256 or body[3] != SHA512:
            raise NotHandled(f"cipher {body[1]} / S2K hash {body[3]} (expected AES-256 / SHA-512)")
        key = s2k_key(passphrase, body[4:12], body[12])
        tag, kind, n = _header(self._r.take)
        if tag != TAG_SEIPD:
            raise NotHandled(f"second packet is tag {tag}, not SEIPD")
        self._outer_kind, self._outer_left = kind, n
        if bytes(self._outer_take(1)) != b"\x01":
            raise NotHandled("SEIPD version is not 1")
        self._dec = Cipher(algorithms.AES(key), modes.CFB(bytes(_BLOCK))).decryptor()
        self._mdc = hashlib.sha1()
        self._pq = _Segments()         # decrypted, released (hashed) and not yet consumed
        self._held = b""               # the newest 22 bytes: possibly the MDC packet
        self._outer_done = False
        prefix = self._inner_take(_BLOCK + 2)
        if prefix[-2:] != prefix[-4:-2]:
            raise WrongPassphrase("wrong passphrase (or a damaged file): the OpenPGP quick check failed")
        tag, kind, n = _header(self._inner_take)
        if tag != TAG_LITERAL:
            raise NotHandled(f"inner packet is tag {tag} (compressed or other): not a bare literal")
        self._lit_kind, self._lit_left = kind, n
        hdr = self._lit_take(2)
        self._lit_take(hdr[1] + 4)                 # file name, date
        self._done = False
        self.bytes_out = 0

    # outer: SEIPD body (ciphertext) with its partial chunks
    def _outer_take(self, n: int):
        out = []
        while n > 0:
            if self._outer_left == 0:
                if self._outer_kind != "partial":
                    break
                self._outer_kind, self._outer_left = _new_body_len(self._r.take)
                continue
            if self._outer_kind == "indeterminate":
                b = self._r.take_upto(n)
                if not b:
                    break
            else:
                b = self._r.take(min(n, self._outer_left))
                self._outer_left -= len(b)
            out.append(b)
            n -= len(b)
        if not out:
            return b""
        return out[0] if len(out) == 1 else b"".join(out)

    def _release(self, b) -> None:
        if len(b):
            self._mdc.update(b)
            self._pq.append(b)

    def _decrypt_more(self) -> bool:
        if self._outer_done:
            return False
        c = self._outer_take(PARTIAL)
        if not len(c):
            self._outer_done = True
            if not self._r.at_eof():
                raise IntegrityError("data after the encrypted packet")
            p = self._dec.finalize()
        else:
            p = self._dec.update(c)
        if len(p) >= 22:
            self._release(self._held)
            mv = memoryview(p)
            self._release(mv[:-22])
            self._held = bytes(mv[-22:])
        else:
            data = self._held + bytes(p)
            k = max(0, len(data) - 22)
            self._release(data[:k])
            self._held = data[k:]
        return True

    def _inner_take(self, n: int) -> bytes:
        while self._pq.size < n:
            if not self._decrypt_more():
                raise IntegrityError("truncated encrypted data")
        return b"".join(self._pq.take(n))

    def _lit_take(self, n: int) -> bytes:
        out = []
        while n > 0:
            if self._lit_left == 0:
                if self._lit_kind != "partial":
                    raise IntegrityError("literal packet shorter than its header says")
                self._lit_kind, self._lit_left = _new_body_len(self._inner_take)
                continue
            b = self._inner_take(min(n, self._lit_left))
            self._lit_left -= len(b)
            out.append(b)
            n -= len(b)
        return b"".join(out)

    def _view(self, n: int):
        parts = self._pq.take(n)
        return parts[0] if len(parts) == 1 else b"".join(parts)

    def read(self, size: int = PARTIAL):
        if self._done:
            return b""
        while True:
            if self._lit_kind == "indeterminate":
                if not self._pq.size and not self._decrypt_more():
                    self._finish()
                    return b""
                if not self._pq.size:
                    continue
                out = self._view(min(size, self._pq.size))
                self.bytes_out += len(out)
                return out
            if self._lit_left:
                n = min(size, self._lit_left)
                while self._pq.size < n and self._decrypt_more():
                    pass
                n = min(n, self._pq.size)
                if n == 0:
                    raise IntegrityError("truncated literal data")
                out = self._view(n)
                self._lit_left -= n
                self.bytes_out += n
                return out
            if self._lit_kind == "partial":
                self._lit_kind, self._lit_left = _new_body_len(self._inner_take)
                continue
            self._finish()
            return b""

    def _finish(self) -> None:
        while self._decrypt_more():
            pass
        if self._pq.size:
            raise IntegrityError("unexpected data after the literal packet")
        if len(self._held) != 22 or self._held[:2] != b"\xd3\x14":
            raise IntegrityError("the modification detection code (MDC) packet is missing")
        self._mdc.update(b"\xd3\x14")
        if not hmac.compare_digest(self._mdc.digest(), self._held[2:]):
            raise IntegrityError("the modification detection code does not match: the ciphertext was modified")
        self._done = True
