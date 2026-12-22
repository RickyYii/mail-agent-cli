"""Fork additions to the local management UI: connection test and setup facts."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from mcp_email_server.application.management import ConnectivityResult
from mcp_email_server.outbound_attachments import OUTBOUND_ATTACHMENT_DIR_ENV
from mcp_email_server.web_ui import assistant as assistant_module
from mcp_email_server.web_ui.app import LocalUiState, create_local_ui_app


async def _authenticated(management: MagicMock, *, port: int = 8790) -> tuple[LocalUiState, httpx.AsyncClient, str]:
    for service_name in ("catalog", "accounts", "credentials", "policy", "connectivity"):
        getattr(management, service_name).bind.return_value = getattr(management, service_name)
    state = LocalUiState(port=port, management=management, bootstrap_token="assistant-bootstrap")
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_local_ui_app(state)), base_url=state.origin)
    response = await client.post(
        f"{state.route_prefix}/api/bootstrap",
        headers={
            "Authorization": "Bearer assistant-bootstrap",
            "Content-Type": "application/json",
            "Origin": state.origin,
        },
        content="{}",
    )
    assert response.status_code == 200
    return state, client, response.json()["csrf"]


@asynccontextmanager
async def _closing(client: httpx.AsyncClient) -> AsyncIterator[None]:
    try:
        yield
    finally:
        await client.aclose()


def _headers(state: LocalUiState, csrf: str | None) -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Origin": state.origin, "Sec-Fetch-Site": "same-origin"}
    if csrf is not None:
        headers["X-CSRF-Token"] = csrf
    return headers


TARGET = {"expected_bootstrap_revision": 2, "expected_catalog": "/private/catalog.sqlite3"}


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["incoming", "outgoing"])
async def test_connection_test_is_bound_to_the_reviewed_catalog(role: str) -> None:
    management = MagicMock()
    management.connectivity.execute = AsyncMock(
        return_value=ConnectivityResult(role=role, status="ok", message="Connection succeeded")
    )
    state, client, csrf = await _authenticated(management)
    async with _closing(client):
        response = await client.post(
            f"{state.route_prefix}/api/accounts/work/test/{role}",
            headers=_headers(state, csrf),
            json=TARGET,
        )
    assert response.status_code == 200, response.text
    assert response.json() == {"role": role, "status": "ok", "category": None, "message": "Connection succeeded"}
    management.connectivity.bind.assert_called_once_with(
        expected_bootstrap_revision=2, expected_catalog="/private/catalog.sqlite3"
    )
    management.connectivity.execute.assert_awaited_once_with("work", role)


@pytest.mark.asyncio
async def test_connection_failure_is_reported_with_its_category() -> None:
    management = MagicMock()
    management.connectivity.execute = AsyncMock(
        return_value=ConnectivityResult(
            role="incoming", status="failed", message="Authentication failed", category="authentication"
        )
    )
    state, client, csrf = await _authenticated(management)
    async with _closing(client):
        response = await client.post(
            f"{state.route_prefix}/api/accounts/work/test/incoming", headers=_headers(state, csrf), json=TARGET
        )
    assert response.json()["status"] == "failed"
    assert response.json()["category"] == "authentication"


@pytest.mark.asyncio
async def test_connection_test_requires_csrf_and_a_known_role() -> None:
    management = MagicMock()
    management.connectivity.execute = AsyncMock()
    state, client, csrf = await _authenticated(management)
    async with _closing(client):
        no_csrf = await client.post(
            f"{state.route_prefix}/api/accounts/work/test/incoming", headers=_headers(state, None), json=TARGET
        )
        bad_role = await client.post(
            f"{state.route_prefix}/api/accounts/work/test/admin", headers=_headers(state, csrf), json=TARGET
        )
    assert no_csrf.status_code == 403
    assert bad_role.status_code == 404
    management.connectivity.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_assistant_facts_require_a_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(OUTBOUND_ATTACHMENT_DIR_ENV, str(tmp_path / "AI邮件附件"))
    state = LocalUiState(port=8791, management=MagicMock())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_local_ui_app(state)), base_url=state.origin
    ) as client:
        response = await client.get(f"{state.route_prefix}/api/assistant")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_assistant_facts_describe_only_the_attachment_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "AI邮件附件"
    monkeypatch.setenv(OUTBOUND_ATTACHMENT_DIR_ENV, str(folder))
    state, client, _csrf = await _authenticated(MagicMock())
    async with _closing(client):
        response = await client.get(f"{state.route_prefix}/api/assistant")
    body = response.json()
    assert response.status_code == 200
    assert body["outbound_attachment_dir"] == str(folder)
    assert body["outbound_attachment_dir_exists"] is False
    # The company publishes the QwenWork connector; the page offers no launch command.
    assert "client" not in body


@pytest.mark.asyncio
async def test_open_attachment_folder_creates_and_reveals_only_the_configured_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "AI邮件附件"
    monkeypatch.setenv(OUTBOUND_ATTACHMENT_DIR_ENV, str(folder))
    revealed: list[Path] = []
    monkeypatch.setattr(assistant_module, "_reveal", revealed.append)
    state, client, csrf = await _authenticated(MagicMock())
    async with _closing(client):
        refused = await client.post(
            f"{state.route_prefix}/api/assistant/open-attachment-folder", headers=_headers(state, None), json={}
        )
        extra = await client.post(
            f"{state.route_prefix}/api/assistant/open-attachment-folder",
            headers=_headers(state, csrf),
            json={"path": "C:/"},
        )
        opened = await client.post(
            f"{state.route_prefix}/api/assistant/open-attachment-folder", headers=_headers(state, csrf), json={}
        )
    assert refused.status_code == 403
    assert extra.status_code == 422
    assert opened.status_code == 200
    assert folder.is_dir()
    assert revealed == [folder]


@pytest.mark.asyncio
async def test_open_attachment_folder_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(OUTBOUND_ATTACHMENT_DIR_ENV, "off")
    monkeypatch.setattr(assistant_module, "_reveal", lambda _path: pytest.fail("must not open anything"))
    state, client, csrf = await _authenticated(MagicMock())
    async with _closing(client):
        response = await client.post(
            f"{state.route_prefix}/api/assistant/open-attachment-folder", headers=_headers(state, csrf), json={}
        )
    assert response.status_code == 422
