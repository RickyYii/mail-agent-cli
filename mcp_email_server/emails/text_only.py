"""Fork: read a large email without downloading its attachments.

Reading an email used to fetch the whole message (``BODY.PEEK[]``). One email with
an 11 MB attachment took 30-45 seconds behind a slow link, and a few of those in one
call hit the provider timeout. For a large multipart message we instead ask the
server for its structure (BODYSTRUCTURE, under 1 KB), fetch every part's MIME header
plus the body text parts only, and rebuild a message whose attachment parts keep
their headers (so names still list) but carry no data. The normal parser then reads
it exactly as it reads a full message.

Anything this module does not fully understand (single-part roots, encapsulated
messages, signed or encrypted containers, odd server responses) returns ``None`` and
the caller fetches the whole message as before.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

# Below this size a full fetch costs about the same as the extra round trip.
TEXT_ONLY_MIN_BYTES = 512 * 1024
OUTLINE_FETCH = "(RFC822.SIZE FLAGS BODYSTRUCTURE)"

_UNSUPPORTED_MULTIPART = {"signed", "encrypted"}
_UNSUPPORTED_LEAF = {"application/pkcs7-mime", "application/x-pkcs7-mime", "application/pgp-encrypted"}
_TEXT_BODY_SUBTYPES = {"plain", "html", "calendar", "enriched", "rtf"}
_MAX_DEPTH = 32
_MAX_PARTS = 500

_TOKEN = re.compile(rb'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|\{(\d+)\}\s*\Z|([^\s()"]+))')


class _Atom(bytes):
    """An unquoted IMAP atom, kept apart from quoted strings and literals."""


class _Open:
    pass


class _Close:
    pass


_OPEN = _Open()
_CLOSE = _Close()


class OutlineError(ValueError):
    pass


def _line_tokens(item: bytes, data: Sequence[object], index: int, tokens: list[object]) -> int:
    """Tokenize one response line; return the index after any literal it consumed."""
    position = 0
    while item[position:].strip():
        match = _TOKEN.match(item, position)
        if match is None:
            raise OutlineError("unparseable IMAP response")
        position = match.end()
        opened, closed, quoted, literal_size, atom = match.groups()
        if opened:
            tokens.append(_OPEN)
        elif closed:
            tokens.append(_CLOSE)
        elif quoted is not None:
            tokens.append(re.sub(rb"\\(.)", rb"\1", quoted))
        elif literal_size is not None:
            literal = data[index] if index < len(data) else None
            if not isinstance(literal, bytes | bytearray) or len(literal) != int(literal_size):
                raise OutlineError("IMAP literal is missing or truncated")
            tokens.append(bytes(literal))
            index += 1
        else:
            tokens.append(None if atom.upper() == b"NIL" else _Atom(atom))
    return index


def _tokens(data: Sequence[object]) -> list[object]:
    """Tokenize an aioimaplib response, splicing each literal in where its {n} marker was."""
    tokens: list[object] = []
    index = 0
    while index < len(data):
        item = data[index]
        index += 1
        if isinstance(item, bytearray):
            tokens.append(bytes(item))
        elif isinstance(item, bytes):
            index = _line_tokens(item, data, index, tokens)
    return tokens


def _nest(tokens: list[object]) -> list[object]:
    """Turn the flat token list into nested Python lists."""
    root: list[object] = []
    stack = [root]
    for token in tokens:
        if token is _OPEN:
            child: list[object] = []
            stack[-1].append(child)
            stack.append(child)
            if len(stack) > _MAX_DEPTH * 4:
                raise OutlineError("IMAP response nests too deeply")
        elif token is _CLOSE:
            if len(stack) == 1:
                raise OutlineError("unbalanced IMAP response")
            stack.pop()
        else:
            stack[-1].append(token)
    if len(stack) != 1:
        raise OutlineError("unbalanced IMAP response")
    return root


def _fetch_items(data: Sequence[object], uid: str) -> dict[str, object]:
    """Return the FETCH attribute list that belongs to ``uid``."""
    nested = _nest(_tokens(data))
    for position, value in enumerate(nested):
        if not (isinstance(value, _Atom) and value.upper() == b"FETCH"):
            continue
        if position + 1 >= len(nested) or not isinstance(nested[position + 1], list):
            continue
        attributes = nested[position + 1]
        if not isinstance(attributes, list):
            continue
        items: dict[str, object] = {}
        for key, item in zip(attributes[::2], attributes[1::2], strict=False):
            if isinstance(key, bytes):
                items[key.decode("ascii", "replace").upper()] = item
        if _text(items.get("UID")) == uid:
            return items
    raise OutlineError("FETCH response for the UID is missing")


def _text(value: object) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else ""


def _params(value: object) -> dict[str, str]:
    if not isinstance(value, list):
        return {}
    return {_text(key).lower(): _text(item) for key, item in zip(value[::2], value[1::2], strict=False)}


@dataclass
class Part:
    section: str
    maintype: str
    subtype: str
    params: dict[str, str] = field(default_factory=dict)
    size: int = 0
    disposition: str = ""
    disposition_params: dict[str, str] = field(default_factory=dict)
    children: list[Part] = field(default_factory=list)

    @property
    def multipart(self) -> bool:
        return self.maintype == "multipart"

    def walk(self) -> list[Part]:
        parts: list[Part] = [self]
        for child in self.children:
            parts.extend(child.walk())
        return parts

    @property
    def is_text_body(self) -> bool:
        if self.maintype != "text" or self.subtype not in _TEXT_BODY_SUBTYPES:
            return False
        if self.disposition == "attachment":
            return False
        return not (self.disposition_params.get("filename") or self.params.get("name"))


def _part(value: object, section: str, depth: int = 0) -> Part:
    if depth > _MAX_DEPTH or not isinstance(value, list) or not value:
        raise OutlineError("BODYSTRUCTURE is not a list")
    if isinstance(value[0], list):
        # Children come first, then the subtype, then the parameter list (also a list).
        count = 0
        while count < len(value) and isinstance(value[count], list):
            count += 1
        children_raw, rest = value[:count], value[count:]
        if not rest:
            raise OutlineError("multipart BODYSTRUCTURE is malformed")
        part = Part(section, "multipart", _text(rest[0]).lower(), _params(rest[1] if len(rest) > 1 else None))
        prefix = f"{section}." if section else ""
        part.children = [
            _part(child, f"{prefix}{number}", depth + 1) for number, child in enumerate(children_raw, start=1)
        ]
        return part
    if len(value) < 7:
        raise OutlineError("single-part BODYSTRUCTURE is too short")
    maintype, subtype = _text(value[0]).lower(), _text(value[1]).lower()
    size_text = _text(value[6])
    part = Part(section, maintype, subtype, _params(value[2]), int(size_text) if size_text.isdigit() else 0)
    if maintype == "message" and subtype in {"rfc822", "global"}:
        return part  # Rejected by the caller; encapsulated messages keep the full fetch.
    extension = 8 if maintype == "text" else 7
    disposition = value[extension + 1] if len(value) > extension + 1 else None
    if isinstance(disposition, list) and disposition:
        part.disposition = _text(disposition[0]).lower()
        part.disposition_params = _params(disposition[1] if len(disposition) > 1 else None)
    return part


@dataclass(frozen=True)
class Outline:
    size: int
    flags: tuple[str, ...]
    root: Part


def parse_outline(data: Sequence[object], uid: str) -> Outline:
    items = _fetch_items(data, uid)
    size_text = _text(items.get("RFC822.SIZE"))
    if not size_text.isdigit():
        raise OutlineError("RFC822.SIZE is missing")
    flags_raw = items.get("FLAGS")
    flags = tuple(_text(flag) for flag in flags_raw) if isinstance(flags_raw, list) else ()
    return Outline(int(size_text), flags, _part(items.get("BODYSTRUCTURE"), ""))


def text_only_supported(root: Part) -> bool:
    """Only plain multipart trees qualify; everything else keeps the full fetch."""
    if not root.multipart:
        return False
    parts = root.walk()
    if len(parts) > _MAX_PARTS:
        return False
    for part in parts:
        if part.multipart:
            if part.subtype in _UNSUPPORTED_MULTIPART or not part.params.get("boundary"):
                return False
            if not part.children:
                return False
        elif part.maintype == "message" or f"{part.maintype}/{part.subtype}" in _UNSUPPORTED_LEAF:
            return False
    return True


def wanted_sections(root: Part) -> tuple[str, ...]:
    """HEADER, every part's MIME header, and the content of the body text parts."""
    sections = ["HEADER"]
    for part in root.walk()[1:]:
        sections.append(f"{part.section}.MIME")
        if not part.multipart and part.is_text_body:
            sections.append(part.section)
    return tuple(sections)


def sections_fetch(sections: Sequence[str]) -> str:
    return "(" + " ".join(f"BODY.PEEK[{section}]" for section in sections) + ")"


def parse_sections(data: Sequence[object], uid: str, sections: Sequence[str]) -> dict[str, bytes]:
    items = _fetch_items(data, uid)
    found: dict[str, bytes] = {}
    for section in sections:
        value = items.get(f"BODY[{section}]".upper())
        if value is None and f"BODY[{section}]".upper() not in items:
            raise OutlineError("a requested section is missing")
        if value is not None and not isinstance(value, bytes):
            raise OutlineError("a requested section is not a string")
        found[section] = value or b""
    return found


def _header_block(value: bytes) -> bytes:
    stripped = value.rstrip(b"\r\n")
    return stripped + b"\r\n\r\n" if stripped else b"\r\n"


def render(root: Part, sections: dict[str, bytes]) -> bytes:
    """Rebuild the message; attachment parts keep their headers but no data."""

    def body(part: Part) -> bytes:
        if not part.multipart:
            return sections.get(part.section, b"")
        boundary = part.params["boundary"].encode("utf-8")
        out = bytearray()
        for child in part.children:
            out += b"--" + boundary + b"\r\n"
            out += _header_block(sections[f"{child.section}.MIME"])
            out += body(child)
            out += b"\r\n"
        out += b"--" + boundary + b"--\r\n"
        return bytes(out)

    return _header_block(sections["HEADER"]) + body(root)


def as_fetch_data(uid: str, flags: Sequence[str], raw: bytes) -> list[object]:
    """Shape the rebuilt message like a full ``BODY[]`` FETCH response."""
    marker = f"1 FETCH (UID {uid} FLAGS ({' '.join(flags)}) BODY[] {{{len(raw)}}}".encode()
    return [marker, bytearray(raw), b")"]
