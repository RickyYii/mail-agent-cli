"""Fork: work out a reply's recipients, subject and thread headers from the original message.

QwenWork masks every email address and Message-ID it shows the model and refuses
masked values as tool arguments ("cannot consume protected credentials"). An agent
there can read mail but cannot copy an address or Message-ID back into save_draft
or send_email. Reply tools therefore take only the original message's email_id;
this module derives everything else on the server side. The recipient allowlist
still applies to the result.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from email.utils import getaddresses

from mcp_email_server.emails.models import EmailBodyResponse

REPLY_HEADERS: tuple[str, ...] = ("Reply-To",)
_REPLY_PREFIX = re.compile(r"^\s*(re|回复|答复)\s*[:：]", re.IGNORECASE)
_MESSAGE_ID = re.compile(r"<[^<>\s]+>")


@dataclass(frozen=True)
class ReplyPlan:
    recipients: tuple[str, ...]
    cc: tuple[str, ...]
    subject: str
    in_reply_to: str | None
    references: str | None


def _addresses(values: list[str]) -> list[str]:
    found: list[str] = []
    for _name, address in getaddresses(values):
        address = address.strip()
        if "@" in address and address.casefold() not in {item.casefold() for item in found}:
            found.append(address)
    return found


def reply_subject(subject: str) -> str:
    subject = subject.strip()
    return subject if _REPLY_PREFIX.match(subject) else f"Re: {subject}"


def _references(original: EmailBodyResponse) -> str | None:
    chain = _MESSAGE_ID.findall(original.references or "")
    if original.message_id:
        current = original.message_id.strip()
        current = current if current.startswith("<") else f"<{current}>"
        if current not in chain:
            chain.append(current)
    return " ".join(chain) or None


def plan_reply(original: EmailBodyResponse, *, own_address: str | None, reply_all: bool) -> ReplyPlan:
    """Reply to Reply-To (or From); reply_all adds the original To and Cc, never this account."""
    own = (own_address or "").strip().casefold()
    reply_to = [header.value for header in original.headers if header.name.casefold() == "reply-to"]
    primary = [address for address in _addresses(reply_to or [original.sender]) if address.casefold() != own]
    taken = {address.casefold() for address in primary} | {own}
    others = [address for address in _addresses(original.recipients) if address.casefold() not in taken]
    if not primary:
        # Replying to one's own sent message: its first recipient becomes the addressee.
        primary, others = others[:1], others[1:]
    if not primary:
        raise ValueError("The original email has no reply address other than this account")
    return ReplyPlan(
        recipients=tuple(primary),
        cc=tuple(others) if reply_all else (),
        subject=reply_subject(original.subject),
        in_reply_to=original.message_id,
        references=_references(original),
    )
