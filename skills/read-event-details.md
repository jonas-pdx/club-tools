---
name: club-read-event-details
description: Read ClubExpress event details through club's age-aware local YAML cache, or explicitly refresh them.
---

# Read cached event details

Use the event's stable ID from the manager listing and its known title:

```sh
club event 3083592 --name "Syracuse Fall Self-Pair Tournament" --max-age 3600
```

From this repository, use `.venv/bin/club` if the virtualenv is not activated.
`--config PATH` selects nondefault configuration. `--max-age` defaults to 86400
seconds; use `none` to accept any valid cached age or `0` to force refresh.
`--max-age-secs` remains an alias. Missing/corrupt caches are fetched.
A valid cache hit needs no network or credentials. Refreshes obey authmode; do not
bypass `fail` when authentication is disallowed.

The YAML file is under `~/.local/state/club/events/<title-slug>--<event-id>.yaml`.
Its `last_refreshed` uses `YYYY-mm-dd HH:MM_SS +ZZZZ` in UTC. Keep the event ID suffix:
duplicate titles are real. Do not write cache files manually; the cache handles
atomic replacement, concurrent refreshes, host identity and title changes.

The result contains detail-page fields, including location and full description
when present. Merge manager status/counts/chapter by event ID; their omission from
a detail response does not mean they are absent on ClubExpress. Authenticated
view availability does not establish public visibility. Postback registration
URLs point to the event page/registration section; reading details must not submit
the postback. A failed refresh preserves the old file but exits with an error.

For large batches, use [the CE task pool](run-ce-tasks.md) instead of spawning many
CLI processes with independent request budgets. Never expose saved session cookies
or credentials when troubleshooting.
