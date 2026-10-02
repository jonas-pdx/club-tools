---
name: club-validate-session-token
description: Validate a saved ClubExpress session using club check, with automatic login or strict validation only.
---

# Validate session token

Run `club check` with the user's selected config (`--config PATH` overrides
`~/.config/club/club.yaml`). From this repository's virtualenv, use `.venv/bin/club`.

Choose the mode based on the request:

- `club check`: validate first, then authenticate once and retry if necessary.
  This is the default `authmode: auto`; it requires credentials only when the
  saved session is missing or invalid.
- `club check --authmode fail`: check the saved session without logging in.
  Use this when the user asks whether the existing token still works.

Exit 0 and `Session token valid` mean the server accepted the session. In auto
mode this may be a newly authenticated session. Successful validation persists
any updated cookies. Never infer validity from tokenfile existence alone.

Exit 1 emits exactly one STDERR message:

- `Session token missing`: no tokenfile, and authentication is disabled.
- `Session token invalid`: the saved token cannot be validated, and
  authentication is disabled. This includes corrupt/wrong-host files and
  network failures; it does not prove the credentials are wrong.
- `Authentication failed`: automatic login or the retry failed. Stop rather
  than repeating login attempts.

Exit 2 reports a usage, configuration, or tokenfile write error. Do not expose
credentials or tokenfile contents when diagnosing failures. Respect
`authmode: fail`; do not silently switch to auto or call `login` to bypass it.

For an explicitly requested forced refresh, follow
[Create session token via ClubExpress login](create-session-token.md).
