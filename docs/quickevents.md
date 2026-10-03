# Verified QuickEvent management

Live investigation on 2026-10-02 (America/Los_Angeles), using only explicitly
marked `CLUB-TOOLS TEST 2034-03-14 DELETE ME 7d96 ...` events. All test events began
March 14, 2034. Existing events were only listed/viewed. No existing event was
edited, reset, cancelled, archived, or deleted; no registrations or announcements
were submitted.

## Form protocol

New form: `/content.aspx?page_id=4029&club_id=454497&action=new&eml=1`.
Edit form: same page with `item_id=ID&action=edit`.
Save: full HTML POST with fresh successful form controls, ViewState,
EventValidation, and `__EVENTTARGET=ctl00$ctl00$save_button`.
A successful save redirects to `page_id=4091&item_id=ID`. Reload the edit form
and `page_id=4002&item_id=ID`; HTTP 200 alone does not establish a successful save.
Validation errors can return the editor with HTTP 200 and leave the old values.
Never automatically repeat a save after an ambiguous network failure.

Registration mode and country are dynamic dropdowns. POST their control names as
`__EVENTTARGET` first, then collect the newly rendered controls for the final save.
Country changes load state/province choices. Actual values must match those options;
for example Canada uses `CAN`, Ontario `ON`, and Canadian postal-code validation.
The category selector provides current category IDs; do not infer IDs from labels.

Clock widgets require both `*_time_picker` values in `YYYY-MM-DD-HH-MM-SS` form
and their `$dateInput` and `_dateInput_ClientState` fields. CE stores only minutes,
even when a seconds-bearing display value and state are submitted. There is no
QuickEvent timezone control. The implementation preserves the user's supplied
clock time and accepts/returns `YYYY-MM-DD HH:MM` (or `HH:MM` for a same-date
finish). Seconds and offsets are rejected by the CLI/Python API; the internal
widget protocol still requires seconds, supplied as `00`.
Multi-day finish dates are supported by this installation.

Venue website is a URL-encoded anchor in `location_info_link`, not a normal URL
textbox. `video_link`, meeting ID, and passcode have separate text controls.
Textareas include a leading HTML newline that browsers ignore. Preserve all
successful controls, including unchecked-checkbox absence and selected radio values.
Rich description is loaded by `loadQuillText` from an escaped JS string. Preserve
that content when preparing hidden Quill fields for a save; blank hidden fields
alone would erase a description. No JS is executed by the parser.

## Contacts and registration

`--contact` accepts the AGA membership number. CE's member selector (`page_id=46`)
searches names, not that number. A blank search with `scn=True` returns eligible
member names, AGA numbers, and internal IDs. Match the exact parenthesized number
and refuse ambiguity. These directory results are not written to the repo/cache.
No contact means internal ID `-1`, replacing CE's default of the logged-in user.
Email/phone/cell audiences map false/everyone/members to 0/1/2.

| Mode | CE value | Additional requirements |
| --- | --- | --- |
| optional | 0 | none |
| recommended | 1 | registrant scope |
| required | 2 | registrant scope |
| required_by_close | 3 | registrant scope and closing date |
| rsvp | 8 | scope and at least one response choice |
| admins_only | 7 | registrant scope |
| unavailable | 5 | none |
| closed | 4 | none |
| external | 6 | registration URL |

The implementation chooses Everyone when CE has no scope selected and enables
available RSVP response choices when none are selected. On edits it preserves an
existing scope/response selection. These are form-required values even though the
requested CLI has no separate scope/response options.

The closing-date control stores no time. CE also validates the otherwise hidden
cancellation cutoff even with cancellations disabled in this mode. Fill a missing
cutoff from the requested closing date/time, leaving cancellations disabled;
preserve any existing cancellation cutoff on edits.

## Experiments and verification

The main test (3089726) exercised title, all six categories, contact assignment,
all three audience settings for email/phone/cell, notification toggle, start/finish
times, venue/address/city/state/postcode/country, map-link toggle, venue phone/URL,
physical/virtual location, video URL, meeting ID, and passcode. Each change was
followed by fresh editor and event-view GETs. All nine registration modes were
saved and reloaded; failed intermediate attempts revealed the conditional scope,
RSVP, country/postcode, and closing/cancellation validation requirements above.

Further isolated tests exercised the actual implementation: all requested fields
with required-by-close registration (3089732), minimal/default creation (3089733),
external registration (3089734), RSVP (3089735), and Python editing (3089736).
The implementation checks saved values as well as the view URL, since the event
page does not display all administrative settings. These tests were deleted after
verification. Exact deleted IDs and the final preservation check are recorded in
the completion note below.

## Deletion

Open `/popup.aspx?page_id=4032&club_id=454497&item_id=ID&action=delete` and POST its
fresh fields with `ctl00$action_radiobutton=action_radiobutton_delete` and
`__EVENTTARGET=ctl00$save_button`. Archive is a different radio choice. Success
returns a popup-close/opener-refresh script.

The old detail URL can still render after deletion; the observed behavior does
not establish whether this is caching or soft deletion. Verify disappearance from
the **all-status manager inventory**, not just the public URL. The library also
reports `detail_url_still_accessible`. It checks an expected title when supplied and requires
zero registrations before deletion. It never follows `action=reset`.

## Listing and output

`EventManager.list()` implements the all-status/type/chapter search and pagination
described in [events-interface.md](events-interface.md). Searches sharing a token
are serialized because CE retains search criteria in session state. All pages
must match their reported count, with no duplicate IDs. Explicit no-match markup
is recognized as a complete empty result.

The Share control's popup URL has an untruncated `post_title` parameter. Use it
without opening the dialog: it eliminates detail GETs just to obtain full titles.
The inventory is not a full detail refresh. Merge cached event details by stable
ID when needed. JSON/YAML share the same structured payload; text/color formats
show readable rows, counts, status, chapter and links. Terminal control characters
from remote titles are removed in human-readable output.

## Completion

Deleted test IDs: 3089726, 3089732, 3089733, 3089734, 3089735, 3089736, 3089737.
The last test verified a multi-day finish (March 15) and preservation of a rich
HTML description during a location/date edit, then was deleted. The normal
upcoming listing returned to 14 events; the March 14, 2034 bounded search returned
zero test events. No test data or credentials are committed with the code.

The full historical listing also contains a Notification (2866899) with no View
link. Its ID is extracted from the Edit link without following that link, and
`links.view` is null. Such rows must count toward inventory completeness.

Final full-inventory audit: 346 events across 12 pages, no added/removed
pre-existing IDs, no changes to their listed statuses/categories/types/chapters,
and no remaining test entries. The earlier inventory's Notification had a null
ID because its exploratory parser required a View link; its original saved
manager row establishes ID 2866899 for comparison. Automated suite: 46 tests pass.

## CLI update and removal follow-up

Implemented `club event update ID` using the same options as `add`, with parser
defaults suppressed so omitted options are preserved. At least one event option
is required. `club event rm ID` uses the existing verified deletion workflow.
Both invalidate matching host/ID detail caches. Expected-title checks remain
available as an optional Python API guard.

Live CLI tests used throwaways 3089744–3089747 dated March 14, 2034. Tested each
requested option independently, including dates, contact/audiences, physical and
virtual location fields, country/province/postcode, conferencing, registration
mode, registration URL, and closing date. Mode transitions requiring dependent
values were submitted together; URL and closing-date changes were then tested
individually. Explicit false values, empty location, and `--contact none` were
also exercised. Fresh editor reads checked saved settings after updates.

Two findings were incorporated: unchanged contacts must preserve CE's internal ID
without re-resolving their display name, and removing a contact resets CE's three
contact visibility settings. The latter is reported as a warning; incompatible
explicit visibility options with contact removal are rejected. Other omitted
settings are preserved. All four test events were removed using `event rm`.
Automated coverage includes partial-option dispatch, no-option rejection,
contact preservation, deletion with registrations refused, and cache invalidation
scoped to host/ID. The suite passes 59 tests.
