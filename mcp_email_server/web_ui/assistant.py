"""Facts the simplified Chinese setup page shows next to the account form.

The page needs two things the generic management API does not expose: where
outgoing attachments must be placed, and a way to open that folder for the user.
Neither reads mail or accepts a path from the browser. Connecting the server to
QwenWork is not offered here: the company publishes it centrally.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from mcp_email_server.bootstrap import configured_path
from mcp_email_server.outbound_attachments import outbound_attachment_root


def assistant_info() -> dict[str, object]:
    root = outbound_attachment_root()
    return {
        "outbound_attachment_dir": str(root) if root is not None else None,
        "outbound_attachment_dir_exists": bool(root is not None and root.is_dir()),
        "settings_path": str(configured_path()),
    }


def _reveal(path: Path) -> None:
    if os.name == "nt":
        os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606 - fixed local folder
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])  # noqa: S603, S607 - fixed local folder
    else:
        subprocess.Popen(["xdg-open", str(path)])  # noqa: S603, S607 - fixed local folder


def open_outbound_attachment_folder() -> dict[str, object]:
    """Create the configured folder if needed and show it in the file manager."""
    root = outbound_attachment_root()
    if root is None:
        raise ValueError("Outgoing attachments are disabled on this computer")
    root.mkdir(parents=True, exist_ok=True)
    _reveal(root)
    return {"outbound_attachment_dir": str(root), "outbound_attachment_dir_exists": root.is_dir()}
