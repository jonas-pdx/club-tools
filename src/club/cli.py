import argparse
import sys

from .config import load_options
from .session import AuthError, ClubClient


def parser():
    shared = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    shared.add_argument("--config", metavar="FILE", help="YAML defaults (default: ~/.config/club/club.yaml)")
    shared.add_argument("--host", "-H", help="ClubExpress origin (default: https://www.usgo.org)")
    shared.add_argument("--username", "-u", help="ClubExpress username")
    shared.add_argument("--password", "-p", help="ClubExpress password")
    shared.add_argument("--authmode", "-a", choices=["auto", "fail"], help="Refresh rejected sessions automatically, or fail (default: auto)")
    shared.add_argument("--tokenfile", "-t", metavar="FILE", help="Session cookie file (default: ~/.local/state/club/tokenfile)")
    root = argparse.ArgumentParser(prog="club", description="ClubExpress utilities for the American Go Association", parents=[shared])
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("login", parents=[shared], help="Create session token via ClubExpress login", description="Always authenticate and replace the saved session token, even in authmode fail.")
    commands.add_parser("check", parents=[shared], help="Validate session token", description="Validate the saved session; authenticate once if necessary unless authmode is fail.")
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    client = None
    try:
        options = load_options(args)
        client = ClubClient(options)
        if args.command == "login":
            client.login()
            print("Session token created")
        else:
            client.check()
            print("Session token valid")
        return 0
    except AuthError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError:
        print("Cannot read or write session token file", file=sys.stderr)
        return 2
    finally:
        if client is not None:
            client.close()
