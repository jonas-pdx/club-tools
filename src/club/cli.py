import argparse
import sys

import requests

from .documents import Documents, DocumentError
from .blogs import Blogs, BlogError
from .chapters import Chapters, ChapterError
from .chapter_manager import ChapterManager, FIELDS as CHAPTER_FIELDS
from .events import EventDetails, EventDetailsError, DEFAULT_MAX_AGE, validate_max_age

from .config import load_options
from .event_manager import EventManager, EventManagementError, iso_date
from .quick_events import QuickEvents, CATEGORIES, REGISTRATION, AUDIENCE
from .output import render
from .session import AuthError, ClubClient
from .reports import Reports, ReportError, assignments, positive_timeout


def cache_age(value):
    if value.lower() in {"null", "none"}:
        return None
    try:
        age = float(value)
        validate_max_age(age)
        return age
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def boolean(value):
    if value.lower() not in {"true", "false"}:
        raise argparse.ArgumentTypeError("Expected true or false")
    return value.lower() == "true"


def parser():
    shared = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    shared.add_argument("--config", metavar="FILE", help="YAML defaults (default: ~/.config/club/club.yaml)")
    shared.add_argument("--host", "-H", help="ClubExpress origin (default: https://www.example.org)")
    shared.add_argument("--username", "-u", help="ClubExpress username")
    shared.add_argument("--password", "-p", help="ClubExpress password")
    shared.add_argument("--authmode", "-a", choices=["auto", "fail"], help="Refresh rejected sessions automatically, or fail (default: auto)")
    shared.add_argument("--tokenfile", "-t", metavar="FILE", help="Session cookie file (default: ~/.local/state/club/tokenfile)")
    shared.add_argument("--maxrequests", type=int, help="Maximum concurrent HTTP requests (default: 8)")
    shared.add_argument("--delay", type=float, help="Minimum seconds between request starts (default: 0.25)")
    shared.add_argument("--jitter", type=float, help="Maximum additional random seconds between starts (default: 0.25)")
    shared.add_argument("--output", choices=["text", "color", "yaml", "json"], help="Output format (default: text; automatic color on a capable TTY)")
    root = argparse.ArgumentParser(prog="club", description="ClubExpress utilities for the American Go Association", parents=[shared])
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("login", parents=[shared], help="Create session token via ClubExpress login", description="Always authenticate and replace the saved session token, even in authmode fail.")
    commands.add_parser("check", parents=[shared], help="Validate session token", description="Validate the saved session; authenticate once if necessary unless authmode is fail.")
    report = commands.add_parser('report', parents=[shared], help='Discover and run ad hoc reports')
    report_actions = report.add_subparsers(dest='report_command', required=True)
    report_actions.add_parser('ls', parents=[shared], help='List available report names, paths, types, and IDs')
    report_show = report_actions.add_parser('show', parents=[shared], help='Inspect a report and its required parameters')
    report_show.add_argument('name', help='Unique report name, full folder path, or report ID')
    report_run = report_actions.add_parser('run', parents=[shared],
        help='Run a report and download CSV',
        description='Run once and download CSV. Supply prompted parameters explicitly as NAME=VALUE. '
                    'Example: club report run "Membership Updates Since Date" SinceDate=2026-10-01 --out updates.csv')
    report_run.add_argument('name', help='Unique report name, full folder path, or report ID')
    report_run.add_argument('parameters', nargs='*', metavar='NAME=VALUE', help='Parameter assignments; see report show NAME')
    report_run.add_argument('--out', metavar='FILE', default='-', help='CSV destination; default - writes raw CSV to stdout. Named files are replaced atomically.')
    report_run.add_argument('--timeout', type=positive_timeout, default=120, metavar='SECONDS', help='Execution/download timeout after setup (default: 120)')
    doc = commands.add_parser('doc', parents=[shared], help='List and retrieve documents, including hidden folders')
    doc_actions = doc.add_subparsers(dest='doc_command', required=True)
    doc_ls = doc_actions.add_parser('ls', parents=[shared], help='List complete administrative document inventory')
    doc_get = doc_actions.add_parser('get', parents=[shared], help='Retrieve document metadata and cache its file')
    doc_get.add_argument('document_id')
    destination = doc_get.add_mutually_exclusive_group()
    destination.add_argument('--out', metavar='FILE', help='Copy downloaded document to FILE (replaces existing file)')
    destination.add_argument('--metadata-only', action='store_true', help='Retrieve metadata without downloading the file')
    for command in (doc_ls, doc_get):
        command.add_argument('--max-age', '--max-age-secs', dest='max_age_secs', type=cache_age,
                             default=DEFAULT_MAX_AGE, help='Cache age in seconds; default 86400; 0 refreshes; none accepts any age')
    blog = commands.add_parser('blog' , parents=[shared], help='Read cached blog posts and metadata')
    blog_actions = blog.add_subparsers(dest='blog_command', required=True)
    blog_ls = blog_actions.add_parser('ls', parents=[shared], help='List all posts, including drafts and closed blogs')
    blog_ls.add_argument('blog_id', nargs='?', help='Limit to one internal CE blog ID')
    blog_get = blog_actions.add_parser('get', parents=[shared], help='Read post content and metadata by post ID')
    blog_get.add_argument('post_id')
    for command in (blog_ls, blog_get):
        command.add_argument('--max-age', '--max-age-secs', dest='max_age_secs', type=cache_age,
                             default=DEFAULT_MAX_AGE, help='Cache age in seconds; default 86400; 0 refreshes; none accepts any age')
    chapter = commands.add_parser("chapter", parents=[shared], help="List, add, update, and remove chapters")
    chapter_actions = chapter.add_subparsers(dest="chapter_command", required=True)
    chapter_ls = chapter_actions.add_parser("ls", parents=[shared], help="List all public chapters with cached details")
    chapter_ls.add_argument("--max-age", "--max-age-secs", dest="max_age_secs", type=cache_age, default=DEFAULT_MAX_AGE, help="Cache age in seconds; default 86400; 0 refreshes; none accepts any age")
    for action in ['add', 'update']:
        creating = action == 'add'
        edit = chapter_actions.add_parser(action, parents=[shared], argument_default=argparse.SUPPRESS,
                                          help='Create a pending chapter' if creating else 'Update specified chapter details')
        if creating:
            edit.add_argument('--parent', required=True, help='Parent state group: internal CE ID or full name')
        else:
            edit.add_argument('chapter_id', help='Immutable internal CE chapter ID')
        for name in CHAPTER_FIELDS:
            edit.add_argument('--'+name.replace('_', '-'), required=creating and name == 'name')
    remove = chapter_actions.add_parser('rm', parents=[shared], help='Delete an empty chapter by internal CE ID')
    remove.add_argument('chapter_id')
    event = commands.add_parser("event", parents=[shared], help="List, create, update, remove, and read events")
    actions = event.add_subparsers(dest="event_command", required=True)
    listing = actions.add_parser("ls", parents=[shared], help="All statuses and chapters, from today onward")
    listing.add_argument("--after", type=iso_date, help="Inclusive earliest start date (YYYY-MM-DD; default: today)")
    listing.add_argument("--before", type=iso_date, help="Inclusive latest finish date (YYYY-MM-DD)")
    detail = actions.add_parser("show", parents=[shared], help="Read cached event details")
    detail.add_argument("event_id")
    detail.add_argument("--name", required=True)
    detail.add_argument("--max-age", "--max-age-secs", dest="max_age_secs", type=cache_age, default=DEFAULT_MAX_AGE, help="Cache age in seconds; default 86400; none accepts any age")
    for action in ['add', 'update']:
        creating = action == 'add'
        add = actions.add_parser(action, parents=[shared], argument_default=argparse.SUPPRESS,
                                 help='Create a QuickEvent' if creating else 'Update only specified QuickEvent settings')
        if not creating:
            add.add_argument('event_id')
        add.add_argument("--title", required=creating)
        add.add_argument("--starts-at", required=creating, help="YYYY-MM-DD HH:MM; clock time preserved")
        add.add_argument("--ends-at", help="YYYY-MM-DD HH:MM, or HH:MM; " + ("default: starts-at" if creating else "omitted: preserve saved finish"))
        add.add_argument("--category", choices=CATEGORIES, required=creating)
        add.add_argument("--contact", help="AGA member number, or none to clear the contact")
        for option, default in [("show-contact-email", "everyone"), ("show-phone", "false"), ("show-cell", "false")]:
            add.add_argument("--"+option, choices=AUDIENCE, default=default if creating else argparse.SUPPRESS)
        for option in ["notify-on-registration", "show-map-link"]:
            add.add_argument("--"+option, type=boolean, default=False if creating else argparse.SUPPRESS, metavar="true|false")
        add.add_argument("--location-type", choices=["physical", "virtual"], default="physical" if creating else argparse.SUPPRESS)
        add.add_argument("--registration", choices=REGISTRATION, default="optional" if creating else argparse.SUPPRESS)
        for option in ["location", "address", "city", "state", "zip", "country", "phone", "url", "video-link", "meeting-id", "meeting-passcode", "registration-url", "registration-closes-at"]:
            add.add_argument("--"+option)
    remove = actions.add_parser('rm', parents=[shared], help='Delete a QuickEvent without registrations')
    remove.add_argument('event_id')
    return root


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # Preserve the original `club event ID --name TITLE` spelling.
    for i, token in enumerate(argv[:-1]):
        if token == 'event' and argv[i+1].isdigit():
            argv.insert(i+1, 'show')
            break
    args = parser().parse_args(argv)
    client = None
    try:
        options = load_options(args)
        client = ClubClient(options)
        if args.command == "login":
            client.login()
            render({"message": "Session token created"}, options.output)
        elif args.command == 'report':
            reports = Reports(client)
            if args.report_command == 'ls':
                render(reports.list(), options.output)
            elif args.report_command == 'show':
                render(reports.show(args.name), options.output)
            else:
                result = reports.run(args.name, assignments(args.parameters), timeout=args.timeout)
                if args.out == '-':
                    sys.stdout.buffer.write(result.content)
                    sys.stdout.buffer.flush()
                else:
                    render(result.write(args.out), options.output)
        elif args.command == 'doc':
            documents = Documents(client)
            record = (documents.list(max_age_secs=args.max_age_secs) if args.doc_command == 'ls'
                      else documents.get(args.document_id, max_age_secs=args.max_age_secs,
                                         metadata_only=args.metadata_only, out=args.out))
            render(record, options.output)
        elif args.command == 'blog':
            blogs = Blogs(client)
            record = (blogs.list(args.blog_id, max_age_secs=args.max_age_secs) if args.blog_command == 'ls'
                      else blogs.get(args.post_id, max_age_secs=args.max_age_secs))
            render(record, options.output)
        elif args.command == "chapter":
            if args.chapter_command == 'ls':
                record = Chapters(client).list(max_age_secs=args.max_age_secs)
            else:
                manager = ChapterManager(client)
                changes = {k: v for k, v in vars(args).items() if k in CHAPTER_FIELDS}
                if args.chapter_command == 'add':
                    record = manager.add(parent=args.parent, **changes)
                elif args.chapter_command == 'update':
                    record = manager.update(args.chapter_id, **changes)
                else:
                    record = manager.delete(args.chapter_id)
            render(record, options.output)
        elif args.command == "event":
            if args.event_command == "ls":
                record = EventManager(client).list(after=args.after, before=args.before)
            elif args.event_command in {"add", "update"}:
                names = {"title", "starts_at", "ends_at", "category", "contact", "show_contact_email", "show_phone", "show_cell", "notify_on_registration", "show_map_link", "location_type", "registration", "location", "address", "city", "state", "zip", "country", "phone", "url", "video_link", "meeting_id", "meeting_passcode", "registration_url", "registration_closes_at"}
                changes = {k: v for k, v in vars(args).items() if k in names}
                if changes.get('contact') == 'none':
                    changes['contact'] = None
                manager = QuickEvents(client)
                if args.event_command == 'update':
                    if not changes:
                        raise ValueError('event update requires at least one event option')
                    record = manager.edit(args.event_id, **changes)
                else:
                    record = manager.add(**changes)
            elif args.event_command == 'rm':
                record = QuickEvents(client).delete(args.event_id)
            else:
                record = EventDetails(client).read(args.name, event_id=args.event_id, max_age_secs=args.max_age_secs)
            render(record, options.output)
        else:
            client.check()
            render({"message": "Session token valid"}, options.output)
        return 0
    except KeyboardInterrupt:
        print('Interrupted', file=sys.stderr)
        return 130
    except (AuthError, EventManagementError, ChapterError, ReportError, BlogError, DocumentError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (EventDetailsError, requests.RequestException):
        print("ClubExpress request failed", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError:
        print("Cannot read or write club report files" if args.command == 'report' else "Cannot read or write club state files", file=sys.stderr)
        return 2
    finally:
        if client is not None:
            client.close()
