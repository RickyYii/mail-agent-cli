"""Fork: new mail addressed by a person's name, for clients that mask addresses (QwenWork)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from mcp_email_server import app as app_module
from mcp_email_server.emails.models import EmailMetadata, EmailMetadataPageResponse, MailboxInfo
from mcp_email_server.recipients import (
    Candidate,
    RecipientLookupError,
    candidates,
    choose,
    is_self,
    names_to_resolve,
    substitute,
)

OWN = "chenchen@example.com.cn"
pytestmark = pytest.mark.address_check


def test_values_with_at_are_addresses_and_the_rest_are_names() -> None:
    assert names_to_resolve(["a@x.cn", " 张三 ", "张三", "本人", ""]) == ["张三", "本人"]
    assert substitute(["a@x.cn", " 张三 "], {"张三": "zs@example.com.cn"}) == ("a@x.cn", "zs@example.com.cn")


@pytest.mark.parametrize("value", ["本人", "我", "我自己", " Me ", "myself"])
def test_self_words(value: str) -> None:
    assert is_self(value)


def test_exact_display_name_beats_partial_match() -> None:
    headers = [("张三 <zs@example.com.cn>", False), ("张三丰 <zsf@example.com.cn>", False)]
    assert [c.address for c in candidates("张三", headers)] == ["zs@example.com.cn"]


def test_partial_match_when_no_exact_one() -> None:
    headers = [('"张三(研发中心)" <zs@example.com.cn>', False)]
    assert [c.address for c in candidates("张三", headers)] == ["zs@example.com.cn"]


def test_local_part_matches_and_encoded_names_are_decoded() -> None:
    headers = [("=?utf-8?b?5byg5LiJ?= <zs@example.com.cn>", False), ("qianqi@example.com.cn", True)]
    assert [c.address for c in candidates("张三", headers)] == ["zs@example.com.cn"]
    assert [c.address for c in candidates("QianQi", headers)] == ["qianqi@example.com.cn"]


def test_one_letter_names_do_not_match_partially() -> None:
    assert candidates("张", [("张三 <zs@example.com.cn>", False)]) == []


def test_colleague_on_own_domain_wins_over_outside_lookalike() -> None:
    found = [Candidate("钱七", "qianqi@example.com.cn", True), Candidate("钱七", "wb@evil.example", False)]
    assert choose("钱七", found, own_address=OWN) == "qianqi@example.com.cn"


def test_outside_address_only_from_incoming_mail_is_refused() -> None:
    found = [Candidate("钱七", "wb@evil.example", False)]
    with pytest.raises(RecipientLookupError, match="没给对方发过信"):
        choose("钱七", found, own_address=OWN)


def test_outside_address_already_written_to_is_accepted() -> None:
    found = [Candidate("Alice", "alice@partner.example", False), Candidate("Alice", "alice@partner.example", True)]
    assert choose("Alice", found, own_address=OWN) == "alice@partner.example"


def test_two_colleagues_with_one_name_are_not_guessed() -> None:
    found = [Candidate("张三", "zs@example.com.cn", False), Candidate("张三", "zhangs@example.com.cn", True)]
    with pytest.raises(RecipientLookupError, match="2 个不同的地址"):
        choose("张三", found, own_address=OWN)


def test_same_address_in_different_case_is_one_person() -> None:
    found = [Candidate("张三", "ZS@example.com.cn", False), Candidate("张三", "zs@example.com.cn", True)]
    assert choose("张三", found, own_address=OWN).casefold() == "zs@example.com.cn"


def test_unknown_name_explains_what_to_do() -> None:
    with pytest.raises(RecipientLookupError, match="没找到「李四」"):
        choose("李四", [], own_address=OWN)


def _page(*emails: EmailMetadata) -> EmailMetadataPageResponse:
    return EmailMetadataPageResponse(
        page=1, page_size=100, before=None, since=None, subject=None, emails=list(emails), total=len(emails)
    )


def _email(sender: str, recipients: list[str]) -> EmailMetadata:
    return EmailMetadata(
        email_id="1",
        subject="s",
        sender=sender,
        recipients=recipients,
        date=datetime(2026, 1, 1, tzinfo=UTC),
        attachments=[],
    )


def _wire(monkeypatch: pytest.MonkeyPatch, *, inbox: EmailMetadataPageResponse, sent: EmailMetadataPageResponse):
    async def metadata(query):
        return sent if query.mailbox == "Sent Messages" else inbox

    listing = AsyncMock(side_effect=metadata)
    monkeypatch.setattr(app_module, "list_email_metadata", listing)
    monkeypatch.setattr(
        app_module, "list_effective_accounts", lambda: [SimpleNamespace(account_name="work", email_address=OWN)]
    )
    monkeypatch.setattr(
        app_module,
        "effective_configuration",
        lambda: SimpleNamespace(accounts=(SimpleNamespace(account_name="work", sent_folder_name=None),)),
    )
    monkeypatch.setattr(
        app_module,
        "list_mailboxes_query",
        AsyncMock(
            return_value=[
                MailboxInfo(name="INBOX", delimiter="/", flags=[]),
                MailboxInfo(name="Sent Messages", delimiter="/", flags=[]),
            ]
        ),
    )
    runtime = MagicMock()
    runtime.mutations.save_draft.execute = AsyncMock(
        return_value=SimpleNamespace(
            status="succeeded", mailbox="Drafts", message_id="<new@id>", reconciliation_needed=False
        )
    )
    monkeypatch.setattr(app_module, "get_application_runtime", lambda: runtime)
    return listing, runtime


@pytest.mark.asyncio
async def test_save_draft_resolves_names_and_self(monkeypatch: pytest.MonkeyPatch) -> None:
    listing, runtime = _wire(
        monkeypatch,
        inbox=_page(_email("张三 <zs@example.com.cn>", [OWN])),
        sent=_page(_email(OWN, ["李四 <ls@example.com.cn>", "王五 <ww@example.com.cn>"])),
    )

    result = await app_module.save_draft("work", "周报", "正文", recipients=["张三"], cc=["李四", "本人"])

    command = runtime.mutations.save_draft.execute.await_args.args[0]
    assert command.recipients == ("zs@example.com.cn",)
    assert command.cc == ("ls@example.com.cn", OWN)
    assert "张三 → zs@example.com.cn" in result
    queries = [call.args[0] for call in listing.await_args_list]
    assert [(q.mailbox, q.from_address, q.to_address) for q in queries] == [
        ("Sent Messages", None, None),  # scanned once: To and Cc of recent sent mail
        ("INBOX", "张三", None),
        ("INBOX", "李四", None),
    ]


@pytest.mark.asyncio
async def test_person_only_ever_copied_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    _listing, runtime = _wire(
        monkeypatch, inbox=_page(), sent=_page(_email(OWN, ["王五 <ww@example.com.cn>", "赵六 <zl@example.com.cn>"]))
    )

    await app_module.save_draft("work", "s", "b", recipients=["赵六"])

    assert runtime.mutations.save_draft.execute.await_args.args[0].recipients == ("zl@example.com.cn",)


@pytest.mark.asyncio
async def test_own_address_needs_no_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    listing, runtime = _wire(monkeypatch, inbox=_page(), sent=_page())

    result = await app_module.save_draft("work", "s", "b", recipients=[OWN.upper()])

    listing.assert_not_awaited()
    assert runtime.mutations.save_draft.execute.await_args.args[0].recipients == (OWN.upper(),)
    assert "[" not in result.partition("]")[2]


@pytest.mark.asyncio
async def test_address_seen_in_mail_is_used_without_a_note(monkeypatch: pytest.MonkeyPatch) -> None:
    _listing, runtime = _wire(
        monkeypatch,
        inbox=_page(_email("张三 <ZS@example.com.cn>", [OWN])),
        sent=_page(_email(OWN, ["李四 <ls@example.com.cn>"])),
    )

    result = await app_module.save_draft("work", "s", "b", recipients=["zs@example.com.cn"], cc=["ls@example.com.cn"])

    assert runtime.mutations.save_draft.execute.await_args.args[0].recipients == ("zs@example.com.cn",)
    assert "请核对" not in result


@pytest.mark.asyncio
async def test_address_found_in_inbox_skips_the_sent_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    listing, _runtime = _wire(monkeypatch, inbox=_page(_email("张三 <zs@example.com.cn>", [OWN])), sent=_page())

    await app_module.save_draft("work", "s", "b", recipients=["zs@example.com.cn"])

    queries = [call.args[0] for call in listing.await_args_list]
    assert [(q.mailbox, q.from_address) for q in queries] == [("INBOX", "zs@example.com.cn")]


@pytest.mark.asyncio
async def test_unseen_address_in_a_draft_is_saved_with_a_note(monkeypatch: pytest.MonkeyPatch) -> None:
    _listing, runtime = _wire(monkeypatch, inbox=_page(), sent=_page(_email(OWN, ["李四 <ls@example.com.cn>"])))

    result = await app_module.save_draft("work", "s", "b", recipients=["ceshi@example.com.cn", "李四"])

    assert runtime.mutations.save_draft.execute.await_args.args[0].recipients == (
        "ceshi@example.com.cn",
        "ls@example.com.cn",
    )
    assert "李四 → ls@example.com.cn" in result
    assert "请核对收件人：ceshi@example.com.cn" in result


@pytest.mark.asyncio
async def test_unseen_address_is_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    _listing, runtime = _wire(monkeypatch, inbox=_page(), sent=_page())
    runtime.mutations.send.execute = AsyncMock()

    with pytest.raises(RecipientLookupError, match="没有发出"):
        await app_module.send_email("work", ["ceshi@example.com.cn"], "s", "b")

    runtime.mutations.send.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_unreadable_mailbox_blocks_sending_to_a_written_out_address(monkeypatch: pytest.MonkeyPatch) -> None:
    listing, runtime = _wire(monkeypatch, inbox=_page(), sent=_page())
    listing.side_effect = RuntimeError("provider down")
    runtime.mutations.send.execute = AsyncMock()

    with pytest.raises(RecipientLookupError, match="读邮箱失败"):
        await app_module.send_email("work", ["zs@example.com.cn"], "s", "b")
    runtime.mutations.send.execute.assert_not_awaited()

    result = await app_module.save_draft("work", "s", "b", recipients=["zs@example.com.cn"])
    assert "没能核对收件人地址" in result


def _partial(searched: int, total: int) -> EmailMetadataPageResponse:
    return _page().model_copy(
        update={"warnings": ["partial_coverage"], "searched_messages": searched, "mailbox_messages": total}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("searched", "hinted"), [(100, True), (3000, False)])
async def test_name_not_found_says_when_the_inbox_index_is_still_building(
    monkeypatch: pytest.MonkeyPatch, searched: int, hinted: bool
) -> None:
    _wire(monkeypatch, inbox=_partial(searched, 5000), sent=_page())

    with pytest.raises(RecipientLookupError, match="没找到") as raised:
        await app_module.save_draft("work", "s", "b", recipients=["王五"])
    assert ("索引还在建" in str(raised.value)) is hinted


@pytest.mark.asyncio
async def test_unknown_name_stops_before_anything_is_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    _listing, runtime = _wire(monkeypatch, inbox=_page(), sent=_page())

    with pytest.raises(RecipientLookupError, match="没找到"):
        await app_module.save_draft("work", "s", "b", recipients=["不存在的人"])

    runtime.mutations.save_draft.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_lookup_failure_in_both_folders_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    listing, runtime = _wire(monkeypatch, inbox=_page(), sent=_page())
    listing.side_effect = RuntimeError("provider down")

    with pytest.raises(RecipientLookupError, match="读邮箱失败"):
        await app_module.save_draft("work", "s", "b", recipients=["张三"])

    runtime.mutations.save_draft.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_send_email_reports_resolved_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    _wire(monkeypatch, inbox=_page(_email("张三 <zs@example.com.cn>", [OWN])), sent=_page())
    send = AsyncMock(return_value=SimpleNamespace())
    monkeypatch.setattr(app_module, "send_email_command", send)
    monkeypatch.setattr(app_module, "_send_outcome_is_clean", lambda _outcome: True)
    monkeypatch.setattr(app_module, "_reported_message_id", lambda _outcome: "")

    result = await app_module.send_email("work", ["张三"], "s", "b")

    assert send.await_args.args[0].recipients == ("zs@example.com.cn",)
    assert result.startswith("Email sent successfully to zs@example.com.cn")
