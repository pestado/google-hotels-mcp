"""Client registration helpers for ``ghotels setup``.

Every backend registers the same server: key ``google-hotels``, command
``ghotels mcp`` (falling back to ``python -m ghotels mcp`` when the console
script is not on PATH).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from typing import Final

SERVER_KEY: Final = "google-hotels"


def resolve_server_command() -> list[str]:
    """The command an MCP client should spawn for this server."""
    binary = shutil.which("ghotels")
    if binary:
        return [binary, "mcp"]
    return [sys.executable, "-m", "ghotels", "mcp"]


def register_via_cli(
    cli_name: str,
    display_name: str,
    extra_args: list[str],
    *,
    snippet: str,
    success_detail: str = "",
) -> str | None:
    """Try ``<cli_name> mcp add ...``; return ``None`` if the CLI is absent."""
    cli_bin = shutil.which(cli_name)
    if cli_bin is None:
        return None
    argv = [cli_bin, "mcp", "add", *extra_args, SERVER_KEY, "--", *resolve_server_command()]
    # argv is built from trusted constants
    result = subprocess.run(argv, check=False, capture_output=True, text=True)  # noqa: S603
    if result.returncode == 0:
        detail = f" ({success_detail})" if success_detail else ""
        return f"{display_name}: registered '{SERVER_KEY}'{detail}. Restart your session."
    reason = result.stderr.strip() or result.returncode
    return f"{display_name}: `{cli_name} mcp add` failed ({reason}).\nManual config:\n{snippet}"
