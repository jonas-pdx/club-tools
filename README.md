# club

Python command-line utilities for ClubExpress.

## Install

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/club --help
```

Activate the environment (`source .venv/bin/activate`) to use `club` directly.

## Configure

`club` reads `~/.config/club/club.yaml` when present. Use `--config FILE` to select
another file; an explicitly selected file must exist. Start from
[club.example.yaml](club.example.yaml), replace the credential placeholders, and
make the config readable only by its owner (`chmod 600`). Quote passwords and
numeric usernames in YAML.

Command-line values override YAML values, which override built-in defaults.
Common options work before or after the subcommand:

| Option | YAML key | Default |
| --- | --- | --- |
| `--host`, `-H` | `host` | `https://www.example.org` |
| `--username`, `-u` | `username` | none |
| `--password`, `-p` | `password` | none |
| `--authmode`, `-a` | `authmode` | `auto` |
| `--tokenfile`, `-t` | `tokenfile` | `~/.local/state/club/tokenfile` |
| `--maxrequests` | `maxrequests` | `8` simultaneous requests |
| `--delay` | `delay` | `0.25` seconds |
| `--jitter` | `jitter` | `0.25` seconds |
| `--output` | `output` | `text` (automatic color on a capable TTY) |

`--config` selects the YAML file and is not itself a YAML option. `~` expands to
the current user's home. Relative paths resolve from the working directory.
Set `host` to your ClubExpress origin before connecting. The default
`https://www.example.org` is a placeholder. The club ID remains fixed at 454497;
changing the host alone does not make this tool compatible with another club.

## Commands

```sh
club login                         # Create session token via ClubExpress login
club check                         # Validate session token; log in if needed
club check --authmode fail          # Validate only; never submit credentials
club --config ./private.yaml login  # Always force a new session
```

`login` always authenticates using a fresh cookie jar, including with
`--authmode fail`. It verifies a logged-in page before replacing the tokenfile.
A failed login leaves the previously saved tokenfile untouched.

`check` first tries the saved session against ClubExpress. In `auto` mode, a
missing, unreadable, malformed, expired, wrong-host, or rejected session triggers
one login attempt and one retry. A valid token does not require credentials.
In `fail` mode, it never attempts login. A session that cannot be validated
(including a network failure) is treated as invalid.

Success exits 0 and prints `Session token created` or `Session token valid`.
Authentication failures exit 1 with exactly one of these lines on STDERR:

| Situation | STDERR |
| --- | --- |
| Missing token with `authmode: fail` | `Session token missing` |
| Invalid token with `authmode: fail` | `Session token invalid` |
| Failed login or rejected retry after login | `Authentication failed` |

Usage, configuration, and tokenfile write errors exit 2 with a diagnostic.

The tokenfile is a versioned JSON cookie jar, scoped to its host. It preserves
cookie domains, paths, expiry, and flags; this is not a JWT or API bearer token.
Successful checks save refreshed cookies. Writes are atomic with mode `0600`;
new state directories use `0700`. Credentials are never included in this file or
printed by the CLI. A newly created session is kept even if its cookies have no
persistent expiry, so later CLI invocations can reuse it.

The login flow is adapted from badgefile's `ClubExpressClient`. It submits the
ASP.NET form and its hidden fields over HTTPS, then checks for a logout control
on the home page. An HTTP 200 response or a nonempty cookie jar alone is not
accepted as proof of login. MFA/CAPTCHA flows are not implemented.

## Event management

```sh
club event ls
club event ls --after 2026-10-01 --before 2026-12-31 --output yaml
club event add --title 'Example event' --starts-at '2034-03-14 10:00' \
  --ends-at '16:30' --category tournament --location 'Example venue'
```

`ls` includes **all statuses, types, and chapters**, starting today in the local
machine's timezone unless `--after` is supplied. Bounds are inclusive: start date
on/after `--after`, finish date on/before `--before`. This is containment, not overlap.
A cancelled or creating event can appear. All result pages are collected and their
counts checked before output; a failed/inconsistent page produces an error, not a
partial successful inventory. Full titles come from the manager's Share metadata.
The list includes IDs, start dates, status, category, type, chapter, registration
and waitlist counts/caps, and view URLs. Unknown capacities remain null, with raw
CE text retained. It does not fetch every detail page or validate anonymous access.

`add` creates a **QuickEvent** and reloads its editor and event-view URL to verify
it. The required options are `--title`, `--starts-at`, and `--category`.
Categories: `admin`, `chapter`, `livestream`, `onlineclass`, `tournament`, `usgc`.

| Options | Meaning/default |
| --- | --- |
| `--ends-at` | Full date/time or time only (start date assumed); defaults to start |
| `--contact` | AGA member number, resolved to CE ID; default no contact |
| `--show-contact-email` | `false`, `everyone` (default), `members` |
| `--show-phone`, `--show-cell` | Same audience choices; default `false` |
| `--notify-on-registration` | `true`/`false`; default `false` |
| `--location-type` | `physical` (default) or `virtual` |
| `--location`, `--address`, `--city`, `--state`, `--zip`, `--country` | Venue/address; CE state/province and three-letter country codes, e.g. `WA`/`USA`, `ON`/`CAN` |
| `--show-map-link` | `true`/`false`; default `false` |
| `--phone`, `--url` | Venue phone and website |
| `--video-link`, `--meeting-id`, `--meeting-passcode` | Conferencing fields |
| `--registration` | `optional` (default), `recommended`, `required`, `required_by_close`, `rsvp`, `admins_only`, `unavailable`, `closed`, `external` |
| `--registration-url` | Required for external registration; separate from venue `--url` |
| `--registration-closes-at` | Required for `required_by_close`; same date/time syntax as start |

Times use `YYYY-MM-DD HH:MM`; `--ends-at` also accepts `HH:MM`.
Supplied wall-clock times are preserved. Seconds and UTC offsets are not accepted,
since CE does not retain them. Creation/edit output uses the same minute precision.
The registration closing control stores only a date; output reports that its time
cannot be retained. Registration defaults to scope Everyone;
RSVP enables CE's available response choices. Other QuickEvent settings retain
CE's defaults (including visibility to everyone). No fees are collected by these
QuickEvents. Creating an event does not register anyone or send an announcement.

All successful commands support `--output text|color|yaml|json`, also configurable
as `output:` in YAML. Text is human-readable, automatically colored on a capable
TTY (`NO_COLOR` disables automatic color); `color` forces highlighting. YAML/JSON
contain only structured data on stdout. Errors remain on stderr with nonzero exit.

Writes are submitted once. If the connection fails after submission, inspect
`event ls` before retrying: CE has no idempotency key and another `add` could create
a duplicate. A verification error includes the saved event ID when known.

Update a QuickEvent by ID, specifying only the fields to change:

```sh
club event update 123456 --title 'New title'
club event update 123456 --show-phone false --notify-on-registration false
club event update 123456 --location '' --contact none
club event rm 123456
```

`update` accepts the same event options as `add`, with none required individually;
at least one must be supplied. Omitted options retain their saved values, including
contact, dates, registration settings, and rich description. Explicit `false`
values turn toggles off, empty strings clear text fields, and `--contact none`
removes the contact. CE also resets its contact visibility settings on removal;
the command reports that dependent reset. A time-only `--ends-at` uses the saved start date (or the new
start date when supplied in the same command). Changing a start never silently
moves the end: the resulting dates must remain valid. Country/state/postal code
and registration mode/dependent fields must also form a valid combination; supply
related options together when needed. For example, switching to external
registration requires `--registration external --registration-url https://...`.
Subsequent changes to that URL can be made alone.

`rm` deletes the identified QuickEvent and verifies disappearance from the
all-status manager listing. It refuses nonzero or unknown registration counts.
CE may continue rendering a deleted event's old URL; output reports that behavior.
Both commands invalidate local detail caches for that event ID and host.

The Python methods are `QuickEvents(client).edit(event_id, **changes)` and
`.delete(event_id)`. Both additionally accept `expected_title=...` as an optional
identity check. Writes are not automatically retried. See
[live findings](docs/quickevents.md).

## Cached event details

```sh
club event 3083592 --name "Syracuse Fall Self-Pair Tournament" --max-age 3600
club event 3083592 --name "Syracuse Fall Self-Pair Tournament" --max-age 0
```

The command emits YAML. `--max-age` defaults to `86400` seconds (24 hours);
use `0` to force a refresh or `none` to accept any valid cached age.
`--max-age-secs` remains an alias. The Python API also defaults to 86400 seconds
and accepts explicit `None` for any age. Positive values accept a record while its age is at
most that many seconds. A missing or malformed cache is refreshed in every mode.
Cache hits perform no HTTP requests and require no session credentials, including
in `authmode: fail`. Cache misses/refreshes obey the normal authentication policy.

Files live under `~/.local/state/club/events/`, for example:

```text
syracuse-fall-self-pair-tournament--3083592.yaml
```

The title becomes a deterministic lowercase ASCII slug; the numeric event ID
prevents collisions between events with identical titles. Unsupported/empty slug
text falls back to `event`. Different hosts get an additional host hash suffix.
IDs are supplied from the manager inventory; this command does not guess an event
ID from a title or search for a matching event. A title change renames the file
under the same ID lock, and old names can still resolve the cached event by ID.

Every record includes `last_refreshed` in the requested format, e.g.
`2026-10-03 00:04_34 +0000`. Timestamps use UTC and second precision. Cached records
also include host, schema version, and a refresh revision used for coordination.
Writes are atomic and private (`0600`), with per-event thread/process locks. Readers
waiting for a forced refresh reuse that refresh's result. Sequential forced reads
still refresh each time. A failed refresh raises an error and preserves the previous
cache; it does not quietly return stale data when a fresh result was requested.

The current parser extracts full title, description text/HTML, date/time, location,
category, registration information and registration action from the authenticated
View page. Postback action URLs point to the event page (with `#register_section`
when present). It never submits registration, edit, or reset controls. It retains
raw date/location text, and leaves timezone/public visibility unknown when not
established. Manager-only fields such as lifecycle status/counts are not invented;
merge these details with the inventory by event ID. Public URL validation is a
separate operation, not implied by an authenticated detail fetch. The bulk inventory
enrichment workflow described in [the investigation](docs/events-interface.md) remains a proposal; `event ls` implements the administrative inventory.

The Python API supports injected caches/directories and fetchers:

```python
from club.events import EventDetails

record = EventDetails(client).read(
    "Syracuse Fall Self-Pair Tournament",
    event_id="3083592",
    max_age_secs=3600,  # None accepts any cached age
)
```

## Blogs (read-only)

```sh
club blog ls                              # All posts from all blogs
club blog ls 4964                         # Posts from one blog
club blog get 32796                       # Content and metadata by post ID
club blog ls --max-age 0 --output json     # Force a complete refresh
club blog get 32796 --max-age none --output yaml
```

`ls` reads the authenticated Blogs Manager, including **closed blogs, drafts,
and offline posts**. It returns a `blogs` inventory (including empty blogs) and
flat `posts` rows with post/blog IDs, blog title/visibility, post title, status,
published date, visible flag, view count, and view URL. Total counts include
unpublished records. All pages are collected, IDs and counts are checked, and
blog counts are checked again before caching. A partial or inconsistent fetch
fails without replacing the previous cache. Unknown blog IDs are errors.

`get` resolves a post ID through the all-blog inventory and reads its editor
using GET only, including for drafts and offline posts. It returns inventory
metadata plus the selected author, summary, tags, content HTML and plain text,
and the publication time as a local wall clock; timezone remains unknown.
Images, links, and embedded videos remain in HTML; media files are not downloaded.
The editor's available tag list is not confused with tags assigned to the post.
Unavailable tag metadata is null. No save, publish, subscribe, delete, or comment
controls are submitted. Reading the editor avoids incrementing public view counts.

All three commands support `--output text|color|yaml|json` and `--max-age`
(alias `--max-age-secs`): **86400 seconds** by default, **0** to force refresh,
and **none** to accept any valid cached age. Valid cache hits need no login or
network requests. Expired, missing, or malformed caches refresh under the normal
authentication policy. A refresh failure raises an error, retaining the old file
without serving it as fresh data.

Caches live under `~/.local/state/club/blogs/`: `inventory.yaml`,
`inventory-{blog_id}.yaml`, and `post-{post_id}.yaml`, with host-specific suffixes
for other origins. All-blog and single-blog snapshots expire independently.
Files are atomic and private (0600), include `last_refreshed` in UTC, and use
thread/process locks and refresh revisions to share concurrent forced refreshes.
Manager pagination is serialized and respects the configured request limiter.

An uncached `get` may first need a complete inventory. Its inventory lookup obeys
the same expiration; if the post is missing from a cached inventory, that inventory
is refreshed once before reporting not found. `get --max-age 0` refreshes both the
inventory and content. `inventory_last_refreshed` identifies the snapshot supplying
view counts, visibility, and blog metadata; these are not an atomic snapshot with
the editor content. CE provides no transactional read across all pages.

Python: `Blogs(client).list(blog_id=None, max_age_secs=86400)` and
`Blogs(client).get(post_id, max_age_secs=86400)`. Both accept an injected
`BlogCache(host, directory=...)` via the `Blogs` constructor.

## Chapter directory

```sh
club chapter ls
club chapter ls --output json
club chapter ls --max-age 0 --output yaml
club chapter ls --max-age none
```

Lists all chapters exposed by CE's **public Chapter Finder**, combining the map
and organization tree so chapters without map coordinates are included. It reads
each chapter's public popup for name, address/postal text, contact name, phone,
email, website, description, and organization parent. Records also contain the
CE map ID, marker name, coordinates, organization path, and org-chart URL.
The CE map ID is distinct from the chapter number sometimes included in the marker
name. Missing fields remain null; address and meeting descriptions retain CE's
unstructured text. Hidden/admin-only chapters and private administrators are not
part of this public directory. No login is required, including in `authmode: fail`.

`--output text|color|yaml|json` uses the shared renderer and configuration defaults.
The inventory includes `total`, `chapters`, source scope, and `last_refreshed`.

The complete inventory is cached atomically at
`~/.local/state/club/chapters/inventory.yaml` (host-specific filename for other
origins). `--max-age` / `--max-age-secs` defaults to 86400 seconds; `0` forces a
refresh and `none` accepts any valid cached age. Cache hits make no requests.
Malformed caches refresh automatically. Concurrent refreshes share a lock;
waiting forced refreshes reuse the completed result. Cache files are private
(`0600`) and timestamps use the same UTC format as event details.

A refresh fetches chapter details concurrently through `CETaskPool`, with one
session per worker, initialized by visiting Chapter Finder before fetching popups.
`--maxrequests` caps concurrency (default 8); `--delay` and
`--jitter` space request starts globally across discovery, details, and verification.
A connection failure or timeout retries the read-only GET once through the same
limiter. Discovery and final verification remain sequential. It checks the
map and tree again after collecting details and fails if directory membership or
map metadata changed. Failed or incomplete refreshes leave the previous cache
intact and return an error, without emitting partial results or silently serving
stale data. CE offers no transactional snapshot, so changes to individual popup
fields during collection cannot be ruled out. A full refresh currently takes
roughly a minute with the default request spacing.

Python callers can use `Chapters(client).list(max_age_secs=86400)` and inject a
`ChapterCache(host, directory=...)` for an isolated cache.

## Chapter management

```sh
club chapter add --parent Texas --name 'Example Go Club' --description 'Meet Tuesdays'
club chapter update 1234567 --description 'Meet Wednesdays' --url 'https://example.org/'
club chapter update 1234567 --description '' --url ''
club chapter rm 1234567
```

`update` and `rm` require the **internal CE chapter ID** returned by `add` or
`chapter ls`, never a name or Chapter Number. Omitted update options are preserved;
an empty string clears an optional text field. All commands support the shared
`--output text|color|yaml|json` settings and normal CE authentication.

`add` requires `--name` and `--parent` (the full parent state-group name or its
internal CE ID). It creates a **Pending** chapter, so it will not yet appear in the
public `chapter ls` directory. Creation selects the existing **Master Membership
Dues** financial account and no committee, and leaves mobile-channel creation
unchecked. It fails if that existing account cannot be identified. It does not
create an account, committee, or channel. CE assigns a timezone if the new form
leaves it unspecified; the result includes its ID. Activation remains a manual
CE action.

Supported details are `--name`, `--short-name`, `--number` (editable Chapter Number,
not the internal ID), `--address`, `--address2`, `--city`, `--state` (postal state
code), `--zip`, `--latitude`, `--longitude`, `--contact-name`, `--contact-title`,
`--phone`, `--fax`, `--email`, `--url`, and `--description`. Coordinates must be
supplied together and be finite numbers within geographic bounds. CE field
lengths and current select choices are checked before submission. The new form's
country default is retained; existing country values are preserved. There are no
options for status, parent changes on update, country changes, membership approval,
renewal notices, financial settings, committee settings, fees, private notes, or
administrator assignments.

Writes use a fresh authenticated admin tree (including pending and closed chapters)
and editor, and verify saved values by reopening the editor. Unrelated editor
settings are preserved. Removal requires a leaf chapter, an explicitly empty
administrator list, and an explicitly empty member search. No dependencies are
removed automatically. Deletion is verified against the admin tree, not the
public map. CE enforces its own deletion constraints as well.

Saves and deletions are submitted **once**, with automatic redirects disabled;
CE's destructive deletion GET is never passed through authentication retries.
On an uncertain outcome, inspect Organization Data before retrying, especially
`add`. A verification mismatch reports the internal ID and does not attempt a
repair. The public inventory cache is invalidated before a write attempt under
the same lock used by refreshes, so a concurrent refresh cannot publish stale data
after the write.

No email-suppression guarantee is made: no chapter-record notification was found
in the inspected CE settings, but this command does not control server-side email
or downstream ChapterX/Azure processing.

Live validation on October 2, 2026 used only temporary Pending chapters. It covered
creation, partial updates, renaming, address/coordinate changes, clearing optional
text, and removal. Both test chapters were deleted. Detailed before/after captures
of all 161 pre-existing chapters (editor fields, administrator lists, and fee-form
controls), plus the organization tree, matched exactly after excluding capture
timestamps and transport state. The private audit is retained locally under
`~/.local/state/club/audits/chapter-management-20261002/`; it is not committed.

## CE task pool and request limits

`--maxrequests` is a positive integer; delay and jitter are finite, nonnegative
decimal seconds. Successive HTTP request starts are separated by at least
`delay + uniform(0, jitter)` across a pool, not independently per worker. The first
request can start immediately. The in-flight cap holds until the response body
finishes. Authentication and redirect hops use the same limiter; transport-level
automatic retries are disabled. Streaming responses are not supported.

```python
from concurrent.futures import as_completed
from club.config import Options
from club.events import EventDetails
from club.tasks import CETaskPool

options = Options(maxrequests=8, delay=0.25, jitter=0.25)
# In CLI code, use load_options(parsed_args) to include YAML/credential defaults.
events = [("3083592", "Syracuse Fall Self-Pair Tournament")]

def details(client, event_id, title):
    return EventDetails(client).read(title, event_id=event_id, max_age_secs=3600)

with CETaskPool(options) as pool:
    jobs = [pool.submit(details, event_id, title) for event_id, title in events]
    # submit() returns immediately. Other work can run here.
    for job in as_completed(jobs):
        record = job.result()  # returns the record, or raises that task's exception
```

A task is any callable taking its worker's `ClubClient` first. Optionally wrap it
as `CETask(name, operation)`. Standard Future methods support `done()`,
`result(timeout=...)`, and cancellation before execution. Exiting the pool context
waits for jobs and closes sessions; `close(cancel_pending=True)` cancels queued
jobs and waits for running jobs. Tasks should not synchronously wait for other
jobs in the same exhausted pool.

Each worker owns a separate requests session and connection pool. Shared tokenfile
locking coalesces successful login refreshes, and an older in-flight response cannot
overwrite a newer tokenfile. A `ClubClient` instance is for one worker at a time;
submit work through the pool instead of sharing a raw client between threads.

A pool's limiter can be changed while it runs:

```python
pool.limiter.configure(maxrequests=2, delay=0.5, jitter=0.1)
```

Changes govern new starts; existing requests finish normally. Worker count defaults
to the original maxrequests and does not resize; set `workers=` when constructing
a pool if more task slots are needed. HTTP limits are shared **within one pool**;
separate pools/processes have independent rate budgets. Cache and tokenfile locks,
unlike the rate limiter, also coordinate separate processes. Reuse one pool for a
batch. Server-side search state can still be shared through session cookies, so
keep manager search/pagination sequences serial; independent event-detail GETs
can run concurrently.

## Ad hoc reports

```sh
club report ls
club report show 'Membership Updates Since Date'
club report run MemChapX --out members.csv
club report run ChapterX --out chapters.csv
club report run 'Membership Updates Since Date' SinceDate=2026-10-01 --out updates.csv
```

Reports are discovered from ClubExpress, so new compatible reports require no
CLI registration. Use a unique name, full folder path, or report ID. `show`
describes the parameters; supply each prompt explicitly as `NAME=VALUE`.
`SinceDate` is inclusive and uses `YYYY-MM-DD`.

Without `--out`, `run` writes only CSV to stdout, suitable for piping or
redirection. With `--out FILE`, it saves the CSV atomically and prints a summary
including row count and elapsed seconds. `--output json` selects JSON for
listings, report descriptions, and file summaries; it does not change CSV data.

See [the report interface](docs/reports.md) for parameter types, empty results,
timeouts, and extension points.

## Task guides

- [Create session token via ClubExpress login](skills/create-session-token.md)
- [Validate session token](skills/validate-session-token.md)
- [List events](skills/list-events.md)
- [Create a QuickEvent](skills/create-quickevent.md)
- [Update or remove a QuickEvent](skills/update-remove-quickevent.md)
- [Read cached event details](skills/read-event-details.md)
- [Run concurrent CE tasks](skills/run-ce-tasks.md)

These are project-local LLM task guides; they are not installed globally.

## Development

```sh
python -m unittest discover -s tests -v
```

The tests use a local HTTP server and require no real credentials. The shared
`ClubClient.authenticated(request, accepted)` helper implements the single-login,
single-retry policy for future commands. Request callbacks must recognize auth
rejection; retry only operations safe to repeat after rejection. Use the shared
option parser and config loader for additional subcommands.

## Documents (read-only)

```sh
club doc ls --output json
club doc get 1093225
club doc get 1093225 --out ./ratingquestions.pdf
club doc get 1093225 --metadata-only --output yaml
club doc ls --max-age 0
```

`ls` traverses the administrative folder tree, including hidden folders and
restricted documents, and checks each folder's direct document count. Results
include a folder inventory with hierarchy, access settings and website visibility,
and document rows with ID, title, folder path, creation date, visibility, rating,
download count/count-since date, format and download URL. Missing dates and ratings
are null. Folder restrictions and document visibility are separate; a Public
record does not by itself establish anonymous access.

The approvals queue is checked and pending records are included by ID, resolving
missing folder membership through the editor. The tree and queue are checked again
after collection. Unknown layouts, duplicate IDs, count changes, and unexpected
pagination fail rather than return a partial successful listing. The current live
library has 248 documents in 13 folders, including 11 documents in hidden folders;
its approval queue is empty. Pending-row handling has offline coverage but has not
been validated with a live pending record. CE does not provide an atomic snapshot.

`get` resolves a numeric document ID through the inventory and reads its editor
using GET only. It adds description, authors, revision date, assigned tags,
filename, folder metadata and the inventory refresh timestamp. By default it also
downloads the file into a private cache and returns `local_path`, `size_bytes`,
`content_type` and `sha256`. `--out FILE` atomically copies it to the requested path,
replacing an existing file. `--metadata-only` skips the file download; it cannot be
combined with `--out`. Binary stdout (`--out -`) is not supported.

Downloads start at the authenticated CE document handler and follow validated
storage redirects. Login/error HTML is rejected. Files are buffered in memory by
the existing request limiter; this implementation is intended for ordinary document
sizes, not large video archives. HTML documents are currently rejected as well.
No save, approve, delete, reset-count, upload, or notification actions are submitted.
Downloading may affect CE download counters, depending on server behavior.

Both commands support the shared text/color/yaml/json formats and `--max-age`
(alias `--max-age-secs`): 86400 seconds by default, 0 to refresh, and none to accept
any valid cached age. Inventory, metadata-only and downloaded records expire
independently. A forced `get` refreshes the inventory and document. Valid cache hits
require no login or requests; downloaded cache hits verify the file's SHA-256.
Missing IDs trigger one inventory refresh before reporting not found.

Caches live under `~/.local/state/club/documents/` with host-specific filenames,
private atomic writes, and process/thread locks. Failed refreshes preserve old
records without serving them as fresh. Content-addressed file versions are retained
so replacing a download cannot invalidate an older record; old versions are not
automatically pruned.

Python: `Documents(client).list(max_age_secs=86400)` and
`Documents(client).get(document_id, max_age_secs=86400, metadata_only=False, out=None)`.
Tests can inject `DocumentCache(host, directory=...)`. See the
[endpoint investigation](docs/documents-interface.md) for source details.
