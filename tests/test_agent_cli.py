"""Fork agent CLI: the single executable uploaded as a QwenWork "本地程序 (CLI)" connector."""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.types import BlobResourceContents, CallToolResult, EmbeddedResource, TextContent

from mcp_email_server import agent_cli
from mcp_email_server.web_ui.server import _IdleExit

SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["account_name", "recipients"],
    "properties": {
        "account_name": {"type": "string", "description": "The name of the email account."},
        "page_size": {"type": "integer", "default": 10},
        "seen": {"anyOf": [{"type": "boolean"}, {"type": "null"}], "default": None},
        "order": {"type": "string", "enum": ["newest", "oldest"]},
        "recipients": {"type": "array", "items": {"type": "string"}},
        "headers": {"anyOf": [{"type": "object"}, {"type": "null"}], "default": None},
    },
}


@pytest.fixture(autouse=True)
def _quiet_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    # main() sets this default for real runs; keep it from leaking into other tests.
    monkeypatch.setenv("MCP_EMAIL_SERVER_LOG_LEVEL", "WARNING")


def _tool(name: str = "demo", schema: dict[str, Any] | None = None) -> SimpleNamespace:
    return SimpleNamespace(name=name, description="Do the demo thing. More detail here.", inputSchema=schema or SCHEMA)


def _last_json(captured: str) -> dict[str, Any]:
    return json.loads(captured.strip().splitlines()[-1])


def test_schema_properties_become_typed_options() -> None:
    parser = agent_cli.build_parser([_tool()])
    namespace = parser.parse_args([
        "demo",
        "--page-size",
        "5",
        "--no-seen",
        "--order",
        "oldest",
        "--recipients",
        "a@example.com.cn",
        "b@example.com.cn",
        "--headers",
        '{"X-Test": "1"}',
    ])
    assert agent_cli.tool_arguments(namespace, SCHEMA) == {
        "page_size": 5,
        "seen": False,
        "order": "oldest",
        "recipients": ["a@example.com.cn", "b@example.com.cn"],
        "headers": {"X-Test": "1"},
    }


def test_json_supplies_arguments_and_explicit_options_win() -> None:
    parser = agent_cli.build_parser([_tool()])
    namespace = parser.parse_args(["demo", "--json", '{"page_size": 3, "order": "newest"}', "--page-size", "7"])
    assert agent_cli.tool_arguments(namespace, SCHEMA) == {"page_size": 7, "order": "newest"}


@pytest.mark.parametrize(
    "bad", [["demo", "--page-size", "x"], ["demo", "--order", "sideways"], ["demo", "--json", "[]"]]
)
def test_bad_values_are_usage_errors(bad: list[str]) -> None:
    parser = agent_cli.build_parser([_tool()])
    with pytest.raises(SystemExit) as raised:
        parser.parse_args(bad)
    assert raised.value.code == 2


def test_refusals_carry_a_plain_language_hint() -> None:
    result = CallToolResult(
        content=[TextContent(type="text", text="Mutation class 'delete' is not allowed for this account")],
        isError=True,
    )
    rendered = agent_cli.render_result(result)
    assert rendered["ok"] is False
    assert "设置页" in str(rendered["hint"])


def test_missing_archive_folder_suggests_creating_one() -> None:
    result = CallToolResult(
        content=[TextContent(type="text", text="No distinct Archive folder found (looked for the flag)")],
        isError=True,
    )
    assert "create_mailbox --mailbox 归档" in str(agent_cli.render_result(result)["hint"])


@pytest.mark.parametrize(
    ("searched", "total", "expected"),
    [(300, 5000, "再运行一次会覆盖更多"), (3000, 5000, "--since / --before")],
)
def test_partial_search_coverage_gets_a_plain_note(searched: int, total: int, expected: str) -> None:
    page = {
        "page": 1,
        "emails": [],
        "total": 0,
        "warnings": ["partial_coverage"],
        "searched_messages": searched,
        "mailbox_messages": total,
    }
    rendered = agent_cli.render_result(CallToolResult(content=[], structuredContent=page))
    note = str(rendered["note"])
    assert f"最近的 {searched} 封" in note
    assert f"共 {total} 封" in note
    assert expected in note


def test_complete_search_has_no_coverage_note() -> None:
    page = {"page": 1, "emails": [], "total": 0}
    assert "note" not in agent_cli.render_result(CallToolResult(content=[], structuredContent=page))


def test_structured_results_are_unwrapped() -> None:
    result = CallToolResult(content=[], structuredContent={"result": [{"account_name": "work"}]})
    assert agent_cli.render_result(result) == {"ok": True, "result": [{"account_name": "work"}]}


def test_binary_attachment_is_saved_under_a_safe_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_cli.tempfile, "gettempdir", lambda: str(tmp_path))
    payload = b"%PDF-1.7 demo"
    block = EmbeddedResource.model_validate({
        "type": "resource",
        "resource": BlobResourceContents(
            uri="email-attachment://content/x",  # type: ignore[arg-type]
            mimeType="application/pdf",
            blob=base64.b64encode(payload).decode("ascii"),
        ),
        "_meta": {"filename": "..\\..\\报价<1>.pdf", "size": len(payload)},
    })
    rendered = agent_cli.render_result(CallToolResult(content=[block]))
    result = rendered["result"]
    assert isinstance(result, dict)
    saved = Path(str(result["saved_to"]))
    assert saved.read_bytes() == payload
    assert saved.name == "报价_1_.pdf"
    assert saved.parent.parent == tmp_path / agent_cli.ATTACHMENT_SAVE_DIR_NAME
    assert "text" not in result


def test_long_text_attachment_is_cut_short_and_kept_whole_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_cli.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(agent_cli, "INLINE_TEXT_CHARS", 5)
    payload = "第一行内容很长".encode()
    block = EmbeddedResource.model_validate({
        "type": "resource",
        "resource": BlobResourceContents(
            uri="email-attachment://content/x",  # type: ignore[arg-type]
            mimeType="text/plain",
            blob=base64.b64encode(payload).decode("ascii"),
        ),
        "_meta": {"filename": "a.txt", "size": len(payload)},
    })
    result = agent_cli.render_result(CallToolResult(content=[block]))["result"]
    assert isinstance(result, dict)
    assert result["text"] == "第一行内容"
    assert result["text_truncated"] is True
    assert Path(str(result["saved_to"])).read_bytes() == payload


def test_attachment_refusals_point_to_the_working_route() -> None:
    disabled = (
        "Attachment download is disabled. Set 'enable_attachment_download=true' in settings to enable this feature."
    )
    for message, expected in (
        (disabled, "get_attachment_content"),
        ("attachment exceeds 26214400 bytes", "25 MB"),
    ):
        result = CallToolResult(content=[TextContent(type="text", text=message)], isError=True)
        assert expected in str(agent_cli.render_result(result)["hint"])


def test_help_lists_mail_operations_and_no_management(capsys: pytest.CaptureFixture[str]) -> None:
    assert agent_cli.main(["--help"]) == 0
    text = capsys.readouterr().out
    assert "settings" in text
    assert "list_emails_metadata" in text
    for management in ("update-policy", "add-secret", "migrate-credentials", "stdio", "streamable"):
        assert management not in text


def test_every_command_is_an_mcp_tool_or_settings() -> None:
    import asyncio

    from mcp.shared.memory import create_connected_server_and_client_session

    from mcp_email_server.app import mcp

    async def names() -> set[str]:
        async with create_connected_server_and_client_session(mcp) as session:
            return {tool.name for tool in (await session.list_tools()).tools}

    tool_names = asyncio.run(names())
    parser = agent_cli.build_parser([_tool(name) for name in sorted(tool_names)])
    subparsers = next(action for action in parser._actions if action.dest == "command")
    assert set(subparsers.choices) == tool_names | {agent_cli.SETTINGS_COMMAND}  # type: ignore[union-attr]


def test_listing_accounts_works_before_setup(capsys: pytest.CaptureFixture[str]) -> None:
    assert agent_cli.main(["list_available_accounts"]) == 0
    assert _last_json(capsys.readouterr().out) == {"ok": True, "result": []}


def test_mail_commands_before_setup_point_to_settings(capsys: pytest.CaptureFixture[str]) -> None:
    assert agent_cli.main(["list_emails_metadata"]) == 2
    output = _last_json(capsys.readouterr().out)
    assert output["ok"] is False
    assert "mail-agent-cli settings" in output["error"]


def test_unreadable_settings_are_not_reported_as_missing_setup() -> None:
    import asyncio

    class FailingSession:
        async def call_tool(self, name: str, arguments: dict[str, object]) -> CallToolResult:
            message = "Managed catalog sidecar does not satisfy the Windows private-file policy"
            return CallToolResult(content=[TextContent(type="text", text=message)], isError=True)

    with pytest.raises(agent_cli.CliUsageError) as raised:
        asyncio.run(agent_cli._only_account_name(FailingSession()))
    message = str(raised.value)
    assert "Managed catalog sidecar" in message
    assert "不是没设置账号" in message
    assert "mail-agent-cli settings" not in message


def test_settings_reports_success_once_the_browser_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launched: list[list[str]] = []

    def fake_popen(command: list[str]) -> SimpleNamespace:
        launched.append(command)
        Path(command[-1]).write_text("opened", encoding="utf-8")
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(agent_cli.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(agent_cli, "_detached_popen", fake_popen)
    assert agent_cli.main(["settings"]) == 0
    assert launched[0][-2] == "__serve-settings"
    assert _last_json(capsys.readouterr().out)["ok"] is True
    assert not list(tmp_path.glob("*.ready"))


def test_settings_reports_failure_when_the_page_process_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(agent_cli.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(agent_cli, "_detached_popen", lambda _command: SimpleNamespace(poll=lambda: 1))
    assert agent_cli.main(["settings"]) == 1
    assert _last_json(capsys.readouterr().out)["ok"] is False


def test_settings_page_stops_after_idle_period() -> None:
    server = SimpleNamespace(should_exit=False)
    idle = _IdleExit(application=None, seconds=0.05)
    idle.watch(server)  # type: ignore[arg-type]
    deadline = time.monotonic() + 5
    while not server.should_exit and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.should_exit is True
