#!/usr/bin/env bash
# DevGit MCP server on stdio, for Claude Code and other MCP clients.
# Usage: ./mcp.sh --workspace /path/to/workspace [--mode read|safe|full]
# uv provides Python 3.10+ and the mcp package; nothing is installed into the project.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec uv run --quiet --no-project --directory "${SCRIPT_DIR}" --python ">=3.10" --with "mcp>=1.10,<2" \
    python -m devgit.mcp_server "$@"
