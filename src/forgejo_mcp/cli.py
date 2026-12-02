"""Local terminal entry points and the shared stdio launch command."""

import argparse
import asyncio
import sys
from importlib.metadata import version


def _serve(_args: argparse.Namespace) -> None:
    """OpenAI: Run the MCP transport with stdout reserved for protocol frames."""
    from .server import serve

    serve()


def _doctor(args: argparse.Namespace) -> int:
    """OpenAI: Check an installed process and optionally probe Forgejo reachability."""
    from .diagnostics import doctor

    return asyncio.run(doctor(args.instance))


def _verify(args: argparse.Namespace) -> int:
    """OpenAI: Read the same permission fixtures over two authenticated MCP routes."""
    from .diagnostics import verify

    return asyncio.run(verify(args))


def main(argv: list[str] | None = None) -> int:
    """OpenAI: Parse local commands and return a process exit status."""
    from .account_cli import register as register_accounts
    from .accounts import AccountError
    from .diagnostics import DiagnosticError
    from .hosts import register as register_hosts

    parser = argparse.ArgumentParser(
        prog="forgejo-mcp", description="Connect a local MCP host to Forgejo."
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {version('llk-forgejo-mcp')}"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="start the stdio MCP server").set_defaults(handler=_serve)
    doctor = commands.add_parser("doctor", help="check the local MCP handshake")
    doctor.add_argument("--instance", help="also probe the instance API and OAuth discovery")
    doctor.set_defaults(handler=_doctor)
    verify = commands.add_parser("verify", help="verify reads and permissions with OAuth and PAT")
    verify.add_argument("--oauth", required=True, help="OAuth account alias")
    verify.add_argument("--pat", required=True, help="PAT account alias")
    verify.add_argument("--allow", required=True, help="readable private repository, owner/name")
    verify.add_argument("--deny", required=True, help="existing private repository denied to both aliases")
    verify.add_argument("--issue", type=int, help="optional issue number in the readable repository")
    verify.add_argument("--pr", type=int, help="optional pull request number in the readable repository")
    verify.set_defaults(handler=_verify)
    register_accounts(commands)
    register_hosts(commands)
    args = parser.parse_args(argv)
    try:
        return args.handler(args) or 0
    except (AccountError, DiagnosticError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("已取消。", file=sys.stderr)
        return 130
