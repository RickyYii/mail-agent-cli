"""Fork: address new emails by a person's name instead of their email address.

QwenWork masks every email address it shows the model, and it refuses masked values
as tool arguments, including addresses the user typed into the chat. So the model
cannot write "zhangsan@example.com.cn" into send_email/save_draft. It can write "张三".

A recipient value without "@" is treated as a name and looked up in this mailbox's
own headers: senders in the inbox and recipients in the sent folder. Rules:

- "本人" / "我" / "me" and similar resolve to this account's own address.
- An exact display-name (or mailbox local-part) match wins over a partial match.
- Addresses on the account's own domain (colleagues) are preferred. An outside
  address is used only if this account has sent mail to it before; a lookalike
  display name in an incoming email alone never resolves to an outside address.
- More than one distinct address for a name is refused, never guessed.
- An address written out literally must already appear in those headers. Drafts
  are still saved, with a note asking the user to check it; sending is refused.

The recipient allowlist still applies to the resolved addresses afterwards.
"""

from __future__ import annotations

import email.utils
from collections.abc import Iterable
from dataclasses import dataclass
from email.header import decode_header, make_header

SELF_NAMES = frozenset({"本人", "我", "我自己", "自己", "me", "myself", "self"})
_MAX_LISTED_CANDIDATES = 5


class RecipientLookupError(ValueError):
    """A name could not be turned into exactly one address."""


class RecipientNotFoundError(RecipientLookupError):
    """No address in the searched mail matches the name."""


def is_address(value: str) -> bool:
    return "@" in value


def is_self(value: str) -> bool:
    return _normalize(value) in SELF_NAMES


def names_to_resolve(values: Iterable[str]) -> list[str]:
    """Distinct non-address values, in first-seen order."""
    seen: dict[str, None] = {}
    for value in values:
        if not is_address(value) and value.strip():
            seen.setdefault(value.strip(), None)
    return list(seen)


def _normalize(value: str) -> str:
    return " ".join(value.split()).casefold()


def _decoded(value: str) -> str:
    if "=?" not in value:
        return value
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _domain(address: str) -> str:
    return address.rpartition("@")[2].casefold()


@dataclass(frozen=True)
class Candidate:
    display: str
    address: str
    seen_in_sent: bool

    def label(self) -> str:
        return email.utils.formataddr((self.display, self.address)) if self.display else self.address


def candidates(name: str, headers: Iterable[tuple[str, bool]]) -> list[Candidate]:
    """Addresses in ``headers`` whose display name or local part matches ``name``.

    ``headers`` holds (address header text, came from the sent folder). Exact matches
    are returned when there are any; otherwise display names that contain the name.
    """
    wanted = _normalize(name)
    exact: list[Candidate] = []
    partial: list[Candidate] = []
    for raw, from_sent in headers:
        for display, address in email.utils.getaddresses([_decoded(raw)]):
            if "@" not in address:
                continue
            display_key = _normalize(display)
            if wanted in (display_key, _normalize(address.partition("@")[0])):
                exact.append(Candidate(display.strip(), address, from_sent))
            elif len(wanted) >= 2 and display_key and wanted in display_key:
                partial.append(Candidate(display.strip(), address, from_sent))
    return exact or partial


def choose(name: str, found: Iterable[Candidate], *, own_address: str | None) -> str:
    """Pick the one address ``name`` stands for, or explain why there is none."""
    by_address: dict[str, Candidate] = {}
    for candidate in found:
        key = candidate.address.casefold()
        current = by_address.get(key)
        if current is None or (candidate.seen_in_sent and not current.seen_in_sent):
            by_address[key] = candidate
    own_domain = _domain(own_address) if own_address and "@" in own_address else ""
    internal = [c for c in by_address.values() if own_domain and _domain(c.address) == own_domain]
    external_known = [c for c in by_address.values() if c not in internal and c.seen_in_sent]
    pool = internal or external_known
    if not pool:
        if by_address:
            raise RecipientLookupError(
                f"「{name}」只在外部来信里出现过，没给对方发过信，为安全起见不按名字匹配外部地址。"
                "请用户先存草稿、在邮箱里自己填收件人。"
            )
        raise RecipientNotFoundError(
            f"在最近的收件箱和已发送邮件里没找到「{name}」。请换成邮件里显示的全名再试，"
            "或者先存草稿（不写收件人），由用户在邮箱里自己填。"
        )
    if len(pool) > 1:
        listed = "、".join(c.label() for c in pool[:_MAX_LISTED_CANDIDATES])
        raise RecipientLookupError(
            f"「{name}」对应 {len(pool)} 个不同的地址：{listed}。请用户说清楚是哪一位（用邮件里显示的全名），"
            "或者先存草稿，由用户在邮箱里自己选。"
        )
    return pool[0].address


class messages:
    SELF_UNKNOWN = "不知道这个账号自己的邮箱地址，没法发给「本人」。"
    ADDRESS_CHECK_FAILED = "核对收件人地址时读邮箱失败，没有发出。请稍后再试，或者先存草稿由用户核对后自己发。"
    STILL_INDEXING = "（本机邮件索引还在建，这次只查了部分收件箱，过一会儿再试可能就找得到。）"

    @staticmethod
    def lookup_failed(name: str) -> str:
        return f"按名字查找「{name}」时读邮箱失败，请稍后再试，或者先存草稿由用户自己填收件人。"

    @staticmethod
    def unseen_refused(addresses: Iterable[str], *, still_indexing: bool = False) -> str:
        return (
            f"{'、'.join(addresses)} 没在最近的收件箱和已发送邮件里出现过，可能是猜的或写错了，没有发出。"
            "请改写对方的姓名；确实要发给新地址的话，先存草稿，由用户在邮箱里核对后自己发。"
            + (messages.STILL_INDEXING if still_indexing else "")
        )


# Addresses written out literally: in QwenWork the ones a user types arrive masked and are
# refused, so a plain address that reaches a tool was most likely produced by the model.


def literal_addresses(values: Iterable[str], *, own_address: str | None) -> list[str]:
    """Distinct addresses written out in ``values``, other than this account's own."""
    own = (own_address or "").casefold()
    seen: dict[str, str] = {}
    for value in values:
        if is_address(value):
            address = email.utils.parseaddr(value)[1] or value.strip()
            if address.casefold() != own:
                seen.setdefault(address.casefold(), address)
    return list(seen.values())


def header_addresses(headers: Iterable[tuple[str, bool]]) -> set[str]:
    """Every address in ``headers``, casefolded."""
    return {
        address.casefold()
        for raw, _from_sent in headers
        for _display, address in email.utils.getaddresses([_decoded(raw)])
        if "@" in address
    }


def unseen_note(addresses: Iterable[str], *, still_indexing: bool = False) -> str:
    return (
        f" [请核对收件人：{'、'.join(addresses)} 没在最近的收件箱和已发送邮件里出现过，可能是猜的或写错了。"
        "发出前请用户在邮箱里核对。" + (messages.STILL_INDEXING if still_indexing else "") + "]"
    )


UNCHECKED_NOTE = " [没能核对收件人地址（读邮箱失败），发出前请用户在邮箱里核对。]"


def matched_note(resolved: dict[str, str]) -> str:
    """Tell the user which address each name became."""
    return " [收件人按名字匹配：" + "；".join(f"{name} → {address}" for name, address in resolved.items()) + "]"


def substitute(values: Iterable[str], resolved: dict[str, str]) -> tuple[str, ...]:
    return tuple(value if is_address(value) else resolved.get(value.strip(), value) for value in values)
