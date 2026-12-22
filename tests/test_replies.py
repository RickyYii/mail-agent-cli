"""Fork: replies addressed by email_id, for clients that mask addresses (QwenWork)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from mcp_email_server import app as app_module
from mcp_email_server.application.mutations import RecipientPolicyDeniedError
from mcp_email_server.emails.models import EmailBodyResponse, EmailContentBatchResponse, EmailHeaderObservation
from mcp_email_server.replies import plan_reply, reply_subject

OWN = "chenchen@example.com.cn"


def _original(**changes: object) -> EmailBodyResponse:
    values: dict[str, object] = {
        "email_id": "297",
        "message_id": "<abc@qq.com>",
        "subject": "申请VDI账号",
        "sender": "赵明 <zhaom@example.com.cn>",
        "recipients": ["陈晨 <ChenChen@example.com.cn>", "李华 <lih@example.com.cn>", "zhaom@example.com.cn"],
        "date": datetime(2026, 12, 7, tzinfo=UTC),
        "attachments": [],
        "body": "",
        "references": "<root@example.com.cn> <mid@example.com.cn>",
    }
    values.update(changes)
    return EmailBodyResponse.model_validate(values)


def test_reply_goes_to_the_sender_with_thread_headers() -> None:
    plan = plan_reply(_original(), own_address=OWN, reply_all=False)
    assert plan.recipients == ("zhaom@example.com.cn",)
    assert plan.cc == ()
    assert plan.subject == "Re: 申请VDI账号"
    assert plan.in_reply_to == "<abc@qq.com>"
    assert plan.references == "<root@example.com.cn> <mid@example.com.cn> <abc@qq.com>"


def test_reply_all_copies_other_recipients_but_never_this_account() -> None:
    plan = plan_reply(_original(), own_address=OWN, reply_all=True)
    assert plan.recipients == ("zhaom@example.com.cn",)
    assert plan.cc == ("lih@example.com.cn",)


def test_reply_to_header_wins_over_from() -> None:
    original = _original(headers=[EmailHeaderObservation(name="Reply-To", value="组 <group@example.com.cn>")])
    assert plan_reply(original, own_address=OWN, reply_all=False).recipients == ("group@example.com.cn",)


def test_replying_to_own_sent_message_addresses_its_recipient() -> None:
    original = _original(sender=f"陈晨 <{OWN}>", recipients=["李华 <lih@example.com.cn>", "wang@example.com.cn"])
    plan = plan_reply(original, own_address=OWN, reply_all=True)
    assert plan.recipients == ("lih@example.com.cn",)
    assert plan.cc == ("wang@example.com.cn",)


def test_no_address_besides_this_account_is_an_error() -> None:
    with pytest.raises(ValueError, match="no reply address"):
        plan_reply(_original(sender=OWN, recipients=[OWN]), own_address=OWN, reply_all=True)


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        ("Re: 进度", "Re: 进度"),
        ("RE:进度", "RE:进度"),
        ("回复：进度", "回复：进度"),
        ("答复: 进度", "答复: 进度"),
        ("进度", "Re: 进度"),
    ],
)
def test_reply_subject_is_not_prefixed_twice(subject: str, expected: str) -> None:
    assert reply_subject(subject) == expected


def test_bare_message_id_is_bracketed_in_references() -> None:
    plan = plan_reply(_original(message_id="bare@id", references=None), own_address=OWN, reply_all=False)
    assert plan.references == "<bare@id>"


def _wire(monkeypatch: pytest.MonkeyPatch) -> tuple[AsyncMock, MagicMock]:
    content = AsyncMock(
        return_value=EmailContentBatchResponse(
            emails=[_original()], requested_count=1, retrieved_count=1, failed_ids=[]
        )
    )
    monkeypatch.setattr(app_module, "get_email_content_query", content)
    monkeypatch.setattr(
        app_module,
        "list_effective_accounts",
        lambda: [SimpleNamespace(account_name="work", email_address=OWN)],
    )
    runtime = MagicMock()
    runtime.mutations.save_draft.execute = AsyncMock(
        return_value=SimpleNamespace(
            status="succeeded", mailbox="Drafts", message_id="<new@id>", reconciliation_needed=False
        )
    )
    monkeypatch.setattr(app_module, "get_application_runtime", lambda: runtime)
    return content, runtime


@pytest.mark.asyncio
async def test_save_reply_draft_needs_only_the_email_id(monkeypatch: pytest.MonkeyPatch) -> None:
    content, runtime = _wire(monkeypatch)
    result = await app_module.save_reply_draft("work", "297", "收到，谢谢。", reply_all=True)
    assert content.await_args is not None
    query = content.await_args.args[0]
    assert query.email_ids == ("297",)
    assert query.include_headers == ("Reply-To",)
    command = runtime.mutations.save_draft.execute.await_args.args[0]
    assert command.recipients == ("zhaom@example.com.cn",)
    assert command.cc == ("lih@example.com.cn",)
    assert command.subject == "Re: 申请VDI账号"
    assert command.in_reply_to == "<abc@qq.com>"
    assert command.body == "收到，谢谢。"
    assert "2 recipient(s)" in result
    assert "@" not in result  # nothing for a masking client to choke on


@pytest.mark.asyncio
async def test_send_reply_keeps_the_recipient_policy_message(monkeypatch: pytest.MonkeyPatch) -> None:
    _wire(monkeypatch)
    monkeypatch.setattr(app_module, "send_email_command", AsyncMock(side_effect=RecipientPolicyDeniedError("denied")))
    with pytest.raises(ValueError, match="not in allowlist"):
        await app_module.send_reply("work", "297", "收到")


@pytest.mark.asyncio
async def test_missing_original_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    content, _runtime = _wire(monkeypatch)
    content.return_value = EmailContentBatchResponse(emails=[], requested_count=1, retrieved_count=0, failed_ids=["9"])
    with pytest.raises(ValueError, match="was not found"):
        await app_module.save_reply_draft("work", "9", "x")
