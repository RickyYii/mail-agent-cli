"""Fork: metadata reads in one call share one logged-in IMAP connection per account."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import SecretStr

from mcp_email_server.config import EmailServer
from mcp_email_server.emails.classic import EmailClient, shared_metadata_connections

STATUS = ("OK", [b"INBOX (UIDVALIDITY 7 UIDNEXT 5 MESSAGES 4)"])


def _client() -> EmailClient:
    return EmailClient(
        EmailServer(user_name="user@example.test", password=SecretStr("secret"), host="imap.example.test", port=993),
        sender="User <user@example.test>",
    )


def _imap() -> AsyncMock:
    imap = AsyncMock()
    imap.protocol = MagicMock()
    imap.status.return_value = STATUS
    imap.logout.return_value = ("BYE", [])
    imap.list.return_value = ("OK", [b'(\\HasNoChildren) "/" "INBOX"'])
    return imap


@pytest.fixture
def wire():
    connections: list[AsyncMock] = []

    def connect(self, *, timeout=None):
        imap = _imap()
        connections.append(imap)
        return imap

    async def prepare(imap, server):
        return imap

    login = AsyncMock()
    send_id = AsyncMock()
    with (
        patch.object(EmailClient, "_imap_connect", connect),
        patch.object(EmailClient, "_prepare_imap_connection", staticmethod(prepare)),
        patch("mcp_email_server.emails.classic._imap_login_once", login),
        patch("mcp_email_server.emails.classic._send_imap_id_once", send_id),
    ):
        yield connections, login, send_id


@pytest.mark.asyncio
async def test_steps_inside_the_block_share_one_login(wire) -> None:
    connections, login, send_id = wire

    async with shared_metadata_connections():
        # Separate client objects for the same account, as the adapters create them.
        await _client().get_mailbox_state("INBOX")
        await _client().get_mailbox_state("INBOX")
        await _client().list_mailboxes()
        assert len(connections) == 1
        connections[0].logout.assert_not_awaited()

    assert login.await_count == 1
    assert send_id.await_count == 1
    connections[0].logout.assert_awaited_once()


@pytest.mark.asyncio
async def test_nested_blocks_use_the_outer_connection(wire) -> None:
    connections, login, _send_id = wire

    async with shared_metadata_connections():
        await _client().get_mailbox_state("INBOX")
        async with shared_metadata_connections():
            await _client().get_mailbox_state("INBOX")
        connections[0].logout.assert_not_awaited()

    assert len(connections) == 1
    assert login.await_count == 1


@pytest.mark.asyncio
async def test_a_timed_out_step_drops_the_connection_and_the_next_step_reconnects(wire) -> None:
    connections, login, _send_id = wire

    async with shared_metadata_connections():
        await _client().get_mailbox_state("INBOX")
        connections[0].status.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            await _client().get_mailbox_state("INBOX")
        await _client().get_mailbox_state("INBOX")

    assert len(connections) == 2
    assert login.await_count == 2
    connections[1].logout.assert_awaited_once()


@pytest.mark.asyncio
async def test_outside_a_block_every_step_has_its_own_connection(wire) -> None:
    connections, login, _send_id = wire

    await _client().get_mailbox_state("INBOX")
    await _client().get_mailbox_state("INBOX")

    assert len(connections) == 2
    assert login.await_count == 2
    for imap in connections:
        imap.logout.assert_awaited_once()
