"""DevGit MCP server: the DevGit tools over the Model Context Protocol (stdio), for Claude Code and
other MCP clients. Calls the DevGit handlers in-process, so no dashboard server or token is needed.

    python -m devgit.mcp_server --workspace /path/to/workspace [--mode read|safe|full]

Needs Python 3.10+ and the `mcp` package (./mcp.sh runs it through uv). Tools live in mcp_tools.py.
"""
import argparse
import functools
import inspect
import logging
import os
import sys
from pathlib import Path

parent = str(Path(__file__).resolve().parent.parent)
if parent not in sys.path:
    sys.path.insert(0, parent)

from devgit import mcp_tools
from devgit.core.git import set_workspace_root

logger = logging.getLogger("devgit.mcp")


def _in_thread(fn):
    """Run a blocking tool in a worker thread so slow git calls don't stall the protocol loop.
    functools.wraps keeps the signature, which FastMCP turns into the tool's input schema."""
    @functools.wraps(fn)
    async def run(**kwargs):
        import anyio
        return await anyio.to_thread.run_sync(functools.partial(fn, **kwargs))
    return run


def build_server(mode: str):
    from mcp.server.fastmcp import FastMCP
    from mcp.server.fastmcp.prompts import Prompt
    from mcp.server.fastmcp.resources import FunctionResource
    from mcp.types import ToolAnnotations

    server = FastMCP("devgit", instructions=mcp_tools.instructions(mode))
    for spec in mcp_tools.tools_for_mode(mode):
        server.add_tool(
            _in_thread(spec.fn),
            name=spec.name,
            description=inspect.cleandoc(spec.fn.__doc__ or ""),
            annotations=ToolAnnotations(
                readOnlyHint=spec.read_only,
                destructiveHint=spec.destructive,
                openWorldHint=spec.remote,
            ),
            structured_output=False,
        )
    for p in mcp_tools.PROMPTS:
        server.add_prompt(Prompt.from_function(p.fn, name=p.name, description=p.description))
    for r in mcp_tools.RESOURCES:
        server.add_resource(FunctionResource(uri=r.uri, name=r.name, description=r.description,
                                             mime_type=r.mime_type, fn=r.fn))
    return server


def _protect_stdio() -> None:
    """Keep the protocol on private copies of stdin/stdout and point fds 0 and 1 at /dev/null and stderr,
    so git, melos or a check command started by a handler can never read or write the protocol stream."""
    proto_in, proto_out = os.dup(0), os.dup(1)
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.close(devnull)
    os.dup2(2, 1)
    sys.stdin = os.fdopen(proto_in, "r", encoding="utf-8")
    sys.stdout = os.fdopen(proto_out, "w", encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="DevGit MCP server (stdio)")
    parser.add_argument("--workspace", "-w", default=os.environ.get("WORKSPACE_ROOT", os.getcwd()),
                        help="Path to workspace root")
    parser.add_argument("--mode", default=os.environ.get("DEVGIT_MCP_MODE", "safe"),
                        help="read | safe (default) | full: which tool tiers to expose")
    args = parser.parse_args(argv)

    if args.mode not in mcp_tools.TIERS:
        parser.error(f"--mode must be one of {', '.join(mcp_tools.TIERS)}")
    workspace = Path(args.workspace).expanduser().resolve()
    if not workspace.is_dir():
        parser.error(f"Workspace does not exist: {workspace}")

    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="[DevGit MCP] %(levelname)s - %(message)s")
    set_workspace_root(workspace)
    mcp_tools.set_mode(args.mode)
    try:
        server = build_server(args.mode)
    except ImportError as e:
        print(f"DevGit MCP needs Python 3.10+ with the 'mcp' package ({e}). Run ./mcp.sh, which uses uv.",
              file=sys.stderr)
        return 1

    _protect_stdio()
    logger.info(f"Serving {len(mcp_tools.tools_for_mode(args.mode))} tools in '{args.mode}' mode for {workspace}")
    server.run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
