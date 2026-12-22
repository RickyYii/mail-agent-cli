"""Confine outgoing attachments to one user-visible folder.

Upstream accepts any readable local path as a ``send_email``/``save_draft``/
``save_to_mailbox`` attachment. A model that was steered by an incoming
message could therefore mail out arbitrary local files. This module narrows
that to regular files inside a single folder the user fills on purpose.

The folder defaults to ``~/Documents/AI邮件附件``. The
``MCP_EMAIL_SERVER_OUTBOUND_ATTACHMENT_DIR`` environment variable selects
another folder, or disables outgoing attachments entirely with ``off``.
A bare file name such as ``报价单.xlsx`` is resolved inside the folder.

Containment is checked lexically before any filesystem access, so a rejected
path (including a UNC path on Windows) is never opened or stat-ed, and again
after resolving links, so a link placed in the folder cannot point outside it.
"""

from __future__ import annotations

import os
from pathlib import Path

OUTBOUND_ATTACHMENT_DIR_ENV = "MCP_EMAIL_SERVER_OUTBOUND_ATTACHMENT_DIR"
DEFAULT_OUTBOUND_ATTACHMENT_DIRNAME = "AI邮件附件"
_DISABLED_VALUES = frozenset({"", "off", "none", "disabled", "false", "0"})


class OutboundAttachmentPolicyError(PermissionError):
    """An outgoing attachment path is outside the permitted folder."""


def default_outbound_attachment_root() -> Path:
    return Path.home() / "Documents" / DEFAULT_OUTBOUND_ATTACHMENT_DIRNAME


def outbound_attachment_root() -> Path | None:
    """Return the permitted folder, or ``None`` when outgoing attachments are disabled."""

    raw = os.environ.get(OUTBOUND_ATTACHMENT_DIR_ENV)
    if raw is None:
        return Path(os.path.abspath(default_outbound_attachment_root()))
    value = raw.strip()
    if value.casefold() in _DISABLED_VALUES:
        return None
    return Path(os.path.abspath(Path(value).expanduser()))


def _is_network_or_device_path(text: str) -> bool:
    return text.startswith(("\\\\", "//"))


def _within(path: Path, root: Path) -> bool:
    candidate = os.path.normcase(os.path.normpath(path))
    base = os.path.normcase(os.path.normpath(root))
    try:
        return os.path.commonpath([candidate, base]) == base
    except ValueError:  # different drives on Windows
        return False


def resolve_outbound_attachment(raw_path: str) -> Path:
    """Return the real path of one permitted outgoing attachment.

    Raises ``OutboundAttachmentPolicyError`` for anything outside the folder,
    ``FileNotFoundError`` for a missing file and ``ValueError`` for a non-file.
    """

    root = outbound_attachment_root()
    if root is None:
        raise OutboundAttachmentPolicyError("Outgoing attachments are disabled on this computer.")
    if _is_network_or_device_path(raw_path) or _is_network_or_device_path(str(root)):
        raise OutboundAttachmentPolicyError("Network and device paths cannot be attached.")

    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    lexical = Path(os.path.normpath(candidate))
    if not _within(lexical, root) or os.path.normcase(lexical) == os.path.normcase(root):
        raise OutboundAttachmentPolicyError(
            f"Only files inside the outgoing attachment folder can be attached: {root}. "
            "Ask the user to copy the file there first."
        )

    try:
        real_root = root.resolve(strict=True)
    except OSError as exc:
        raise OutboundAttachmentPolicyError(
            f"The outgoing attachment folder does not exist yet: {root}. "
            "Ask the user to create it and copy the file there first."
        ) from exc
    try:
        real = lexical.resolve(strict=True)
    except OSError as exc:
        raise FileNotFoundError(f"Attachment file not found in the outgoing attachment folder: {lexical.name}") from exc
    if not _within(real, real_root):
        raise OutboundAttachmentPolicyError("The attachment links to a file outside the outgoing attachment folder.")
    if not real.is_file():
        raise ValueError(f"Attachment path is not a file: {lexical.name}")
    return real
