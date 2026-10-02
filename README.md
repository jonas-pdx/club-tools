# club

Python utilities for ClubExpress at https://www.usgo.org.

## Install

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/club --help
```

Activate the environment (`source .venv/bin/activate`) to use `club` directly.

## Configure

`club` reads `~/.config/club/club.yaml` when present. Use `--config FILE` to select
another file; an explicitly selected file must exist. Start from
[club.example.yaml](club.example.yaml), replace the credential placeholders, and
make the config readable only by its owner (`chmod 600`). Quote passwords and
numeric usernames in YAML.

Command-line values override YAML values, which override built-in defaults.
Common options work before or after the subcommand:

| Option | YAML key | Default |
| --- | --- | --- |
| `--host`, `-H` | `host` | `https://www.usgo.org` |
| `--username`, `-u` | `username` | none |
| `--password`, `-p` | `password` | none |
| `--authmode`, `-a` | `authmode` | `auto` |
| `--tokenfile`, `-t` | `tokenfile` | `~/.local/state/club/tokenfile` |

`--config` selects the YAML file and is not itself a YAML option. `~` expands to
the current user's home. Relative paths resolve from the working directory.
The host option changes the origin; the AGA ClubExpress club ID remains 454497.

## Commands

```sh
club login                         # Create session token via ClubExpress login
club check                         # Validate session token; log in if needed
club check --authmode fail          # Validate only; never submit credentials
club --config ./private.yaml login  # Always force a new session
```

`login` always authenticates using a fresh cookie jar, including with
`--authmode fail`. It verifies a logged-in page before replacing the tokenfile.
A failed login leaves the previously saved tokenfile untouched.

`check` first tries the saved session against ClubExpress. In `auto` mode, a
missing, unreadable, malformed, expired, wrong-host, or rejected session triggers
one login attempt and one retry. A valid token does not require credentials.
In `fail` mode, it never attempts login. A session that cannot be validated
(including a network failure) is treated as invalid.

Success exits 0 and prints `Session token created` or `Session token valid`.
Authentication failures exit 1 with exactly one of these lines on STDERR:

| Situation | STDERR |
| --- | --- |
| Missing token with `authmode: fail` | `Session token missing` |
| Invalid token with `authmode: fail` | `Session token invalid` |
| Failed login or rejected retry after login | `Authentication failed` |

Usage, configuration, and tokenfile write errors exit 2 with a diagnostic.

The tokenfile is a versioned JSON cookie jar, scoped to its host. It preserves
cookie domains, paths, expiry, and flags; this is not a JWT or API bearer token.
Successful checks save refreshed cookies. Writes are atomic with mode `0600`;
new state directories use `0700`. Credentials are never included in this file or
printed by the CLI. A newly created session is kept even if its cookies have no
persistent expiry, so later CLI invocations can reuse it.

The login flow is adapted from badgefile's `ClubExpressClient`. It submits the
ASP.NET form and its hidden fields over HTTPS, then checks for a logout control
on the home page. An HTTP 200 response or a nonempty cookie jar alone is not
accepted as proof of login. MFA/CAPTCHA flows are not implemented.

## Task guides

- [Create session token via ClubExpress login](skills/create-session-token.md)
- [Validate session token](skills/validate-session-token.md)

These are project-local LLM task guides; they are not installed globally.

## Development

```sh
python -m unittest discover -s tests -v
```

The tests use a local HTTP server and require no real credentials. The shared
`ClubClient.authenticated(request, accepted)` helper implements the single-login,
single-retry policy for future commands. Request callbacks must recognize auth
rejection; retry only operations safe to repeat after rejection. Use the shared
option parser and config loader for additional subcommands.
