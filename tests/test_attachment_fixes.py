"""Fork: attachment fixes after the third QwenWork test round (12-21).

- Tencent Exmail ignores ``HEADER Content-Type`` in SEARCH, so has_attachment is
  checked on each candidate's Content-Type header (bounded).
- Attachment names shaped like an email address are masked by QwenWork, so
  ``#N`` picks the Nth listed attachment.
- Saved attachment files are pruned after a day.
"""

from __future__ import annotations

import asyncio
import os
import time
from datetime import UTC, datetime
from email.mime.application import MIMEApplication
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.parser import BytesParser
from email.policy import default
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mcp_email_server import agent_cli
from mcp_email_server.application.metadata import MetadataQueryTooBroadError
from mcp_email_server.config import EmailServer
from mcp_email_server.emails import classic
from mcp_email_server.emails.classic import EmailClient, _content_type_suggests_attachment

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


@pytest.fixture
def client() -> EmailClient:
    server = EmailServer(user_name="u", password="p", host="imap.example.com", port=993, use_ssl=True)
    return EmailClient(server, sender="U <u@example.com>")


def _imap(uids: bytes) -> AsyncMock:
    imap = AsyncMock()
    imap._client_task = asyncio.Future()
    imap._client_task.set_result(None)
    imap.wait_hello_from_server = AsyncMock()
    imap.login = AsyncMock(return_value=MagicMock(result="OK", lines=[]))
    imap.select = AsyncMock(return_value=("OK", []))
    imap.uid_search = AsyncMock(return_value=("OK", [uids]))
    imap.logout = AsyncMock()
    return imap


def _row(uid: str) -> dict[str, object]:
    return {
        "email_id": uid,
        "subject": f"S{uid}",
        "from": "a@example.com",
        "to": [],
        "date": datetime(2024, 1, int(uid), tzinfo=UTC),
        "attachments": [],
    }


@pytest.mark.parametrize(
    ("content_type", "expected"),
    [
        ("multipart/mixed", True),
        ("application/pdf", True),
        ("image/png", True),
        ("multipart/alternative", False),
        ("multipart/related", False),
        ("text/plain", False),
        ("text/html", False),
        ("message/rfc822", False),
    ],
)
def test_content_type_heuristic(content_type: str, expected: bool) -> None:
    assert _content_type_suggests_attachment(content_type) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("wanted", "expected_uids"), [(True, ["3", "1"]), (False, ["2"])])
async def test_has_attachment_is_checked_locally_when_the_server_ignores_it(
    client: EmailClient, wanted: bool, expected_uids: list[str]
) -> None:
    imap = _imap(b"1 2 3")  # the server returned the whole folder
    types = {"1": "multipart/mixed", "2": "multipart/alternative", "3": "application/pdf"}
    dates = {uid: datetime(2024, 1, int(uid), tzinfo=UTC) for uid in types}
    with (
        patch.object(client, "imap_class", return_value=imap),
        patch.object(client, "_batch_fetch_content_types", AsyncMock(return_value=types)) as fetch_types,
        patch.object(client, "_batch_fetch_dates", AsyncMock(return_value=dates)),
        patch.object(
            client, "_batch_fetch_headers", AsyncMock(side_effect=lambda _i, uids, **_k: {u: _row(u) for u in uids})
        ),
    ):
        total, emails = await client.get_emails_metadata(page=1, page_size=10, has_attachment=wanted)

    assert total == len(expected_uids)
    assert [email["email_id"] for email in emails] == expected_uids
    fetch_types.assert_awaited_once()


@pytest.mark.asyncio
async def test_has_attachment_checks_only_messages_inside_the_date_range(client: EmailClient) -> None:
    imap = _imap(b"1 2 3")
    dates = {
        "1": datetime(2024, 1, 1, tzinfo=UTC),
        "2": datetime(2024, 3, 1, tzinfo=UTC),
        "3": datetime(2024, 3, 2, tzinfo=UTC),
    }
    fetch_types = AsyncMock(return_value={"2": "multipart/mixed", "3": "text/plain"})
    with (
        patch.object(client, "imap_class", return_value=imap),
        patch.object(client, "_batch_fetch_content_types", fetch_types),
        patch.object(client, "_batch_fetch_dates", AsyncMock(return_value=dates)),
        patch.object(
            client, "_batch_fetch_headers", AsyncMock(side_effect=lambda _i, uids, **_k: {u: _row(u) for u in uids})
        ),
    ):
        total, emails = await client.get_emails_metadata(
            page=1, page_size=10, has_attachment=True, since=datetime(2024, 2, 1, tzinfo=UTC)
        )

    assert (total, [email["email_id"] for email in emails]) == (1, ["2"])
    assert fetch_types.await_args.args[1] == ["2", "3"]


@pytest.mark.asyncio
async def test_has_attachment_over_the_cap_is_too_broad(client: EmailClient) -> None:
    imap = _imap(b"1 2 3")
    dates = {uid: datetime(2024, 1, int(uid), tzinfo=UTC) for uid in ("1", "2", "3")}
    fetch_types = AsyncMock()
    with (
        patch.object(classic, "ATTACHMENT_CHECK_MAX_MESSAGES", 2),
        patch.object(client, "imap_class", return_value=imap),
        patch.object(client, "_batch_fetch_content_types", fetch_types),
        patch.object(client, "_batch_fetch_dates", AsyncMock(return_value=dates)),
        pytest.raises(MetadataQueryTooBroadError, match="has_attachment needs a per-message check"),
    ):
        await client.get_emails_metadata(page=1, page_size=10, has_attachment=True)
    fetch_types.assert_not_awaited()


@pytest.mark.asyncio
async def test_content_types_are_read_from_the_header_fetch(client: EmailClient) -> None:
    imap = AsyncMock()
    imap.uid = AsyncMock(
        return_value=(
            "OK",
            [
                b"1 FETCH (UID 7 BODY[HEADER.FIELDS (CONTENT-TYPE)] {40}",
                bytearray(b'Content-Type: multipart/mixed; b="x"\r\n\r\n'),
                b")",
                b"2 FETCH (UID 9 BODY[HEADER.FIELDS (CONTENT-TYPE)] {26}",
                bytearray(b"Content-Type: text/plain\r\n\r\n"),
                b")",
            ],
        )
    )

    assert await client._batch_fetch_content_types(imap, ["7", "9"]) == {
        "7": "multipart/mixed",
        "9": "text/plain",
    }


def _message_with_inline_images() -> object:
    message = MIMEMultipart("mixed")
    message.attach(MIMEText("body", "plain"))
    for name in ("1a2b3c4d@5e6f.png", "9f8e7d6c@5b4a.png"):
        image = MIMEImage(PNG, "png")
        image.add_header("Content-Disposition", "inline", filename=name)
        message.attach(image)
    report = MIMEApplication(b"%PDF-1.4", "pdf")
    report.add_header("Content-Disposition", "attachment", filename="report.pdf")
    message.attach(report)
    return BytesParser(policy=default).parsebytes(message.as_bytes())


def test_hash_number_picks_the_listed_attachment(client: EmailClient) -> None:
    message = _message_with_inline_images()
    assert client._find_attachment_part(message, "#2").get_filename() == "9f8e7d6c@5b4a.png"
    assert client._find_attachment_part(message, "#3").get_filename() == "report.pdf"
    assert client._find_attachment_part(message, " #1 ").get_filename() == "1a2b3c4d@5e6f.png"
    assert client._find_attachment_part(message, "#4") is None
    assert client._find_attachment_part(message, "#0") is None
    # A masked name (what QwenWork hands back) still does not match anything.
    assert client._find_attachment_part(message, "qzkw@xyz.abc") is None


def test_a_real_attachment_named_like_a_number_wins(client: EmailClient) -> None:
    message = MIMEMultipart("mixed")
    message.attach(MIMEText("body", "plain"))
    for name in ("a.pdf", "#1"):
        part = MIMEApplication(b"x", "octet-stream")
        part.add_header("Content-Disposition", "attachment", filename=name)
        message.attach(part)
    parsed = BytesParser(policy=default).parsebytes(message.as_bytes())
    assert client._find_attachment_part(parsed, "#1").get_filename() == "#1"


def test_old_saved_attachments_are_pruned(tmp_path) -> None:
    old = tmp_path / "old"
    new = tmp_path / "new"
    for folder in (old, new):
        folder.mkdir()
        (folder / "file.pdf").write_bytes(b"x")
    stale = time.time() - 2 * agent_cli.ATTACHMENT_KEEP_SECONDS
    os.utime(old, (stale, stale))

    agent_cli.prune_saved_attachments(tmp_path)

    assert not old.exists()
    assert (new / "file.pdf").exists()


def test_pruning_a_missing_folder_is_quiet(tmp_path) -> None:
    agent_cli.prune_saved_attachments(tmp_path / "absent")


def test_has_attachment_too_broad_gets_its_own_hint() -> None:
    payload = agent_cli._failure("query_too_broad: has_attachment needs a per-message check; 900 messages exceed 300")
    assert "--since" in str(payload["hint"])
    assert "300" in str(payload["hint"])


# ------------------------------------------------------ has_attachment in the header index


def _index_email(uid: int, *, has_attachment: bool | None) -> dict[str, object]:
    date = datetime(2026, 7, 22, 4, uid, tzinfo=UTC)
    email: dict[str, object] = {
        "email_id": str(uid),
        "message_id": f"<{uid}@example.test>",
        "subject": f"Subject {uid}",
        "from": "sender@example.test",
        "to": ["user@example.test"],
        "date": date,
        "attachments": [],
        "_internal_date": date,
        "_flags": [],
    }
    if has_attachment is not None:
        email["has_attachment"] = has_attachment
    return email


def _index_account():
    from pydantic import SecretStr

    from mcp_email_server.config import EmailSettings

    return EmailSettings(
        account_name="work",
        full_name="Work User",
        email_address="user@example.test",
        incoming=EmailServer(
            user_name="user@example.test", password=SecretStr("x"), host="imap.example.test", port=993
        ),
    )


def test_parsed_headers_record_whether_attachments_exist(client: EmailClient) -> None:
    mixed = b'Subject: a\r\nContent-Type: multipart/mixed; boundary="b"\r\n\r\n'
    plain = b"Subject: b\r\nContent-Type: multipart/alternative; boundary=b\r\n\r\n"
    assert client._parse_headers("1", mixed)["has_attachment"] is True
    assert client._parse_headers("2", plain)["has_attachment"] is False


def test_index_keeps_has_attachment_and_leaves_unknown_rows_without_it(tmp_path) -> None:
    from mcp_email_server.metadata_index import MetadataIndex

    index = MetadataIndex(tmp_path / "private" / "operational.sqlite3", "legacy")
    account_id = index.resolve_operational_account(_index_account())
    emails = [
        _index_email(1, has_attachment=True),
        _index_email(2, has_attachment=False),
        _index_email(3, has_attachment=None),
    ]
    index.write_snapshot(
        account_id,
        "INBOX",
        delimiter="/",
        attributes=[],
        uidvalidity=10,
        uidnext=4,
        message_count=3,
        emails=emails,
        complete=True,
        observed_at=datetime(2026, 7, 22, tzinfo=UTC),
    )

    snapshot = index.read_complete(account_id, "INBOX", uidvalidity=10, uidnext=4, message_count=3)
    assert snapshot is not None
    rows = {email["email_id"]: email for email in snapshot.emails}
    assert rows["1"]["has_attachment"] is True
    assert rows["2"]["has_attachment"] is False
    assert "has_attachment" not in rows["3"]


def test_legacy_v7_index_upgrades_to_v8_and_keeps_rows(tmp_path) -> None:
    import sqlite3
    from contextlib import closing

    import mcp_email_server.managed as managed_module
    from mcp_email_server.metadata_index import MetadataIndex
    from mcp_email_server.windows_security import ensure_private_parent, harden_private_file

    parent = tmp_path / "private"
    ensure_private_parent(parent / "placeholder") if os.name == "nt" else parent.mkdir(mode=0o700)
    path = parent / "old.sqlite3"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(managed_module._OPERATIONAL_DATABASE_SCHEMA_V7)
        connection.execute("INSERT INTO schema_metadata VALUES (1, 7)")
        connection.execute("INSERT INTO operational_account VALUES ('account', 'legacy', 'source', '2026-07-22')")
        connection.execute(
            "INSERT INTO mailbox_projection VALUES ('mailbox', 'account', 'INBOX', '/', '[]', 77, '2026-07-22')"
        )
        connection.execute(
            """INSERT INTO message_metadata_projection VALUES (
               'mailbox', 77, 12, '<12@example.test>', 'Subject', 'sender@example.test',
               '["to@example.test"]', '2026-07-22T04:00:00+00:00', '2026-07-22T04:00:00+00:00',
               '[]', '[]', '2026-07-22T04:00:00+00:00', '["to@example.test"]')"""
        )
        connection.commit()
    if os.name == "nt":
        harden_private_file(path)
    else:
        path.chmod(0o600)

    MetadataIndex(path, "legacy").ensure_ready()

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT version FROM schema_metadata").fetchone()[0] == 8
        assert connection.execute("SELECT uid, has_attachment FROM message_metadata_projection").fetchall() == [
            (12, None)
        ]


def test_managed_v8_catalog_upgrades_to_v9(tmp_path) -> None:
    import sqlite3
    from contextlib import closing

    from mcp_email_server.managed import SCHEMA_VERSION, ManagedCatalog
    from mcp_email_server.windows_security import ensure_private_parent

    parent = tmp_path / "private"
    ensure_private_parent(parent / "placeholder") if os.name == "nt" else parent.mkdir(mode=0o700)
    catalog = ManagedCatalog.initialize(parent / "catalog.sqlite3")
    path = catalog.path
    revision = catalog.catalog_revision()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("ALTER TABLE message_metadata_projection DROP COLUMN has_attachment")
        connection.execute("UPDATE schema_metadata SET version = 8")

    assert catalog.catalog_revision() == revision
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT version FROM schema_metadata").fetchone()[0] == SCHEMA_VERSION == 9
        columns = {row[1] for row in connection.execute("PRAGMA table_info(message_metadata_projection)")}
    assert "has_attachment" in columns


# ------------------------------------------------------ local search by has_attachment


def _search_row(uid: str, subject: str, has_attachment: bool | None) -> dict[str, object]:
    row: dict[str, object] = {
        "email_id": uid,
        "message_id": f"<{uid}@example.test>",
        "subject": subject,
        "from": "allowed@example.test",
        "to": ["user@example.test"],
        "date": datetime(2026, 7, 22, tzinfo=UTC),
        "attachments": [],
        "_flags": [],
        "_internal_date": datetime(2026, 7, 22, tzinfo=UTC),
    }
    if has_attachment is not None:
        row["has_attachment"] = has_attachment
    return row


def _local_service():
    from tests.test_netease_imap_search import _service

    return _service("imap.exmail.qq.com", "local")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ({"has_attachment": True}, ["3", "1"]),
        ({"has_attachment": False}, ["2"]),
        ({"has_attachment": True, "subject": "报价"}, ["3"]),
    ],
)
async def test_local_search_filters_on_the_indexed_attachment_flag(query, expected) -> None:
    from mcp_email_server.application.metadata import ListEmailMetadataQuery

    service, provider, projection = _local_service()
    projection.read_complete.return_value = [
        _search_row("3", "报价单", True),
        _search_row("2", "报价 纯文字", False),
        _search_row("1", "合同", True),
    ]

    response = await service.execute(ListEmailMetadataQuery(account_name="work", **query))

    assert [email.email_id for email in response.emails] == expected
    provider.list_metadata.assert_not_awaited()


@pytest.mark.asyncio
async def test_rows_indexed_before_the_flag_existed_are_read_again() -> None:
    from mcp_email_server.application.metadata import ListEmailMetadataQuery, MailboxMetadataSnapshot, MailboxState
    from mcp_email_server.emails.models import MailboxInfo

    service, provider, projection = _local_service()
    projection.read_complete.return_value = [_search_row("2", "old", None), _search_row("1", "old", None)]
    provider.mailbox_snapshot.return_value = MailboxMetadataSnapshot(
        state=MailboxState(77, 13, 2),
        mailbox=MailboxInfo(name="INBOX", delimiter="", flags=[]),
        emails=(_search_row("2", "old", False), _search_row("1", "old", True)),
        complete=True,
        observed_at=datetime(2026, 7, 22, tzinfo=UTC),
    )

    response = await service.execute(ListEmailMetadataQuery(account_name="work", has_attachment=True))

    assert [email.email_id for email in response.emails] == ["1"]
    provider.mailbox_snapshot.assert_awaited_once()
    provider.list_metadata.assert_not_awaited()


@pytest.mark.asyncio
async def test_has_attachment_with_dates_still_goes_to_the_provider() -> None:
    from mcp_email_server.application.metadata import ListEmailMetadataQuery

    service, provider, _projection = _local_service()
    await service.execute(
        ListEmailMetadataQuery(account_name="work", has_attachment=True, since=datetime(2026, 7, 1, tzinfo=UTC))
    )
    provider.list_metadata.assert_awaited_once()


# ------------------------------------------------------ sent copy on Tencent Exmail


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["imap.exmail.qq.com", "IMAP.EXMAIL.QQ.COM.", "hwimap.exmail.qq.com"])
async def test_tencent_exmail_keeps_its_own_sent_copy(host: str) -> None:
    from email.mime.text import MIMEText as _Text

    from mcp_email_server.adapters.mutations import ClassicMutationProvider
    from mcp_email_server.application.mutations import SentCopyMutationOutcome

    handler = MagicMock()
    handler.save_to_sent = True
    handler.email_settings.incoming.host = host
    handler.incoming_client.append_to_sent_with_outcome = AsyncMock()

    outcome = await ClassicMutationProvider(handler).save_sent_copy(_Text("body"), ())

    assert outcome == SentCopyMutationOutcome("skipped", detail="provider-saves-sent")
    handler.incoming_client.append_to_sent_with_outcome.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["imap.qq.com", "imap.example.test", "notexmail.qq.com"])
async def test_other_servers_still_get_a_sent_copy(host: str) -> None:
    from email.mime.text import MIMEText as _Text

    from mcp_email_server.adapters.mutations import ClassicMutationProvider
    from mcp_email_server.application.mutations import SentCopyMutationOutcome

    appended = SentCopyMutationOutcome("succeeded", "Sent", "append")
    handler = MagicMock()
    handler.save_to_sent = True
    handler.email_settings.incoming.host = host
    handler.sent_folder_name = "Sent"
    handler.incoming_client.append_to_sent_with_outcome = AsyncMock(return_value=appended)

    assert await ClassicMutationProvider(handler).save_sent_copy(_Text("body"), ()) is appended


@pytest.mark.asyncio
async def test_send_result_names_the_server_kept_sent_copy() -> None:
    from mcp_email_server.app import send_email
    from mcp_email_server.application.mutations import (
        SendMutationOutcome,
        SentCopyMutationOutcome,
        TargetMutationOutcome,
    )

    command_handler = AsyncMock(
        return_value=SendMutationOutcome(
            (TargetMutationOutcome("recipient@example.test", "succeeded"),),
            SentCopyMutationOutcome("skipped", detail="provider-saves-sent"),
        )
    )
    with patch("mcp_email_server.app.send_email_command", command_handler):
        result = await send_email("test", ["recipient@example.test"], "Subject", "body")

    # A copy the server kept itself is a plain success, not a "sent-copy: failed".
    assert result == "Email sent successfully to recipient@example.test"
