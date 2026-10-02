"""Persist a ClubExpress cookie jar and authenticate through its ASP.NET form."""

import base64
import http.cookiejar
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from urllib.parse import parse_qs, unquote, urlsplit

import requests
from bs4 import BeautifulSoup


class AuthError(Exception):
    """An authentication failure with a stable, safe CLI message."""


class SessionStore:
    def __init__(self, path, host):
        self.path = path
        self.host = host

    def load(self, session):
        """Return missing/invalid/loaded; never trust the file without a probe."""
        try:
            payload = json.loads(self.path.read_text())
        except FileNotFoundError:
            return "missing"
        except (OSError, ValueError, UnicodeError):
            return "invalid"
        try:
            if payload["version"] != 1 or payload["host"] != self.host or not payload["cookies"]:
                return "invalid"
            jar = requests.cookies.RequestsCookieJar()
            for record in payload["cookies"]:
                cookie = http.cookiejar.Cookie(**record)
                if not isinstance(cookie.name, str) or not isinstance(cookie.value, str):
                    return "invalid"
                jar.set_cookie(cookie)
            session.cookies.update(jar)
        except (KeyError, TypeError, ValueError, AttributeError):
            return "invalid"
        return "loaded"

    def save(self, session):
        cookies = []
        for c in session.cookies:
            cookies.append({key: getattr(c, key) for key in (
                "version", "name", "value", "port", "port_specified", "domain",
                "domain_specified", "domain_initial_dot", "path", "path_specified",
                "secure", "expires", "discard", "comment", "comment_url", "rfc2109",
            )} | {"rest": c._rest})
        payload = {"version": 1, "host": self.host, "saved_at": datetime.now(timezone.utc).isoformat(), "cookies": cookies}
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temporary = tempfile.mkstemp(prefix=".club-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(payload, f, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


class ClubClient:
    def __init__(self, options, session_factory=requests.Session):
        self.options = options
        self.session_factory = session_factory
        self.store = SessionStore(options.tokenfile, options.host)
        self.session = self._new_session()
        self.token_state = "missing"

    def _new_session(self):
        session = self.session_factory()
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
            "Accept-Language": "en-US,en;q=0.5",
        })
        return session

    def close(self):
        self.session.close()

    def _url(self, page):
        return f"{self.options.host}/content.aspx?club_id=454497&page_id={page}"

    @staticmethod
    def is_authenticated(response):
        """Require a visible logout control, not just a successful HTTP status."""
        if response.status_code != 200:
            return False
        soup = BeautifulSoup(response.text, "html.parser")
        if soup.select('input[type="password"]'):
            return False
        for control in soup.select("a, button, input[type=submit]"):
            text = control.get_text(" ", strip=True) or control.get("value", "")
            target = " ".join(control.get(k, "") for k in ("href", "onclick", "id"))
            if re.search(r"\b(?:log\s*(?:out|off)|sign\s*out)\b", text, re.I):
                return True
            if re.search(r"(?:action=logout|logout\s*\(|logoff\s*\()", target, re.I):
                return True
        return False

    def _probe(self):
        try:
            response = self.session.get(self._url(0), timeout=30, headers={"Cache-Control": "no-cache"})
            return self.is_authenticated(response)
        except requests.RequestException:
            return False

    @staticmethod
    def _form_fields(html):
        soup = BeautifulSoup(html, "html.parser")
        fields = {tag["name"]: tag.get("value", "") for tag in soup.select('input[type="hidden"][name]')}
        for script in soup.select("script[src]"):
            src = script["src"]
            if "Telerik.Web.UI.WebResource.axd" in src:
                params = parse_qs(urlsplit(unquote(src)).query)
                if "_TSM_CombinedScripts_" in params:
                    fields["script_manager_TSM"] = params["_TSM_CombinedScripts_"][0]
        fields.update({"DES_JSE": "1", "changes_pending": ""})
        return fields

    def login(self):
        """Always start a fresh session, even with authmode=fail or a valid jar."""
        self.session.close()
        self.session = self._new_session()
        if not self.options.username or not self.options.password:
            raise AuthError("Authentication failed")
        try:
            uri = self._url(31) + "&action=login"
            self.session.get(self.options.host + "/", timeout=30)
            form = self.session.get(uri, timeout=30)
            form.raise_for_status()
            fields = self._form_fields(form.text)
            fields.update({
                "script_manager": "ctl00$ctl00$ctl00$ctl00$login_wrapperPanel|ctl00$ctl00$login_button",
                "__EVENTTARGET": "ctl00$ctl00$login_button",
                "ctl00$ctl00$dummy": "",
                "ctl00$ctl00$uuid_value": "",
                "ctl00$ctl00$login_name": self.options.username,
                "ctl00$ctl00$password": self.options.password,
                "ctl00$ctl00$hiddenPassword": base64.b64encode(self.options.password.encode()).decode(),
                "__ASYNCPOST": "true",
                "RadAJAXControlID": "ctl00_ctl00_ajax_manager",
            })
            response = self.session.post(uri, data=fields, timeout=30, headers={
                "Referer": uri, "Origin": self.options.host,
                "X-Requested-With": "XMLHttpRequest", "X-Microsoftajax": "Delta=true",
            })
            response.raise_for_status()
            if not self.session.cookies or not self._probe():
                raise AuthError("Authentication failed")
        except requests.RequestException as exc:
            raise AuthError("Authentication failed") from exc
        self.store.save(self.session)
        self.token_state = "loaded"

    def authenticated(self, request, accepted):
        """Run an operation, authenticating once and retrying once if rejected.

        Future commands supply a request callable and response acceptance test.
        Only retry operations that are safe to repeat after authentication rejection.
        """
        self.token_state = self.store.load(self.session)
        if self.token_state == "loaded":
            result = request()
            if accepted(result):
                self.store.save(self.session)
                return result
            self.token_state = "invalid"
        if self.options.authmode == "fail":
            raise AuthError("Session token missing" if self.token_state == "missing" else "Session token invalid")
        self.login()
        result = request()
        if not accepted(result):
            raise AuthError("Authentication failed")
        self.store.save(self.session)
        return result

    def check(self):
        return self.authenticated(self._probe, bool)
