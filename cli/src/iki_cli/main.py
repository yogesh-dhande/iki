"""Entry point for the `iki` console script."""

import argparse
import json
import sys
import warnings
from collections.abc import Sequence

from iki_cli import __version__, bundle, deploy, move, plugin, starter


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="iki",
        description="Iki command-line tool.",
    )
    parser.add_argument("--version", action="version", version=f"iki {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    login = commands.add_parser("login", help="Sign in to Iki with a code in your browser.")
    login.add_argument(
        "url", nargs="?", help="Deployment address, such as https://iki.example.com."
    )
    login.add_argument(
        "--no-browser", action="store_true", help="Print the code without opening a browser."
    )
    login.add_argument("--scope", action="append", help="Request this scope. Repeat for more.")
    login.set_defaults(handler=_account)
    logout = commands.add_parser("logout", help="End and forget your saved sign-in.")
    who = commands.add_parser("whoami", help="Show the account Iki sees for this command.")
    who.add_argument("--json", action="store_true", help="Print the API response as JSON.")
    for command in (logout, who):
        command.add_argument(
            "--url", help="Deployment address (defaults to IKI_URL or your sign-in)."
        )
        command.set_defaults(handler=_account)
    plugin.add_commands(commands)
    deploy.add_commands(commands)
    bundle.add_commands(commands)
    move.add_commands(commands)
    starter.add_commands(commands)
    return parser


def _account(args: argparse.Namespace) -> int:
    import iki
    from iki import auth

    try:
        if args.command == "login":
            iki.login(
                args.url, scopes=args.scope or auth.DEFAULT_SCOPES, open_browser=not args.no_browser
            )
        elif args.command == "logout":
            iki.logout(args.url)
        else:
            with iki.Client(args.url) as client:
                account = client.me()
                if args.json:
                    sys.stdout.write(json.dumps(account) + "\n")
                else:
                    sys.stdout.write(f"{account['name']} <{account['email']}> at {client.url}\n")
    except (iki.IkiError, OSError, ValueError) as error:
        sys.stderr.write(f"iki {args.command}: {error}\n")
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 0
    from iki.client import ApiDeprecationWarning
    from iki_spec.builtin import CoreUnavailableError

    try:
        with warnings.catch_warnings(action="default", category=ApiDeprecationWarning):
            result: int = handler(args)
    except CoreUnavailableError as error:
        sys.stderr.write(f"error: {error}\n")
        return 1
    return result
