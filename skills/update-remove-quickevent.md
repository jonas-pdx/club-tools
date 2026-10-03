# Update or remove a QuickEvent

Use `club event update ID --option value ...` for authorized changes to a specific
QuickEvent. It accepts the `event add` options, but only supplied options change.
Use `--output json` for verification results. At least one event option is required.

Use `false` to disable boolean/audience settings, `--contact none` to remove the
contact, and an empty string to clear a text field. Removing the contact also
resets CE contact visibility settings; the result reports that dependency.
Other omitted settings are preserved.
Dates use `YYYY-MM-DD HH:MM`; `--ends-at HH:MM` uses the event start date. Updating
the start alone preserves the finish, so supply both if needed for a valid range.
Dependent options must form a valid CE configuration: pair a new external mode
with `--registration-url`, or required-by-close with `--registration-closes-at`.
Once that mode is set, its URL or closing date can be changed independently.

Use `club event rm ID` only for a deletion authorized by the user. The command
refuses events with registrations and checks the all-status listing after removal.
The detail URL may still render afterward; the output records that behavior.
These commands invalidate the matching local event-detail cache.

Never repeat an ambiguous save blindly. Inspect the known ID and listing first.
For user-authorized testing, keep the exact throwaway ID and delete that event
when done; do not change pre-existing events. See [findings](../docs/quickevents.md).
