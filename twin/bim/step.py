"""ISO 10303-21 (STEP physical file, clear text) reader for the M12 BIM profile — the exchange structure only, no IFC
semantics. Iterative (a deeply nested or huge file cannot exhaust the Python stack) and bounded: entity count, list
nesting depth and string length are limits, and exceeding one is `bim.limits_exceeded`, not an attempt to cope.

Values:  `$` -> None · `*` -> DERIVED · `#12` -> Ref(12) · `.T.` -> Enum("T") · 'text' -> str (decoded) ·
         1 / 1.5E-3 -> int / float · (a,b) -> list · IFCLENGTHMEASURE(1.) -> Typed("IFCLENGTHMEASURE", [1.0])
"""
from __future__ import annotations

import re

MAX_ENTITIES = 500_000
MAX_DEPTH = 32
MAX_STRING = 65_536

MAGIC = "ISO-10303-21;"
END = "END-ISO-10303-21;"


class StepError(Exception):
    """The text is not a STEP file this reader accepts. `code` is a stable `bim.` reason code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class Ref:
    __slots__ = ("id",)

    def __init__(self, id_: int):
        self.id = id_

    def __repr__(self):
        return f"#{self.id}"

    def __eq__(self, other):
        return isinstance(other, Ref) and other.id == self.id

    def __hash__(self):
        return hash(("Ref", self.id))


class Enum(str):
    """An enumeration value `.NAME.` (without the dots, upper case)."""
    __slots__ = ()

    def __repr__(self):
        return f".{str(self)}."


class Typed:
    """A typed (select) value: NAME(args)."""
    __slots__ = ("type", "args")

    def __init__(self, type_: str, args: list):
        self.type, self.args = type_, args

    @property
    def value(self):
        return self.args[0] if len(self.args) == 1 else None

    def __repr__(self):
        return f"{self.type}({self.args!r})"


class _Derived:
    __slots__ = ()

    def __repr__(self):
        return "*"


DERIVED = _Derived()


class Entity:
    __slots__ = ("id", "type", "args")

    def __init__(self, id_: int, type_: str, args: list):
        self.id, self.type, self.args = id_, type_, args

    def __repr__(self):
        return f"#{self.id}={self.type}"


class StepFile:
    __slots__ = ("header", "entities")

    def __init__(self, header: dict, entities: dict):
        self.header, self.entities = header, entities


_TOKEN = re.compile(r"""
  (?P<ws>[ \t\r\n\f]+)
 |(?P<comment>/\*)
 |(?P<string>'[^']*(?:''[^']*)*')
 |(?P<ref>\#[0-9]+)
 |(?P<enum>\.[A-Za-z0-9_]+\.)
 |(?P<real>[+-]?[0-9]+\.[0-9]*(?:[eE][+-]?[0-9]+)?)
 |(?P<int>[+-]?[0-9]+)
 |(?P<kw>[A-Za-z_][A-Za-z0-9_]*)
 |(?P<punct>[(),;=$*])
 |(?P<binary>"[0-9A-Fa-f]*")
""", re.X)

_HEX = set("0123456789ABCDEFabcdef")


def decode_string(raw: str) -> str:
    """Content of a STEP string token (between the quotes): '' -> ', \\\\ -> \\, \\S\\c, \\X\\HH, \\X2\\..\\X0\\,
    \\X4\\..\\X0\\, \\PA\\ (dropped). A malformed control directive is kept as the characters it is written with."""
    s = raw.replace("''", "'")
    if "\\" not in s:
        return s
    out, i, n = [], 0, len(s)
    while i < n:
        c = s[i]
        if c != "\\":
            out.append(c)
            i += 1
            continue
        if s.startswith("\\\\", i):
            out.append("\\")
            i += 2
        elif s.startswith("\\S\\", i) and i + 3 < n:
            out.append(chr((ord(s[i + 3]) + 128) & 0xFF))
            i += 4
        elif s.startswith("\\X\\", i) and i + 4 < n and s[i + 3] in _HEX and s[i + 4] in _HEX:
            out.append(chr(int(s[i + 3:i + 5], 16)))
            i += 5
        elif s.startswith("\\X2\\", i) or s.startswith("\\X4\\", i):
            width = 4 if s[i + 2] == "2" else 8
            end = s.find("\\X0\\", i + 4)
            body = s[i + 4:end] if end >= 0 else ""
            if end < 0 or len(body) % width or any(ch not in _HEX for ch in body):
                out.append(c)
                i += 1
                continue
            try:
                if width == 4:
                    out.append(bytes.fromhex(body).decode("utf-16-be", "replace"))
                else:
                    out.append("".join(chr(int(body[k:k + 8], 16)) for k in range(0, len(body), 8)))
            except (ValueError, OverflowError):
                out.append("�")
            i = end + 4
        elif len(s) >= i + 4 and s[i + 1] == "P" and s[i + 3] == "\\" and "A" <= s[i + 2] <= "I":
            i += 4
        else:
            out.append(c)
            i += 1
    return "".join(out)


class _Parser:
    def __init__(self, text: str, max_entities: int, max_depth: int, max_string: int):
        self.text, self.pos = text, 0
        self.max_entities, self.max_depth, self.max_string = max_entities, max_depth, max_string

    def fail(self, message: str, pos=None, code: str = "bim.parse_error"):
        p = self.pos if pos is None else pos
        line = self.text.count("\n", 0, p) + 1
        raise StepError(code, f"{message} (line {line})")

    def next(self):
        """-> (kind, value) of the next significant token; ('eof', None) at the end."""
        text, n = self.text, len(self.text)
        while True:
            if self.pos >= n:
                return "eof", None
            m = _TOKEN.match(text, self.pos)
            if m is None:
                if text[self.pos] == "'":
                    self.fail("unterminated string")
                self.fail(f"unexpected character {text[self.pos]!r}")
            kind = m.lastgroup
            start = self.pos
            self.pos = m.end()
            if kind == "ws":
                continue
            if kind == "comment":
                end = text.find("*/", self.pos)
                if end < 0:
                    self.fail("unterminated comment", start)
                self.pos = end + 2
                continue
            tok = m.group()
            if kind == "string":
                if len(tok) - 2 > self.max_string:
                    self.fail(f"a string is longer than {self.max_string} characters", start, "bim.limits_exceeded")
                return "value", decode_string(tok[1:-1])
            if kind == "ref":
                return "value", Ref(int(tok[1:]))
            if kind == "enum":
                return "value", Enum(tok[1:-1].upper())
            if kind == "real":
                try:
                    return "value", float(tok)
                except (ValueError, OverflowError):
                    self.fail("unreadable number", start)
            if kind == "int":
                if len(tok) > 40:
                    self.fail("unreadable number", start)
                return "value", int(tok)
            if kind == "kw":
                return "kw", tok.upper()
            if kind == "binary":
                self.fail("binary values are not supported", start)
            if tok == "$":
                return "value", None
            if tok == "*":
                return "value", DERIVED
            return tok, None

    def expect(self, kind: str, value=None):
        k, v = self.next()
        if k != kind or (value is not None and v != value):
            want = value or kind
            self.fail(f"expected {want!r}")
        return v

    def params(self) -> list:
        """The parameter list after an opening '(' (already consumed), up to its closing ')'. No recursion."""
        stack: list = []
        cur: list = []
        need_value, after_comma = True, False
        while True:
            kind, val = self.next()
            if need_value:
                if kind == "value":
                    cur.append(val)
                    need_value = after_comma = False
                    continue
                if kind == "(" or kind == "kw":
                    if kind == "kw":
                        self.expect("(")
                    if len(stack) + 1 >= self.max_depth:
                        self.fail(f"lists are nested deeper than {self.max_depth}", code="bim.limits_exceeded")
                    stack.append((cur, val if kind == "kw" else None))
                    cur = []
                    after_comma = False
                    continue
                if kind != ")" or after_comma:
                    self.fail("expected a value")
            elif kind == ",":
                need_value = after_comma = True
                continue
            elif kind != ")":
                self.fail("expected ',' or ')'")
            # a ')' closes the current list
            if not stack:
                return cur
            parent, name = stack.pop()
            parent.append(Typed(name, cur) if name else cur)
            cur = parent
            need_value = after_comma = False

    def run(self) -> StepFile:
        text = self.text
        if not text.startswith(MAGIC):
            raise StepError("bim.not_step", "the file does not start with 'ISO-10303-21;'")
        self.pos = len(MAGIC)
        self.expect("kw", "HEADER")
        self.expect(";")
        header: dict = {}
        while True:
            name = self.expect("kw")
            if name == "ENDSEC":
                self.expect(";")
                break
            self.expect("(")
            if name in header:
                self.fail(f"header entity {name} appears twice")
            header[name] = self.params()
            self.expect(";")
            if len(header) > 64:
                self.fail("too many header entities", code="bim.limits_exceeded")
        self.expect("kw", "DATA")
        self.expect(";")
        entities: dict = {}
        while True:
            kind, val = self.next()
            if kind == "kw" and val == "ENDSEC":
                self.expect(";")
                break
            if kind != "value" or not isinstance(val, Ref):
                self.fail("expected an entity instance '#n=' or ENDSEC")
            if val.id in entities:
                self.fail(f"entity #{val.id} is defined twice")
            if len(entities) >= self.max_entities:
                self.fail(f"more than {self.max_entities} entity instances", code="bim.limits_exceeded")
            self.expect("=")
            kind2, name = self.next()
            if kind2 == "kw":
                self.expect("(")
                entities[val.id] = Entity(val.id, name, self.params())
            elif kind2 == "(":                       # a complex (external mapping) instance: kept, never interpreted
                parts = []
                while True:
                    k3, n3 = self.next()
                    if k3 == ")":
                        break
                    if k3 != "kw":
                        self.fail("malformed complex entity instance")
                    self.expect("(")
                    parts.append(Typed(n3, self.params()))
                    if len(parts) > 64:
                        self.fail("too many partial entities in a complex instance", code="bim.limits_exceeded")
                entities[val.id] = Entity(val.id, "(COMPLEX)", parts)
            else:
                self.fail("expected an entity type name")
            self.expect(";")
        rest_start = self.pos
        # END-ISO-10303-21; is not made of this grammar's tokens: compare it as text (comments / blanks allowed before)
        while True:
            rest = text[self.pos:].lstrip(" \t\r\n\f")
            self.pos = len(text) - len(rest)
            if rest.startswith("/*"):
                end = text.find("*/", self.pos)
                if end < 0:
                    self.fail("unterminated comment")
                self.pos = end + 2
                continue
            break
        if not rest.startswith(END):
            self.fail("the file does not end with 'END-ISO-10303-21;' (truncated, or more than one DATA section)",
                      rest_start)
        if rest[len(END):].strip(" \t\r\n\f"):
            self.fail("content after 'END-ISO-10303-21;'", self.pos + len(END))
        for required in ("FILE_DESCRIPTION", "FILE_NAME", "FILE_SCHEMA"):
            if required not in header:
                raise StepError("bim.parse_error", f"the HEADER section has no {required}")
        return StepFile(header, entities)


def parse(text: str, *, max_entities: int = MAX_ENTITIES, max_depth: int = MAX_DEPTH,
          max_string: int = MAX_STRING) -> StepFile:
    """`text`: the whole file, starting at 'ISO-10303-21;'. Raises StepError (code bim.not_step / bim.parse_error /
    bim.limits_exceeded)."""
    return _Parser(text, max_entities, max_depth, max_string).run()


def iter_refs(args):
    """Every Ref inside a parameter list, at any depth (iterative)."""
    stack = [args]
    while stack:
        cur = stack.pop()
        for v in cur:
            if isinstance(v, Ref):
                yield v
            elif isinstance(v, list):
                stack.append(v)
            elif isinstance(v, Typed):
                stack.append(v.args)
