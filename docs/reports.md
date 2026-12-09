# Ad hoc report CLI

`club report` discovers and runs the saved reports visible to the authenticated
ClubExpress account. It does not edit report definitions or schedules. The CLI
uses the embedded Exago application's HTTP protocol, which may change when
ClubExpress upgrades its reporting application.

## Commands

```sh
club report ls
club report ls --output json
club report show 'Membership Updates Since Date'
club report run MemChapX --out members.csv
club report run ChapterX --out chapters.csv
club report run 'Membership Updates Since Date' SinceDate=2026-10-01 --out updates.csv
club report run 'Reports\MemChapX' > members.csv
```

`ls` returns names, full folder paths, IDs, and report types. It reads the report
tree without loading or executing every report. `show` loads one report's
execution metadata and lists its parameter names, types, prompts, saved defaults,
and support status without executing the report.

The identifier can be an exact, case-sensitive unique name, full path from `ls`,
or report ID. Duplicate names require a full path or ID. Parameters follow the
name as `NAME=VALUE`; quote an entire assignment when its value contains spaces.
Unknown, duplicate, missing, and invalid parameter values fail before execution.
Every prompted parameter requires an explicit value, even if the report has a
saved default. This prevents an old saved date from silently selecting the wrong
period.

`MemChapX` and `ChapterX` have no arguments. `ChapterX` exports the saved chapter
report to CSV using the same discovery and execution interface.
`Membership Updates Since Date` takes
`SinceDate=YYYY-MM-DD`, selecting current member records whose creation date or
last renewal date is on or after that date. It preserves MemChapX's membership
scope and columns. It is a current-state report, not a history of individual
renewal events. Report definitions determine scope and columns; the CLI does
not filter membership records locally.

## Output and failures

`run` downloads and validates the complete CSV before writing it. By default,
stdout contains only the original CSV bytes, including ClubExpress's header and
encoding. With `--out FILE`, the command replaces that file atomically using a
temporary file in the same directory, with owner-only permissions. The parent
directory must exist. Execution or validation failures leave an existing output
file untouched. Shell redirection itself can truncate a file before the command
runs; use `--out` when preservation on failure matters.

A named-file run prints the report path and ID, row count, columns, bytes,
elapsed seconds, and destination. `--output json` or `--output yaml` applies to
this summary and to `ls`/`show`; downloaded report data remains CSV. Elapsed time
includes session validation, discovery, report preparation, execution, and
download, but excludes writing the local file.

When Exago reports that no records qualified, it creates no export. The CLI
succeeds with a zero-byte CSV and a summary containing zero rows and no columns.
Consumers must handle this case separately from a header-only CSV.
Live verification returned a normal empty result for `SinceDate=2026-10-03`;
`SinceDate=2099-01-01` instead produced an unexplained Exago exception. Server
exceptions remain failures and are never treated as proof of zero matching rows.

`--timeout SECONDS` defaults to 120 and governs execution and download after
setup. Individual HTTP requests are also limited to 30 seconds. Network request
timeouts and redirects can affect exact wall-clock duration. Failed or canceled
executions, server row-limit overflow, and invalid downloads fail without
publishing a partial result. The CLI submits execution once and does not retry
it after a network failure. Cancellation after an execution ID is known is best
effort, including on Ctrl-C; an unreachable server may continue executing.

Exit status is 0 for success (including no rows), 1 for authentication or report
service failures, 2 for invalid arguments or local file errors, and 130 for
Ctrl-C.

## Supported reports and extension points

The initial implementation supports CSV exports of advanced, express, and
crosstab reports with ordinary scalar parameters. Types include strings, dates
(`YYYY-MM-DD`), integers, finite numbers, UUIDs, booleans (`true`/`false`), local
datetimes (`YYYY-MM-DD HH:MM[:SS]`), and times (`HH:MM[:SS]`). Only date parameters
and reports without parameters have been verified against the live service;
other scalar conversions have fixture tests.

Prompting filters, dropdown/dependent/multi-value parameters, dashboards,
chained reports, and expressviews are explicitly unsupported. CSV must be
enabled and execution allowed by the report's permissions.

New reports using supported features appear automatically in `ls`. Parameter
metadata comes from each loaded report, with no hardcoded membership report
names or IDs in the implementation. `club.reports.Reports` owns discovery,
metadata, parameter binding, execution polling, and CSV validation;
`ReportResult.write` handles atomic file output. Future report capabilities can
extend this adapter without adding one CLI subcommand per report.

The adapter validates the ordinary ClubExpress session first, opens the Ad Hoc
Reporting iframe, and initializes Exago's settings and request tokens. It then
uses `Client.BaseExecuteCtrl.LoadCallback`, `Callbacks.Execute.StartExecute`,
`Callbacks.Execute.GetStatus`, `Callbacks.Execute.TransmitExecution`, and
`ExecuteExport.aspx`. Each run updates both execution parameter collections in
memory; saved report defaults remain unchanged. Session settings, tokens, and
serialized report definitions are excluded from CLI output.
