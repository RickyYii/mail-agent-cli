"""Fork: several body reads in one call share one IMAP login."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from mcp_email_server.config import EmailServer
from mcp_email_server.emails.classic import EmailClient


def _raw(uid: str) -> bytes:
    return f"Date: Thu, 1 Jan 2026 00:00:00 +0000\r\nFrom: a@example.test\r\nSubject: S{uid}\r\n\r\nbody {uid}\r\n".encode()


def _fetch_ok(uid: str) -> tuple[str, list[object]]:
    raw = _raw(uid)
    return "OK", [f"1 FETCH (UID {uid} BODY[] {{{len(raw)}}}".encode(), bytearray(raw), b")"]


@pytest.fixture
def client() -> EmailClient:
    server = EmailServer(user_name="u", password="p", host="imap.example.test", port=993, use_ssl=True)
    return EmailClient(server, sender="u@example.test")


def _imap(mock_imap: AsyncMock) -> AsyncMock:
    async def uid(command: str, email_id: str, _format: str) -> tuple[str, list[object]]:
        assert command == "fetch"
        return _fetch_ok(email_id)

    mock_imap.uid = AsyncMock(side_effect=uid)
    mock_imap.protocol = None
    return mock_imap


@pytest.mark.asyncio
async def test_reads_in_one_session_share_one_login(client: EmailClient, mock_imap: AsyncMock) -> None:
    imap = _imap(mock_imap)
    connect = AsyncMock(return_value=imap)
    with patch.object(client, "_connect_imap", connect):
        async with client.shared_read_session():
            first = await client.get_email_body_by_id("1")
            second = await client.get_email_body_by_id("2")

    assert first is not None and first["subject"] == "S1"
    assert second is not None and second["subject"] == "S2"
    connect.assert_awaited_once()
    imap.login.assert_awaited_once()
    imap.select.assert_awaited_once()


@pytest.mark.asyncio
async def test_session_reselects_only_when_the_mailbox_changes(client: EmailClient, mock_imap: AsyncMock) -> None:
    imap = _imap(mock_imap)
    with patch.object(client, "_connect_imap", AsyncMock(return_value=imap)):
        async with client.shared_read_session():
            await client.get_email_body_by_id("1", "INBOX")
            await client.get_email_body_by_id("2", "INBOX")
            await client.get_email_body_by_id("3", "Archive")

    assert [call.args[0] for call in imap.select.await_args_list] == ['"INBOX"', '"Archive"']


@pytest.mark.asyncio
async def test_failed_read_starts_the_next_email_on_a_new_connection(client: EmailClient, mock_imap: AsyncMock) -> None:
    imap = _imap(mock_imap)

    async def uid(command: str, email_id: str, _format: str) -> tuple[str, list[object]]:
        return ("NO", []) if email_id == "1" else _fetch_ok(email_id)

    imap.uid = AsyncMock(side_effect=uid)
    connect = AsyncMock(return_value=imap)
    with patch.object(client, "_connect_imap", connect):
        async with client.shared_read_session():
            assert await client.get_email_body_by_id("1") is None
            assert await client.get_email_body_by_id("2") is not None

    assert connect.await_count == 2


@pytest.mark.asyncio
async def test_error_drops_the_shared_connection(client: EmailClient, mock_imap: AsyncMock) -> None:
    imap = _imap(mock_imap)
    imap.select = AsyncMock(side_effect=[TimeoutError(), ("OK", [])])
    connect = AsyncMock(return_value=imap)
    with patch.object(client, "_connect_imap", connect):
        async with client.shared_read_session():
            with pytest.raises(TimeoutError):
                await client.get_email_body_by_id("1")
            assert await client.get_email_body_by_id("2") is not None

    assert connect.await_count == 2


@pytest.mark.asyncio
async def test_reads_outside_a_session_keep_one_login_each(client: EmailClient, mock_imap: AsyncMock) -> None:
    imap = _imap(mock_imap)
    connect = AsyncMock(return_value=imap)
    with patch.object(client, "_connect_imap", connect):
        await client.get_email_body_by_id("1")
        await client.get_email_body_by_id("2")

    assert connect.await_count == 2
    assert imap.logout.await_count == 2


@pytest.mark.asyncio
async def test_session_belongs_to_its_own_task(client: EmailClient, mock_imap: AsyncMock) -> None:
    imap = _imap(mock_imap)
    connect = AsyncMock(return_value=imap)
    with patch.object(client, "_connect_imap", connect):
        async with client.shared_read_session():
            await client.get_email_body_by_id("1")
            # A concurrent request on another task must not borrow this connection.
            await asyncio.create_task(_read_in_fresh_context(client))

    assert connect.await_count == 2


async def _read_in_fresh_context(client: EmailClient) -> None:
    from mcp_email_server.emails import classic

    classic._SHARED_READ.set(None)
    assert await client.get_email_body_by_id("2") is not None


@pytest.mark.asyncio
async def test_other_client_does_not_borrow_the_session(client: EmailClient, mock_imap: AsyncMock) -> None:
    other = EmailClient(EmailServer(user_name="v", password="p", host="imap.example.test", port=993, use_ssl=True))
    imap = _imap(mock_imap)
    connect = AsyncMock(return_value=imap)
    other_connect = AsyncMock(return_value=imap)
    with patch.object(client, "_connect_imap", connect), patch.object(other, "_connect_imap", other_connect):
        async with client.shared_read_session():
            await client.get_email_body_by_id("1")
            await other.get_email_body_by_id("2")

    connect.assert_awaited_once()
    other_connect.assert_awaited_once()
