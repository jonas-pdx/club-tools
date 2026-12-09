# Document Library investigation

Verified against example.org with the configured administrator session on October 2,
2026. The initial investigation below led to the implemented `club doc ls` and
`club doc get` commands; see README.md for their supported behavior and limitations.
Sections marked Proposed retain the original design notes. No save, delete, approval, reset, upload, or configuration
controls were submitted. One existing public PDF was downloaded.

## Inventory findings

The administrative library contains **248 unique documents in 13 folders**.
Every folder's table matched its advertised direct document count. Re-reading the
manager after collection returned the same folder names and counts. The largest
folder, Board Minutes, returned all 203 documents in one response without paging.

| Folder ID | Folder path | Documents |
| --- | --- | ---: |
| 156648 | Ratings | 3 |
| 163019 | Miscellanous (not visible) | 6 |
| 163754 | Chapter Rewards | 1 |
| 164750 | Tournaments | 11 |
| 162323 | Tournaments / North American Online League | 1 |
| 165371 | Go Congress | 5 |
| 180829 | Presentations | 1 |
| 236608 | Evanston Go Club | 2 |
| 156772 | Governance and Policy | 6 |
| 165381 | Governance and Policy / Elections | 1 |
| 166425 | Governance and Policy / Board Minutes | 203 |
| 171228 | Governance and Policy / General Assembly of Chapters | 3 |
| 156816 | Rules | 5 |

The authenticated reader-facing page (86) omits Miscellanous and Go Congress:
11 documents disappear from that traversal. Both folders have Show this folder
on the website unchecked, despite having Public folder visibility. The words
"(not visible)" are literally part of the first folder's saved name, not a
reliable visibility flag. The admin tree is therefore the inventory authority.

Document-row visibility totals are Public 32, Member 208, and Admin 8. These are
stored classifications, not independently verified effective access. Board Minutes
and General Assembly of Chapters have Members Only folder visibility; Evanston Go
Club has Members of a Subgroup visibility. Folder restrictions, ancestors,
document visibility, and website display settings must remain separate fields.
Observed formats: Acrobat (PDF), CSV, JPEG Image, MS Word, Text.

The approval queue is empty. Its future interaction with folder counts and rows
cannot be established from this empty sample; completeness must explicitly account
for pending documents rather than assume the queue is always empty.

## Endpoint map

All page and popup URLs below include `club_id=454497`. Use the configured origin
and shared `ClubClient` authentication/request limiter.

| Purpose | Path / query | Findings |
| --- | --- | --- |
| Control Panel | `/content.aspx?page_id=15` | Website tab loads separately |
| Website tab | `/basic_modules/club_admin/cp_tab.aspx?t=2` | Document Library edit link points to page 71 |
| Admin folder tree | `/content.aspx?page_id=71` | Includes hidden folders; recursive IDs and direct counts |
| Folder documents | `/content.aspx?page_id=82&item_id={folder_id}` | Full summary table, including restricted documents |
| Folder editor, GET only | `/popup.aspx?page_id=72&item_id={folder_id}&action=edit` | Name, description, parent, access, upload policy, display/rating/comment flags |
| Document editor, GET only | `/popup.aspx?page_id=83&item_id={document_id}` | Metadata including filename and revision date |
| Reader library | `/content.aspx?page_id=86` | Display-filtered tree; not complete |
| Reader folder contents | `/handlers/documenthandler.ashx?cat_id={folder_id}` | HTML fragment with title, format class, IDs, folder description |
| Reader details | `/documents/details.aspx?docId={document_id}` | Description, author, created date, format and human-readable file size |
| Download | `/docs.ashx?id={document_id}` | Redirects to file storage; fetch authenticated entry URL each time |
| Admin search | `/content.aspx?page_id=84` | Title/description/author, format, tags, folder, include-subfolders filters |
| Approvals | `/content.aspx?page_id=408` | Pending document queue; currently empty |
| Tags | `/content.aspx?page_id=484` | Linked tag management; mutations not explored |
| Module options | `/popup.aspx?page_id=411` | Folder defaults and subgroup/custom-tag options |
| Reports | `/popup.aspx?page_id=128&report_group_id=110` | Folder Hierarchy (930), Documents by Folder (931) |
| Comments | `/popup.aspx?page_id=407&item_id={document_id}` | Linked from each manager row; outside initial retrieval scope |

Reports were inspected at the selection screen, not executed. The admin search
JavaScript requires text or a tag before submission. Folder traversal avoids that
restriction and supplies a count check, so search/report export is not needed for
the initial inventory implementation.

## Proposed `club doc ls`

1. Authenticate and load page 71. Decode the JSON configuration in
   `$create(Telerik.Web.UI.RadTreeView, {...})` with `json.JSONDecoder`, never eval.
   Walk `nodeData` / `items` alongside the matching nested `.rtLI` DOM nodes to
   associate IDs with `.fn` labels and direct counts. Synthetic root `-1` is not
   a document folder. Preserve parent IDs and full paths, including empty folders.
2. Fetch page 82 for every real folder. Extract IDs from `a.view-link[href]`
   (`/docs.ashx?id=...`), with editor links as an identity cross-check. Parse table
   headers and cells, accounting for the unlabeled spacer cell observed between
   Rating and download count. Reject unknown layouts rather than shift columns.
3. Collect ID, full title, folder ID/path, create date, visibility label, rating,
   download count, count-since date, format and canonical download URL. Preserve
   raw values; `N/A` rating becomes null, not zero. Parse numeric counts and dates
   strictly. Filename, author, description and revision date need editor enrichment
   and should not force 248 detail requests for a summary listing.
4. Read the 13 folder editors for actual visibility, Show on Website, descriptions,
   parent and any committee/subgroup restrictions. Validate folder identity and
   hierarchy against the tree. Folder and document visibility enums differ: folder
   value 4 means subgroup, while document value 4 means Pending Approval.
5. Read the approvals queue and union pending records by document ID. Preserve an
   explicit pending status and obtain missing folder IDs from editor GETs. Validate
   any overlap with folder rows. A nonempty queue needs fixtures/live validation
   before claiming production support; unsupported layouts must fail explicitly.
6. Verify each direct folder count and global ID uniqueness; detect any paging
   controls and either traverse them or fail clearly. No pagination was observed,
   even at 203 rows, but silently truncating a future paged response is unacceptable.
7. Re-read the tree and approval queue to detect membership/count changes. These
   checks cannot guarantee a transactional snapshot or detect every same-count
   replacement. Return results only after all checks succeed.

Suggested result envelope: `total`, `folders`, `documents`, `scope`,
`last_refreshed`. Scope means all documents exposed to the authenticated
administrator through the library and approvals, not every file in ClubExpress
(custom-page attachments, graphics and other modules are separate).

Follow existing CLI conventions: text/color/yaml/json, `--max-age` default 86400,
0 for refresh, none for any valid cached age; private atomic host-scoped caches,
locks and failed-refresh preservation. Inventory cache hits need no network.
Reuse `CETaskPool` for independent GETs only after confirming endpoint session
state behavior; serial traversal already suffices for this small inventory.

## Proposed `club doc get {id}`

Resolve the numeric ID through the inventory (refresh once if missing), then GET
page 83 without any save/postback. Confirm form identity and selected folder.
Extract title, description, authors, create/revision dates, document visibility,
format and original filename. Relevant controls include `ctl00_title_text`,
`ctl00_description_text`, `ctl00_authors_text`, `ctl00_create_date_text`,
`ctl00_revision_date_text`, `ctl00_visibility_dropdown`, and
`ctl00_folder_picker_folder_id`.

Tags must come from assigned entries in the Telerik autocomplete configuration,
not `dropDownItemData`: that is the available master-tag vocabulary. The sampled
editors had no assigned `entryData`; a populated-tags fixture is still needed.
The reader details page supplies human-readable size if desired. It is not a
replacement for the admin editor for restricted/pending metadata.

Recommended interface:

```sh
club doc ls --output json
club doc get 1093225                         # Metadata + file cached locally
club doc get 1093225 --out ./ratingquestions.pdf
club doc get 1093225 --metadata-only         # Skip binary download
```

Default `get` should retrieve the actual file into a private ID-scoped cache and
return metadata plus its local path; structured output must never contain raw PDF
bytes. `--out` copies/writes the file to an explicit destination. Binary stdout
could be a separate explicit `--out -` mode. These are proposed semantics, not
existing flags.

Use the authenticated `/docs.ashx?id=...` entry URL, following its HTTPS storage
redirect. Do not cache a signed redirect URL as the permanent identity. Respect
cookie-domain scoping; do not forward credentials/cookies to unrelated hosts.
Reject login/error HTML and unexpected redirects instead of saving them as the
requested file. Use bounded timeouts/size handling, safe filename basenames,
atomic writes, byte count and SHA-256. Treat metadata cache and binary freshness
separately; a matching title or ID does not prove that an uploaded file is unchanged.
The current shared request limiter does not support streaming responses, so large
file handling needs a deliberate bounded implementation or a streaming extension
that retains the limiter slot until the body closes.

Validated download: document 1093225, `ratingquestions.pdf`, Content-Type
`application/pdf`, 22,450 bytes, PDF magic header. The download returned HTTP 302
from CE to S3, then HTTP 200 with `Content-Disposition: inline;
filename=ratingquestions.pdf`. SHA-256:
`cd80fd04f3a226c2b2cd847caedeb3d381d9feb3767483de183798f794d8f1d6`.
The displayed download count remained 4879 immediately after this administrator
fetch. That observation does not establish counter behavior for other users or
delayed updates. Listing should never download files merely to collect metadata.

## Evidence and implementation validation

Private captures and an exploratory inventory are retained under
`~/.local/state/club/audits/documents-20261002/` (directory 0700, files 0600).
`inventory-probe.json` contains all 248 IDs and raw summary cells; it is evidence,
not a stable CLI output schema. `ratingquestions.pdf` is the verified sample.
Raw authenticated HTML is not committed because it contains transport state and
account information. Existing uncommitted application changes were left intact.

Before shipping commands, add sanitized offline tests for nested/hidden/empty
folders, restricted rows, count mismatches, duplicate IDs, unexpected pagination,
pending-queue overlap, assigned tags, login/error responses, unsafe filenames,
redirected binaries, binary refresh failures, and cache expiry/locking. Validate
`ls` live against the observed 248-ID snapshot and exercise `get` for public and
restricted IDs. Pending records, populated tags, large files and error cases
remain unverified live in this investigation.
