# Create a ClubExpress QuickEvent

Use when the user authorizes creation of a QuickEvent. Run `club event add --help`
for options. Required: `--title`, `--starts-at 'YYYY-MM-DD HH:MM:SS [+ZZZZ]'`, and
`--category admin|chapter|livestream|onlineclass|tournament|usgc`.

`--ends-at` can contain only a time; it then uses the start date. When omitted it
matches the start. CE preserves clock time but stores no UTC offset and only
minute precision. `--contact` is an AGA number, not CE's internal member ID.
Registration defaults to optional; no fees are collected. External registration
requires `--registration-url`; `--url` is the venue website. Required-by-close
registration requires `--registration-closes-at`, but CE retains only its date.

Use `--output json` for a structured saved ID and URL. The implementation reloads
both the saved editor and event view. If submission times out or verification
fails, inspect the listing and saved ID before retrying; do not blindly repeat
`add`, since it has no idempotency key. A skill invocation does not authorize
changes to other events. For experiments, use only the user's authorized test
event/date and keep its exact ID for cleanup.

Python edit/delete methods and verified limitations are documented in
[QuickEvent findings](../docs/quickevents.md). A deleted event can still render
at its old detail URL; check the all-status manager inventory for deletion.
