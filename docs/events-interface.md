# Events listing investigation and proposed data structure

Inspected 2026-10-02 using the authenticated Events Manager at:
https://www.example.org/content.aspx?page_id=4004&club_id=454497&actr=3

Only login, search/filter and export/report requests, pagination GETs, and
event-view GETs were used. No events or registrations were created, edited, submitted, refreshed,
cancelled, archived, copied, or deleted. Registration buttons were inspected,
not activated. The proposal below is not an implemented CLI command.

## Listing and filters

A fresh page provides the search form. POST its current hidden ASP.NET fields
(including ViewState and any split ViewState fields), ordinary input values,
and Telerik multi-select state back to the same URL. A normal full-page POST
works; an AJAX delta-response parser is not required.

Set `__EVENTTARGET=ctl00$ctl00$search_button`, `__EVENTARGUMENT=`.

| Purpose | Form field | Value |
| --- | --- | --- |
| Earliest start | `ctl00$ctl00$start_date_text` | `M/D/YYYY`, or blank |
| Latest finish | `ctl00$ctl00$finish_date_text` | `M/D/YYYY`, or blank |
| All organizational levels | `ctl00$ctl00$subgroup$subgroup_id` | `454497` (AGA root and descendants) |
| Association-level events only | same | `-1` |
| State | `ctl00$ctl00$state_dropdown` | `-1` for all |
| Category | `ctl00$ctl00$category_dropdown` | `-1` for all |
| Title | `ctl00$ctl00$title_text` | blank for all |
| Ascending date order | `ctl00$ctl00$sort_by_radiobuttonlist` | `2` (Earliest) |

The initially blank organizational selector had hidden ID `-2`, which returned
the same 346 records as explicitly selecting the AGA root `454497`. Selecting
Club-Level Only (`-1`) returned just 176. Do not use that option to list all chapters.

The multi-select controls are Telerik RadComboBoxes, not ordinary HTML selects.
Their hidden field names use underscores:

- `ctl00_ctl00_event_status_dropdown_ClientState`
- `ctl00_ctl00_event_types_dropdown_ClientState`

The following JSON state worked for **all statuses**:

```json
{"logEntries":[],"value":"","text":"All items checked","enabled":true,"checkedIndices":[0,1,2,3,4,5],"checkedItemsTextOverflows":false}
```

Use `[0,1,2,3]` for all event types. The indices refer to displayed item positions,
not the underlying status/type IDs. Read the current controls and their Telerik
initialization data rather than assuming ordering will never change.

| Status index | ClubExpress value | Display label | Proposed enum | Found |
| --- | --- | --- | --- | ---: |
| 0 | `1` | Creating | `creating` | 9 |
| 1 | `6` | Pending Approval | `pending_approval` | 0 |
| 2 | `8` | Declined | `declined` | 0 |
| 3 | `3` | Active | `active` | 312 |
| 4 | `4` | Cancelled | `cancelled` | 11 |
| 5 | `7` | Archived | `archived` | 14 |

Default status indices are `[0,1,3]`, excluding Declined, Cancelled and Archived.
Separate searches for Pending Approval and Declined also returned no matches.
Read actual event status from each row's **Status** cell, independently of the
filter. Active does not imply upcoming or open for registration.

| Type index | ClubExpress value | Display label | Proposed enum |
| --- | --- | --- | --- |
| 0 | `1` | Single Activity | `single_activity` |
| 1 | `2` | Multiple Activity | `multiple_activity` |
| 2 | `3` | Notifications | `notification` |
| 3 | `0` | QuickEvents | `quick_event` |

Individual rows use singular Notification and QuickEvent. Preserve raw labels.

### Dates: containment, not overlap

Experiments establish these calendar-date semantics for the tested events:

- Start Date is an inclusive lower bound on the **event's start date**.
- Finish Date is an inclusive upper bound on the **event's finish date**.
- Blank bounds are unrestricted.
- Both together require the event to fit inside the range, rather than overlap it.

Evidence:

- Virginia Open (`3067347`) and Minnesota Open (`3079339`) both run October 10–11,
  2026. Range October 10–10 returns neither; October 10–11 returns both;
  October 11–12 returns neither.
- Congress Housing & Meals 2025 (`2460170`) runs July 12–20. July 12–19 excludes
  it, July 12–20 includes it, and July 15–21 excludes it despite overlap.
- Syracuse (`3083592`) runs November 14, 2026, 10:00–16:30. November 14–14 includes
  it: the upper bound does not exclude same-day events merely because they have times.

`ctl00$ctl00$future_dates_linkbutton` is the Future Only postback target. It sets
Start Date to the website's current date (10/2/2026 during inspection) and clears
Finish Date, including an explicitly supplied finish date. Use explicit bounds
for reproducible queries. For an overlap-oriented future command, fetch a broader
range and filter enriched start/end dates locally; do not claim the native search
implements overlap.

With all statuses/types/levels, Start Date 10/2/2026 and blank Finish Date returned
14 events: 12 Active, 1 Creating, 1 Cancelled. This includes far-future 2029 and
2035 records. Public-facing upcoming schedules should explicitly choose statuses,
categories, and any desired horizon rather than assume “Future Only” means public,
active events in the near future.

### Pagination

All statuses/types, blank date bounds, and all levels returned **346 unique event
IDs across 12 pages**, with 30 rows per full page. Follow the provided Next URL:

`/content.aspx?page_id=4004&club_id=454497&page_number=2`

The search criteria persist in the authenticated session. Keep pagination in that
session, and avoid interleaving different searches in the same session. Deduplicate
by `(club_id, item_id)` and compare the final count to the reported total. This is
not a transactionally frozen snapshot if someone else changes events while paging.

## What comes from where

The `.manager-table` provides nine columns: Start Date, Title, Status, Category,
Registrants/Capacity, Waitlisted/Waitlist Cap, Level, Type, Actions.

- Titles may be truncated with `...`; get the full title from the event view's `h2`.
- IDs come from `item_id` in the `a.view-link` URL.
- Level is Association or `Chapter: <name>`. A tournament's city/title does not
  establish its chapter. Category IDs come from the category selector; chapter
  IDs can be resolved from the organizational tree only when the match is unambiguous.
- Numeric pairs such as `22 / 32` and `0 / 99` provide real integer counts/caps.
- `N/A` is not zero. `0 / -` means zero registrants and no numeric cap displayed;
  preserve `-` without claiming verified unlimited capacity. Counts for externally
  registered events can be N/A even if their descriptions mention attendance.

Follow **only the View link**, `page_id=4002`, for enrichment. Its page contains:

- Full title (`h2`).
- Date and Time (`.section.date-time`), including finish date/times and sometimes
  an explicit timezone label/offset.
- Location (`.event-location-text`), with venue/address and sometimes a map or URL.
- Category, Registration Info, and About this event sections.
- Description HTML/text and registration actions.

Do not infer a timezone from the machine running the CLI. Preserve local date/time
and the raw timezone label; set an IANA zone only when it can be established.
An online event can have no Location section and describe its platform only in
free text. Keep that distinction rather than inventing a structured venue.

### Public links and registration

A canonical candidate event URL is:

`https://www.example.org/content.aspx?page_id=4002&club_id=454497&item_id=EVENT_ID`

Remove navigation-only `actr` from public URLs. Validate public access with a fresh,
unauthenticated session, checking both the final URL and event content. HTTP 200
alone is insufficient: archived example `2885535` redirected anonymous visitors
to the calendar (`page_id=4001`) while remaining viewable to the administrator.

**Do not derive public availability from status.** Creating event `3085115` was
anonymously viewable and had an external registration link at inspection time.
Keep status and anonymous access as separate fields.

Inspect action controls by their IDs (e.g. `ctl00_ctl00_user_actions_register_button`
and `ctl00_ctl00_detail_registration_register_button`), not only the text “Register
Now”; wording can be customized, and controls may be disabled or absent.

Observed forms:

- Atlanta `3082774`: external `https://app.baduk.club/r/...` URL.
- Virginia `3067347`: external Google Forms URL.
- Austin `3085115`: external Leago URL, despite Creating status.
- Syracuse `3083592`: top button has `href="#"` and `scrollToRegister()`;
  lower button has `href="#"` and an ASP.NET postback to
  `ctl00$ctl00$detail_registration$register_button`. There is **no direct registration
  URL** to extract. A useful navigation URL is the public event URL plus
  `#register_section`. Use that as the user-facing registration URL, while
  retaining `kind: postback` and its target; it is not a submission endpoint.
- Past Congress Housing `2460170`: anonymous view has no registration action and
  explicitly says registration is closed. Authenticated admin markup can differ,
  so record the access context used when extracting actions.

No registration button was activated and no destination URL was guessed by
submitting a registration form. `registration.action.url` means where a person
goes to register: the actual external href when present, or the event page
(with `#register_section` when available) for a postback. There is no separate
`entry_url` field.

## Proposed standardized record

Use stable snake_case keys, string IDs, ISO dates, nullable typed values, and
separate raw/source values. The following is a **shape**, not an event payload;
comments describe allowed values. Required keys should remain present even when
values are unavailable.

```yaml
id: "3083592"
club_id: "454497"
title: "Syracuse Fall Self-Pair Tournament"
status:
  value: active              # creating|pending_approval|declined|active|cancelled|archived|unknown
  label: Active
  code: "3"
type:
  value: quick_event         # single_activity|multiple_activity|notification|quick_event|unknown
  label: QuickEvent
  code: "0"
category:
  id: "35569"               # null if unresolved
  name: Tournament
chapter:
  level: chapter            # association|chapter|unknown
  id: null                  # resolve from the tree when unambiguous
  name: Syracuse Go Club    # null for association-level events
  raw: "Chapter: Syracuse Go Club"
date:
  start: "2026-11-14"
  finish: "2026-11-14"       # null until enriched/known
  start_time: "10:00:00"    # local wall-clock time, null if absent
  finish_time: "16:30:00"
  timezone: null            # IANA ID only when established
  timezone_label: null      # preserve an explicit source label
  raw: "Saturday, November 14, 2026, 10:00 AM until 4:30 PM"
registration:
  registrants: 0            # integer|null
  capacity: null            # integer|null
  counts_state: available   # available|not_applicable|unknown
  capacity_state: not_specified # numeric|not_specified|not_applicable|unknown
  waitlist:
    size: null              # integer|null; N/A must not become 0
    capacity: null          # integer|null
    state: not_applicable   # available|not_applicable|unknown
    capacity_state: not_applicable
  info: "Registration is recommended"
  action:
    label: Register Now
    kind: postback          # url|postback|none|unknown
    url: "https://www.example.org/content.aspx?page_id=4002&club_id=454497&item_id=3083592#register_section"
    postback_target: "ctl00$ctl00$detail_registration$register_button"
    access_context: anonymous # anonymous|authenticated
location:
  name: "Community Library of DeWitt & Jamesville"
  address:
    lines: ["5110 Jamesville Rd"]
    city: Jamesville
    region: NY
    postal_code: "13078"
    country: US             # normalized only when established; retain raw
  venue_url: null
  online_url: null
  map_url: "http://maps.google.com/maps?q=5110%20Jamesville%20Rd,Jamesville,NY,13078,USA"
  raw: "Community Library of DeWitt & Jamesville\n5110 Jamesville Rd\nJamesville, NY\u00a0\u00a013078\nUSA"
description:
  text: "Come join us for our annual Fall Self-Paired tournament! Games are AGA-rated, registration fee is $10, and everyone gets to select a go book to take home at the end of the day.  Free refreshments provided.  What's not to like?"
  html: "Come join us for our annual Fall Self-Paired tournament! Games are AGA-rated, registration fee is $10, and everyone gets to select a go book to take home at the end of the day.  Free refreshments provided.  What's not to like?" # sanitize before rendering
links:
  view: "https://www.example.org/content.aspx?page_id=4002&club_id=454497&item_id=3083592"
  public: "https://www.example.org/content.aspx?page_id=4002&club_id=454497&item_id=3083592"
public_access:
  state: available          # available|login_required|unavailable|unknown
  checked_at: null          # UTC ISO timestamp when checked
source:
  listed_at: null           # UTC ISO timestamp
  details_state: fetched    # not_fetched|fetched|unavailable|error
  listing:
    title: "Syracuse Fall Self-Pair Tournament"
    title_truncated: false
    date: "11/14/2026"
    registrants_capacity: "0 / -"
    waitlisted_capacity: "N/A"
```

Keep `links.view` even when only administrators can see it; set `links.public`
to null if anonymous event content is not available or has not yet been checked.
Use `public_access.state` to distinguish unchecked from unavailable. Similarly,
`details_state` distinguishes an unfetched description from a fetched page with
no description. `registration.action.kind=none` means no usable control was
observed in the specified access context, not necessarily that every registration
channel is closed.

A list response should wrap records with `schema_version: 1`, normalized query
bounds/statuses/types/chapter selection, `fetched_at`, `total`, `pages_fetched`,
`complete`, and `events`. Mark `complete: false` if any page fails; do not silently
return partial results as an exhaustive list. Detail failures should be recorded
per event without silently dropping the event itself.

## Read-only implementation boundary

Future list tooling should explicitly allow search/future-date postbacks and
pagination/view GETs. The Actions column also includes **Refresh Event** as a GET
link with `action=reset`, whose confirmation says it clears/reloads event-related
data. GET is therefore not a sufficient safety criterion: do not follow arbitrary
action links. Exclude edit, copy, archive/delete, reset, RSVP, and registration
submission actions from list/enrichment code.

## Bulk-source follow-up (2026-10-02)

### Event List CSV

The read-only Event Export popup is:

`/popup.aspx?page_id=4038&club_id=454497`

Fetch its current form, retain the hidden ASP.NET fields, and POST:

- `__EVENTTARGET=ctl00$save_button` (the visible button says Export).
- `ctl00$export_radiobuttonlist=1` (Event List).
- `ctl00$start_date=` and `ctl00$finish_date=` for all dates.
- `ctl00$subgroup$subgroup_id=-2` (All Events, the default).

This produces a CSV attachment named `event_information_data.csv`. A single
export returned **346 rows, 28 columns, 304,840 bytes**. Specifying Start Date
10/02/2026 and blank Finish Date returned 14 rows. This is a separate form from
Events Manager: do not reuse the manager's control names or its ViewState.

The full column list is:

```text
Start Date, title, Short Description, Location, Location Address,
Location City, Location State/Province, Location Zip/Postal Code,
Location Country, Metro Area, Location Phone, Location Website,
Category Name, Primary Contact Name, Primary Contact Email,
Primary Contact Phone, Primary Contact Cell Phone, Event Rules,
Event Type, Quick Event?, Visibility, Registration Type, Fee Type,
Payment Type, Track Attendance?, Attendance Credit?, Avoid Dup. Regs.?,
Companions Allowed
```

Useful bulk data: complete titles, start date/time, descriptions, structured
locations, category names, visibility and registration settings. Contact columns
are available but are not needed for the requested event schema.

Important limitations:

- **No event ID, chapter, lifecycle status, finish date/time, timezone,
  registration/waitlist counts/caps, public event URL or registration URL.**
- Short Description is not guaranteed to be the full About this event body.
  339/346 rows had a nonempty description; maximum observed length was 1,983
  characters. This is an observation, not a proven platform length limit.
- After whitespace/quote normalization, the export description matched the
  visible body for Syracuse, Atlanta, Austin, and Virginia. Congress Housing
  (`2460170`) had only **120 characters** in the export versus about **2,061** in
  its detail body. Keep `description.summary` separate from `description.text/html`
  until completeness is established by detail-page inspection.
- CSV titles retain leading/trailing spaces and can change quotation marks.
  Preserve originals; normalize whitespace and quote variants only for matching.
- **Quick Event? was No on all 346 rows**, and Event Type was blank on 211 rows,
  corresponding to the 211 QuickEvents in the manager. Trust manager type, not
  this export flag. Do not map the blank export type to a real event type blindly.
- Visibility is a configured audience label such as Everyone or Members Only;
  it is not lifecycle status and is not proof that an anonymous event URL works.

### Joining the CSV to event IDs

Start date + normalized title + category can identify many rows, but not all.
Accounting for manager title truncation, whitespace, and straight/curly quote
variants produced **328 uniquely matched manager rows and 18 ambiguous rows**
against this snapshot. There were no remaining unmatched rows after normalization.
Several real events share the same title and date, including copies with different
statuses. Never join by row order or silently choose among duplicate candidates.

Use the manager's `(club_id, item_id)` as the authoritative identity. Attach an
export row only when matching is unambiguous, or compare an ID-addressed detail
page before resolving ambiguity. Keep match confidence/provenance in cached data.

### Events and Registrants export

`ctl00$export_radiobuttonlist=2` produces `events_and_registrants.csv`. A restricted
April 14–15, 2024 sample returned 24 participant rows with these fields:

```text
Event Date, Event Start Time, Event Finish Time, Event Category, Event Title,
Registrant Last Name, Registrant First Name, Member Number, Registrant Type,
Registration Status, Attended
```

It adds finish time but not event ID, URLs, full description, or event status.
Registration Status is a participant-registration status. This is not a reliable
complete event inventory (events need not have registrants), and downloading
participant data is unnecessary for the requested listing. Do not use row counts
from this export as the canonical manager's registrant/waitlist counts.

### Event Information report

The report wizard (`page_id=128`, `report_group_id=40`) offers Event Information
(`report_id=206`). Its Next steps allow All Records and CSV output (`output_format=19`),
then request `https://reports.clubexpress.com/create_report.ashx` using fields
prepared by the wizard. The generated report added no stable event ID or
registration URL. Its CSV is a presentation-oriented output: the inspected file
had a nine-column header but mostly seven-field rows, so it is less suitable than
the direct Event List export for structured ingestion.

### Calendar list view

`/content.aspx?page_id=4001&club_id=454497&action=cira&vm=MonthView`
returns a month's event occurrences with full titles, short descriptions, start
times and links containing event IDs in the initial HTML. The expandable More
Info text is already present; no per-event request is needed for that text.

`vm=Future&sif=0` returned 18 occurrences for 13 distinct future events in this
session (12 Active, 1 Cancelled). A wide historical date filter did not turn Future
mode into a historical/all-status inventory. Deduplicate repeated occurrences by
event ID. The calendar is a useful optional source of ID-keyed summaries, but
cannot replace the manager's complete administrative inventory, and its description
is still the short-description field rather than guaranteed full detail HTML.

### Recommended collection strategy

1. **Inventory:** fetch every manager page, with explicit all-status/type/level
   selection, to get stable IDs, statuses, counts, chapter and authoritative type.
2. **Bulk metadata:** fetch Event List CSV once for full titles, start times,
   locations, description summaries and registration/visibility settings. Match
   conservatively; retain ambiguous records for detail resolution.
3. **Comprehensive initial enrichment:** fetch each event view for full description
   HTML, finish date/time, timezone, current registration URL/action, and ambiguous
   joins. These fields are still not supplied by a complete bulk source found in
   this investigation. The export does not eliminate this initial per-event cost.
4. **Public validation:** fetch anonymous views when public availability is required.
   An anonymous view can also supply detail enrichment, so reuse that response;
   fetch an authenticated view only when the anonymous view lacks the event or
   required details. Never infer public availability solely from lifecycle status
   or the export's Visibility field.
5. **Incremental refresh:** refresh manager pages and the single CSV, and reuse
   cached details by stable ID. Prioritize new events, visible bulk-field changes,
   imminent events, and expired detail caches. Store per-source fetch timestamps,
   normalized content hashes, and per-field provenance.
6. **Freshness:** no dependable event modification timestamp was found. A changed
   registration link, finish time, or full description may not change any exported
   field. Bulk hashes are useful signals, not proof that cached details are current.
   Use bounded detail-cache lifetimes and support a forced full refresh. Report
   inventory completeness separately from detail completeness/freshness.

Use connection reuse, modest bounded concurrency for independent detail GETs,
and retry/backoff for transient errors. Do not parallelize different searches
inside one session with shared server-side search state. Concurrent per-event
views must never follow edit/reset/registration action links.

For this snapshot the basic bulk refresh is 12 manager result pages plus one CSV
(download/form setup and authentication requests are additional), rather than
re-fetching 346 detail pages on every run. A fully fresh, fully enriched first
snapshot still needs per-event views for the remaining fields.

Schema additions: `description.summary`, `registration.visibility_raw`,
`registration.type_raw`, per-source timestamps/provenance, and an explicit
`detail_freshness`/cache-age indicator. Existing full description and public access
fields should remain distinct from the bulk summary/configuration fields.
