import argparse
import sys

import requests
import yaml

from .events import EventDetails, EventDetailsError, DEFAULT_MAX_AGE, validate_max_age

from .config import load_options
from .session import AuthError, ClubClient


def cache_age(value):
    if value.lower() in {"null", "none"}:
        return None
    try:
        age = float(value)
        validate_max_age(age)
        return age
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def parser():
    shared = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    shared.add_argument("--config", metavar="FILE", help="YAML defaults (default: ~/.config/club/club.yaml)")
    shared.add_argument("--host", "-H", help="ClubExpress origin (default: https://www.usgo.org)")
    shared.add_argument("--username", "-u", help="ClubExpress username")
    shared.add_argument("--password", "-p", help="ClubExpress password")
    shared.add_argument("--authmode", "-a", choices=["auto", "fail"], help="Refresh rejected sessions automatically, or fail (default: auto)")
    shared.add_argument("--tokenfile", "-t", metavar="FILE", help="Session cookie file (default: ~/.local/state/club/tokenfile)")
    shared.add_argument("--maxrequests", type=int, help="Maximum concurrent HTTP requests (default: 8)")
    shared.add_argument("--delay", type=float, help="Minimum seconds between request starts (default: 0.25)")
    shared.add_argument("--jitter", type=float, help="Maximum additional random seconds between starts (default: 0.25)")
    root = argparse.ArgumentParser(prog="club", description="ClubExpress utilities for the American Go Association", parents=[shared])
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("login", parents=[shared], help="Create session token via ClubExpress login", description="Always authenticate and replace the saved session token, even in authmode fail.")
    commands.add_parser("check", parents=[shared], help="Validate session token", description="Validate the saved session; authenticate once if necessary unless authmode is fail.")
    event = commands.add_parser("event", parents=[shared], help="Read cached event details, refreshing when needed")
    event.add_argument("event_id", help="ClubExpress numeric event ID")
    event.add_argument("--name", required=True, help="Event title for the human-readable cache filename")
    event.add_argument("--max-age", "--max-age-secs", dest="max_age_secs", type=cache_age, default=DEFAULT_MAX_AGE, help="Maximum cache age in seconds (default: 86400); 0 refreshes, none accepts any age")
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
        elif args.command == "event":
            record = EventDetails(client).read(args.name, event_id=args.event_id, max_age_secs=args.max_age_secs)
            print(yaml.safe_dump(record, sort_keys=False, allow_unicode=True), end="")
        else:
            client.check()
            print("Session token valid")
        return 0
    except AuthError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (EventDetailsError, requests.RequestException):
        print("Event details request failed", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError:
        print("Cannot read or write club state files", file=sys.stderr)
        return 2
    finally:
        if client is not None:
            client.close()
