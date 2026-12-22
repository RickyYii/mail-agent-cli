from __future__ import annotations

import asyncio
import contextlib
import socket
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from typing import Any, TextIO

import uvicorn

from mcp_email_server.bootstrap import freeze_process_bootstrap
from mcp_email_server.runtime import close_application_runtime
from mcp_email_server.web_ui.app import LocalUiState, create_local_ui_app

_BIND_HOST = "127.0.0.1"


def _configure_address_reuse(listener: socket.socket) -> None:
    """Keep POSIX restart reuse without letting another Windows socket share the port."""
    if sys.platform == "win32":
        # Windows SO_REUSEADDR lets another socket bind the same port and receive
        # connections; SO_EXCLUSIVEADDRUSE denies that and must not be combined with it.
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)


def _bound_socket(port: int) -> socket.socket:
    if port < 0 or port > 65535:
        raise ValueError("UI port must be between 0 and 65535")
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        _configure_address_reuse(listener)
        listener.bind((_BIND_HOST, port))
        listener.listen(socket.SOMAXCONN)
        listener.set_inheritable(True)
    except Exception:
        listener.close()
        raise
    return listener


def _interactive_terminal() -> TextIO | None:
    """Return an attached terminal without opening a redirected output channel."""
    for stream in (sys.stderr, sys.stdout):
        if stream.isatty():
            return stream
    return None


def _handoff_launch_url(state: LocalUiState) -> None:
    terminal = _interactive_terminal()
    if terminal is None:
        raise RuntimeError(
            "The local UI could not hand off its one-time launch URL securely. "
            "Run this command in an interactive terminal or allow the default browser to open."
        )
    print("Open this one-time local management URL:", file=terminal, flush=True)
    print(state.launch_url, file=terminal, flush=True)


class _IdleExit:
    """Fork: stop the server after a quiet period (used when the agent CLI opens the page).

    The page is started detached from the agent's tool call, so nobody is left to
    press Ctrl-C. Any HTTP request counts as activity.
    """

    def __init__(self, application: Any, seconds: float) -> None:
        self._application = application
        self._seconds = seconds
        self._last = time.monotonic()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            self._last = time.monotonic()
        await self._application(scope, receive, send)

    def watch(self, server: uvicorn.Server) -> None:
        def loop() -> None:
            while not server.should_exit:
                time.sleep(min(15.0, self._seconds))
                if time.monotonic() - self._last >= self._seconds:
                    server.should_exit = True

        threading.Thread(target=loop, name="ui-idle-exit", daemon=True).start()


def run_local_ui(
    *,
    no_open: bool = False,
    port: int = 0,
    idle_exit_seconds: float | None = None,
    on_browser_opened: Callable[[], None] | None = None,
) -> None:
    """Bind the foreground UI to exact IPv4 loopback and run until shutdown.

    Fork: ``idle_exit_seconds`` stops the server after that long without a request;
    ``on_browser_opened`` runs once the default browser accepted the launch URL.
    """

    freeze_process_bootstrap()
    listener = _bound_socket(port)
    actual_port = listener.getsockname()[1]
    if not isinstance(actual_port, int):
        listener.close()
        raise TypeError("Could not determine the local UI port")
    state = LocalUiState(port=actual_port)
    application = create_local_ui_app(state)
    idle = _IdleExit(application, idle_exit_seconds) if idle_exit_seconds else None
    configuration = uvicorn.Config(
        idle if idle is not None else application,
        host=_BIND_HOST,
        port=actual_port,
        access_log=False,
        log_level="warning",
        server_header=False,
        date_header=False,
        reload=False,
        workers=1,
    )
    server = uvicorn.Server(configuration)
    if idle is not None:
        idle.watch(server)
    print(f"Local management UI is listening at {state.origin}{state.route_prefix}/", flush=True)
    try:
        if no_open:
            _handoff_launch_url(state)
        else:
            try:
                opened = webbrowser.open(state.launch_url, new=2, autoraise=True)
            except (OSError, webbrowser.Error):
                opened = False
            if not opened:
                _handoff_launch_url(state)
            elif on_browser_opened is not None:
                on_browser_opened()
        with contextlib.suppress(KeyboardInterrupt):
            server.run(sockets=[listener])
    finally:
        listener.close()

        async def cleanup() -> None:
            await state.close()
            await close_application_runtime()

        asyncio.run(cleanup())
