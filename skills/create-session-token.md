---
name: club-create-session-token
description: Create or forcibly refresh a saved ClubExpress session for example.org using club login.
---

# Create session token via ClubExpress login

Run `club login` with the user's selected configuration. The default config is
`~/.config/club/club.yaml`; use `club login --config PATH` for another file.
If working from this repository's virtualenv, the executable is `.venv/bin/club`.

The config supplies `username` and `password`, with optional `host`, `tokenfile`,
and `authmode`. CLI options override config values. Prefer credentials in the
private config rather than putting passwords in shell command history. Do not
print credentials or tokenfile contents.

`login` always creates a fresh session, even if a token already works or
`authmode: fail` is set. It verifies authentication before atomically replacing
the tokenfile (default `~/.local/state/club/tokenfile`).

- Exit 0 and `Session token created`: the new session was validated and saved.
- Exit 1 and STDERR `Authentication failed`: stop; report failure and check the
  configured credentials/host or whether interactive authentication is required.
  Do not loop through repeated credential attempts. The previous saved file is retained.
- Exit 2: report the configuration, usage, or file-access diagnostic.

For validating an existing session without forcing a refresh, follow
[Validate session token](validate-session-token.md).
