# Events listing investigation and proposed data structure

Inspected 2026-10-02 using the authenticated Events Manager at:
https://www.usgo.org/content.aspx?page_id=4004&club_id=454497&actr=3

Only login, event-search/filter POSTs, pagination GETs, and event-view GETs were
used. No events or registrations were created, edited, submitted, refreshed,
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

`https://www.usgo.org/content.aspx?page_id=4002&club_id=454497&item_id=EVENT_ID`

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
  `#register_section`, but it is not itself a registration submission URL.
- Past Congress Housing `2460170`: anonymous view has no registration action and
  explicitly says registration is closed. Authenticated admin markup can differ,
  so record the access context used when extracting actions.

No registration button was activated and no destination URL was guessed by
submitting a registration form.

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
    url: null               # only a real usable href; never '#' or javascript:
    entry_url: "https://www.usgo.org/content.aspx?page_id=4002&club_id=454497&item_id=3083592#register_section"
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
  map_url: null             # shape placeholder; populate from the actual map link
  raw: null                 # shape placeholder; preserve the source location text
description:
  text: null                # full About this event text when fetched
  html: null                # original body HTML; sanitize before rendering
links:
  view: "https://www.usgo.org/content.aspx?page_id=4002&club_id=454497&item_id=3083592"
  public: "https://www.usgo.org/content.aspx?page_id=4002&club_id=454497&item_id=3083592"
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
