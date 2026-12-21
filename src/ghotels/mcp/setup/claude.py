"""Register with Claude Code (CLI) or Claude Desktop (config file)."""

from __future__ import annotations

import json
import platform
from pathlib import Path
from typing import Any

from ghotels.mcp.setup import SERVER_KEY, register_via_cli, resolve_server_command


def desktop_config_path() -> Path:
    """Claude Desktop's config location on this OS."""
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
    if system == "Windows":
        return Path.home() / "AppData/Roaming/Claude/claude_desktop_config.json"
    return Path.home() / ".config/Claude/claude_desktop_config.json"


def config_snippet() -> str:
    """The canonical JSON block for manual registration."""
    command = resolve_server_command()
    return json.dumps(
        {"mcpServers": {SERVER_KEY: {"command": command[0], "args": command[1:]}}},
        indent=2,
    )


def _load_desktop_config(config_path: Path) -> dict[str, Any] | None:
    if not config_path.exists():
        return {}
    try:
        loaded = json.loads(config_path.read_text())
    except json.JSONDecodeError:
        return None
    if not isinstance(loaded, dict):
        return None
    servers = loaded.get("mcpServers")
    if servers is not None and not isinstance(servers, dict):
        return None
    return loaded


def register(*, print_only: bool = False) -> str:
    """Register with whichever Claude client is present; return a report."""
    snippet = config_snippet()
    if print_only:
        return f"Add this to your Claude MCP config:\n{snippet}"

    cli_report = register_via_cli(
        "claude", "Claude Code", ["-s", "user"], snippet=snippet, success_detail="user scope"
    )
    if cli_report is not None:
        return cli_report

    config_path = desktop_config_path()
    if not config_path.parent.exists():
        return f"No Claude client detected. Add this to your MCP config:\n{snippet}"

    config = _load_desktop_config(config_path)
    if config is None:
        return (
            f"Claude Desktop: {config_path} must be a valid JSON object — fix it, "
            f"then merge:\n{snippet}"
        )
    command = resolve_server_command()
    config.setdefault("mcpServers", {})[SERVER_KEY] = {"command": command[0], "args": command[1:]}
    config_path.write_text(json.dumps(config, indent=2) + "\n")
    return f"Claude Desktop: registered '{SERVER_KEY}' in {config_path}. Restart the app."
