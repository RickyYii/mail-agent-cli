"""PyInstaller entry point for the fork agent CLI (built as dist/mail-agent-cli.exe)."""

import sys

from mcp_email_server.agent_cli import main

if __name__ == "__main__":
    sys.exit(main())
