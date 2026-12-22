"""Fork: large emails are read from their text parts without downloading attachments."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from mcp_email_server.config import EmailServer
from mcp_email_server.emails import text_only
from mcp_email_server.emails.classic import EmailClient

HEADER = (
    b"From: Sender <sender@example.test>\r\n"
    b"To: me@example.test\r\n"
    b"Subject: Quarterly report\r\n"
    b"Date: Thu, 1 Jan 2026 00:00:00 +0000\r\n"
    b"Message-ID: <report@example.test>\r\n"
    b"MIME-Version: 1.0\r\n"
    b'Content-Type: multipart/mixed; boundary="outer"\r\n\r\n'
)
ALT_MIME = b'Content-Type: multipart/alternative; boundary="inner"\r\n\r\n'
PLAIN_MIME = b'Content-Type: text/plain; charset="utf-8"\r\nContent-Transfer-Encoding: 7bit\r\n\r\n'
PLAIN = b"Please see the attached report."
HTML_MIME = b'Content-Type: text/html; charset="utf-8"\r\nContent-Transfer-Encoding: 7bit\r\n\r\n'
HTML = b"<p>Please see the <b>attached</b> report.</p>"
PDF_MIME = (
    b'Content-Type: application/pdf; name="report.pdf"\r\n'
    b"Content-Transfer-Encoding: base64\r\n"
    b'Content-Disposition: attachment; filename="report.pdf"\r\n\r\n'
)
PDF = b"QUJD" * 200_000  # 800 KB of base64

BODYSTRUCTURE = (
    b'((("TEXT" "PLAIN" ("CHARSET" "utf-8") NIL NIL "7BIT" 31 1 NIL NIL NIL NIL)'
    b'("TEXT" "HTML" ("CHARSET" "utf-8") NIL NIL "7BIT" 45 1 NIL NIL NIL NIL) "ALTERNATIVE" ("BOUNDARY" "inner") NIL NIL NIL)'
    b'("APPLICATION" "PDF" ("NAME" "report.pdf") NIL NIL "BASE64" 800000 NIL ("ATTACHMENT" ("FILENAME" "report.pdf")) NIL NIL)'
    b' "MIXED" ("BOUNDARY" "outer") NIL NIL NIL)'
)

SECTIONS = {
    "HEADER": HEADER,
    "1.MIME": ALT_MIME,
    "1.1.MIME": PLAIN_MIME,
    "1.1": PLAIN,
    "1.2.MIME": HTML_MIME,
    "1.2": HTML,
    "2.MIME": PDF_MIME,
}


def _full_message() -> bytes:
    inner = b"--inner\r\n" + PLAIN_MIME + PLAIN + b"\r\n--inner\r\n" + HTML_MIME + HTML + b"\r\n--inner--\r\n"
    return HEADER + b"--outer\r\n" + ALT_MIME + inner + b"\r\n--outer\r\n" + PDF_MIME + PDF + b"\r\n--outer--\r\n"


def _outline(size: int, structure: bytes = BODYSTRUCTURE) -> tuple[str, list[object]]:
    return "OK", [
        b"5 FETCH (UID 42 RFC822.SIZE " + str(size).encode() + b" FLAGS (\\Seen) BODYSTRUCTURE " + structure + b")",
        b"FETCH completed",
    ]


def _sections(sections: dict[str, bytes]) -> tuple[str, list[object]]:
    data: list[object] = []
    prefix = b"5 FETCH (UID 42"
    for name, value in sections.items():
        data.append(prefix + f" BODY[{name}] {{{len(value)}}}".encode())
        data.append(bytearray(value))
        prefix = b""
    data += [b")", b"FETCH completed"]
    return "OK", data


def _full(raw: bytes) -> tuple[str, list[object]]:
    return "OK", [f"5 FETCH (UID 42 FLAGS (\\Seen) BODY[] {{{len(raw)}}}".encode(), bytearray(raw), b")"]


@pytest.fixture
def client() -> EmailClient:
    return EmailClient(EmailServer(user_name="u", password="p", host="imap.example.test", port=993, use_ssl=True))


def _imap(mock_imap: AsyncMock, responses: dict[str, tuple[str, list[object]]]) -> AsyncMock:
    async def uid(command: str, email_id: str, what: str) -> tuple[str, list[object]]:
        assert command == "fetch" and email_id == "42"
        if what == text_only.OUTLINE_FETCH:
            return responses["outline"]
        if what == "(FLAGS BODY.PEEK[])":
            return responses["full"]
        return responses["sections"]

    mock_imap.uid = AsyncMock(side_effect=uid)
    mock_imap.protocol = None
    return mock_imap


async def _read(client: EmailClient, imap: AsyncMock) -> dict | None:
    with patch.object(client, "_connect_imap", AsyncMock(return_value=imap)):
        return await client.get_email_body_by_id("42")


@pytest.mark.asyncio
async def test_large_email_reads_text_without_attachment_data(client: EmailClient, mock_imap: AsyncMock) -> None:
    full = _full_message()
    imap = _imap(mock_imap, {"outline": _outline(len(full)), "sections": _sections(SECTIONS), "full": _full(full)})

    result = await _read(client, imap)
    fetched = [call.args[2] for call in imap.uid.call_args_list]
    expected = await _read(client, _imap(mock_imap, {"outline": _outline(100), "full": _full(full)}))

    assert result is not None and expected is not None
    for key in ("subject", "from", "to", "date", "body", "attachments", "message_id", "links"):
        assert result[key] == expected[key], key
    assert result["attachments"] == ["report.pdf"]
    assert "attached" in result["body"]
    assert result["_flags"] == ["\\Seen"]
    assert "(FLAGS BODY.PEEK[])" not in fetched
    assert "BODY.PEEK[2]" not in fetched[-1]


@pytest.mark.asyncio
async def test_small_email_keeps_the_full_fetch(client: EmailClient, mock_imap: AsyncMock) -> None:
    full = _full_message()
    imap = _imap(mock_imap, {"outline": _outline(text_only.TEXT_ONLY_MIN_BYTES - 1), "full": _full(full)})

    result = await _read(client, imap)

    assert result is not None and result["attachments"] == ["report.pdf"]
    assert [call.args[2] for call in imap.uid.call_args_list] == [text_only.OUTLINE_FETCH, "(FLAGS BODY.PEEK[])"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "structure",
    [
        # Signed and encrypted containers keep the full message for verification/decryption.
        b'(("TEXT" "PLAIN" NIL NIL NIL "7BIT" 3 1 NIL NIL NIL NIL)("APPLICATION" "PGP-SIGNATURE" NIL NIL NIL "7BIT" 3 NIL NIL NIL NIL) "SIGNED" ("BOUNDARY" "s") NIL NIL NIL)',
        # Encapsulated messages keep the full fetch.
        b'(("TEXT" "PLAIN" NIL NIL NIL "7BIT" 3 1 NIL NIL NIL NIL)("MESSAGE" "RFC822" NIL NIL NIL "7BIT" 900000 NIL ("TEXT" "PLAIN" NIL NIL NIL "7BIT" 3 1) 40 NIL NIL NIL NIL) "MIXED" ("BOUNDARY" "m") NIL NIL NIL)',
        # A single-part message has nothing to skip.
        b'("APPLICATION" "PDF" ("NAME" "a.pdf") NIL NIL "BASE64" 900000 NIL NIL NIL NIL)',
        # No boundary parameter: the parts cannot be framed again.
        b'(("TEXT" "PLAIN" NIL NIL NIL "7BIT" 3 1 NIL NIL NIL NIL) "MIXED" NIL NIL NIL NIL)',
        # Garbage.
        b"(((",
    ],
)
async def test_unsupported_structures_keep_the_full_fetch(
    client: EmailClient, mock_imap: AsyncMock, structure: bytes
) -> None:
    full = _full_message()
    imap = _imap(mock_imap, {"outline": _outline(len(full), structure), "full": _full(full)})

    result = await _read(client, imap)

    assert result is not None and result["attachments"] == ["report.pdf"]
    assert imap.uid.call_args_list[-1].args[2] == "(FLAGS BODY.PEEK[])"


@pytest.mark.asyncio
async def test_missing_section_falls_back_to_the_full_fetch(client: EmailClient, mock_imap: AsyncMock) -> None:
    full = _full_message()
    partial = {key: value for key, value in SECTIONS.items() if key != "1.1"}
    imap = _imap(mock_imap, {"outline": _outline(len(full)), "sections": _sections(partial), "full": _full(full)})

    result = await _read(client, imap)

    assert result is not None and "attached" in result["body"]
    assert imap.uid.call_args_list[-1].args[2] == "(FLAGS BODY.PEEK[])"


def test_wanted_sections_skip_attachment_content() -> None:
    outline = text_only.parse_outline(_outline(10**6)[1], "42")

    assert text_only.text_only_supported(outline.root)
    assert text_only.wanted_sections(outline.root) == (
        "HEADER",
        "1.MIME",
        "1.1.MIME",
        "1.1",
        "1.2.MIME",
        "1.2",
        "2.MIME",
    )


def test_text_attachment_is_not_fetched() -> None:
    structure = (
        b'(("TEXT" "PLAIN" NIL NIL NIL "7BIT" 3 1 NIL NIL NIL NIL)'
        b'("TEXT" "PLAIN" ("NAME" "log.txt") NIL NIL "7BIT" 900000 9 NIL ("ATTACHMENT" ("FILENAME" "log.txt")) NIL NIL)'
        b' "MIXED" ("BOUNDARY" "m") NIL NIL NIL)'
    )
    outline = text_only.parse_outline(_outline(10**6, structure)[1], "42")

    assert text_only.wanted_sections(outline.root) == ("HEADER", "1.MIME", "1", "2.MIME")


def test_tokens_splice_literals_and_unescape_quotes() -> None:
    filename = "报告.pdf".encode()
    data = [
        b'7 FETCH (UID 42 RFC822.SIZE 9 FLAGS () BODYSTRUCTURE (("TEXT" "PLAIN" NIL NIL "say \\"hi\\"" "7BIT" 3 1 NIL NIL NIL NIL)'
        b'("APPLICATION" "PDF" ("NAME" {' + str(len(filename)).encode() + b"}",
        bytearray(filename),
        b') NIL NIL "BASE64" 5 NIL NIL NIL NIL) "MIXED" ("BOUNDARY" "b") NIL NIL NIL))',
    ]

    outline = text_only.parse_outline(data, "42")

    assert outline.size == 9 and outline.flags == ()
    assert outline.root.children[1].params == {"name": "报告.pdf"}


def test_outline_for_another_uid_is_rejected() -> None:
    with pytest.raises(text_only.OutlineError):
        text_only.parse_outline(_outline(10**6)[1], "43")
