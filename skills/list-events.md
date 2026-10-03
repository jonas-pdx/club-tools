# List ClubExpress events

Use `club event ls --output json` to retrieve the administrative inventory from
today onward. Supply `--after YYYY-MM-DD` to change the inclusive earliest start
and `--before YYYY-MM-DD` for the inclusive latest finish. These bounds require
the event to fit inside the range; they do not select all overlapping events.

All statuses and chapters are included. Filter by `status.value` if the user wants
only active events. Use `id` for identity; duplicate titles are allowed. Preserve
null counts/capacities and source text. `links.view` is not proof of anonymous
public access. The command reads/searches only and never follows action links.

For description, finish time, venue, or registration action, use
`club event show ID --name TITLE --output json`, with `--max-age none` to accept
any cached version or `--max-age 0` to refresh. Do not assume list fields are a
complete detail record. See [event research](../docs/events-interface.md).
