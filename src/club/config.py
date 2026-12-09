"""CLI > YAML > built-in defaults, shared by every subcommand."""

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .tasks import validate_limits


DEFAULT_CONFIG = "~/.config/club/club.yaml"
DEFAULT_TOKENFILE = "~/.local/state/club/tokenfile"


@dataclass(frozen=True)
class Options:
    host: str = "https://www.example.org"
    username: str | None = None
    password: str | None = None
    authmode: str = "auto"
    tokenfile: Path = field(default_factory=lambda: Path(DEFAULT_TOKENFILE).expanduser())
    output: str = "text"
    maxrequests: int = 8
    delay: float = 0.25
    jitter: float = 0.25


def load_options(args):
    explicit = getattr(args, "config", None)
    path = Path(explicit or DEFAULT_CONFIG).expanduser()
    values = {}
    if explicit or path.exists():
        try:
            values = yaml.safe_load(path.read_text())
        except (OSError, yaml.YAMLError) as exc:
            raise ValueError(f"Cannot read config: {path}") from exc
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise ValueError("Config must be a YAML mapping")
    allowed = {"host", "username", "password", "authmode", "tokenfile", "maxrequests", "delay", "jitter", "output"}
    if values.keys() - allowed:
        raise ValueError("Unknown config option(s): " + ", ".join(sorted(map(str, values.keys() - allowed))))
    values.update({k: v for k, v in vars(args).items() if k in allowed})
    for key, value in values.items():
        if key not in {"maxrequests", "delay", "jitter"} and not isinstance(value, str):
            raise ValueError(f"Config option {key} must be a string")
    host = values.get("host", "https://www.example.org").rstrip("/")
    parsed = urlsplit(host)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path:
        raise ValueError("Host must be an http(s) origin, e.g. https://www.example.org")
    if values.get("output", "text") not in {"text", "color", "yaml", "json"}:
        raise ValueError("Output must be text, color, yaml, or json")
    values["host"] = host
    if values.get("authmode", "auto") not in {"auto", "fail"}:
        raise ValueError("Authmode must be auto or fail")
    values["tokenfile"] = Path(values.get("tokenfile", DEFAULT_TOKENFILE)).expanduser()
    validate_limits(values.get("maxrequests", 8), values.get("delay", 0.25), values.get("jitter", 0.25))
    return Options(**values)
