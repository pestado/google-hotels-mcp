"""Register with the OpenAI Codex CLI."""

from __future__ import annotations

import json

from ghotels.mcp.setup import SERVER_KEY, register_via_cli, resolve_server_command


def config_snippet() -> str:
    """The TOML block for ``~/.codex/config.toml``."""
    command = resolve_server_command()
    args = ", ".join(json.dumps(part) for part in command[1:])
    return (
        f"[mcp_servers.{SERVER_KEY.replace('-', '_')}]\n"
        f"command = {json.dumps(command[0])}\n"
        f"args = [{args}]\n"
    )


def register(*, print_only: bool = False) -> str:
    """Register via ``codex mcp add`` or print the TOML equivalent."""
    snippet = config_snippet()
    if print_only:
        return f"Add this to ~/.codex/config.toml:\n{snippet}"

    cli_report = register_via_cli("codex", "Codex", [], snippet=snippet)
    if cli_report is not None:
        return cli_report
    return f"Codex CLI not found. Add this to ~/.codex/config.toml:\n{snippet}"
