"""Read-only event details and an atomic, age-aware YAML cache."""

from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path
import re
import unicodedata
from urllib.parse import parse_qs, urljoin, urlsplit
import uuid

from bs4 import BeautifulSoup
import yaml

from .coordination import atomic_write, file_lock

TIMESTAMP_FORMAT = '%Y-%m-%d %H:%M_%S %z'
DEFAULT_CACHE = '~/.local/state/club/events'
DEFAULT_MAX_AGE = 86400


class EventDetailsError(Exception):
    pass


def event_slug(title):
    """Readable ASCII slug, bounded well below filesystem filename limits."""
    title = unicodedata.normalize('NFKD', title).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', '-', title).strip('-')[:100].rstrip('-') or 'event'


def validate_max_age(value):
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0):
        raise ValueError('max_age_secs must be null or a finite nonnegative number')


class EventCache:
    def __init__(self, host='https://www.example.org', directory=None, *, now=None):
        self.host = host.rstrip('/')
        self.directory = Path(directory or DEFAULT_CACHE).expanduser()
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.host_suffix = '' if self.host == 'https://www.example.org' else '--' + hashlib.sha256(self.host.encode()).hexdigest()[:12]

    def _suffix(self, event_id):
        event_id = str(event_id)
        if not re.fullmatch(r'[0-9]+', event_id):
            raise ValueError('event_id must be a numeric ClubExpress event ID')
        return f'--{event_id}{self.host_suffix}.yaml'

    def path_for(self, event_name, event_id):
        return self.directory / (event_slug(event_name) + self._suffix(event_id))

    def invalidate(self, event_id):
        suffix = self._suffix(event_id)
        lock = self.directory / '.locks' / (str(event_id) + self.host_suffix + '.lock')
        with file_lock(lock):
            for path in self.directory.glob('*' + suffix):
                path.unlink(missing_ok=True)

    def _load(self, event_name, event_id):
        preferred = self.path_for(event_name, event_id)
        candidates = [preferred] + sorted(self.directory.glob('*' + self._suffix(event_id)))
        for path in dict.fromkeys(candidates):
            try:
                record = yaml.safe_load(path.read_text(encoding='utf-8'))
                if not isinstance(record, dict) or record.get('host') != self.host or record.get('id') != str(event_id):
                    continue
                if record.get('schema_version') != 1 or not isinstance(record.get('title'), str):
                    continue
                datetime.strptime(record['last_refreshed'], TIMESTAMP_FORMAT)
                return path, record
            except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError):
                continue
        return preferred, None

    def _fresh(self, record, max_age_secs):
        if record is None:
            return False
        if max_age_secs is None:
            return True
        if max_age_secs == 0:
            return False
        age = (self.now() - datetime.strptime(record['last_refreshed'], TIMESTAMP_FORMAT)).total_seconds()
        return 0 <= age <= max_age_secs

    def read(self, event_name, *, event_id, fetch, max_age_secs=DEFAULT_MAX_AGE):
        """Read details by name/ID; fetch() runs only on a missing/stale cache.

        Event ID disambiguates repeated titles and keeps renamed events identifiable.
        Concurrent callers waiting for the same refresh reuse its successful result,
        including callers requesting max_age_secs=0.
        """
        validate_max_age(max_age_secs)
        self._suffix(event_id)
        _, initial = self._load(event_name, event_id)
        if self._fresh(initial, max_age_secs):
            return initial
        revision = initial.get('cache_revision') if initial else None
        lock = self.directory / '.locks' / (str(event_id) + self.host_suffix + '.lock')
        with file_lock(lock):
            old_path, record = self._load(event_name, event_id)
            if self._fresh(record, max_age_secs) or (max_age_secs == 0 and record and record.get('cache_revision') != revision):
                return record
            details = fetch()
            if not isinstance(details, dict) or str(details.get('id')) != str(event_id) or not details.get('title'):
                raise EventDetailsError('Event response did not match the requested event')
            record = dict(details, schema_version=1, host=self.host, id=str(event_id),
                          last_refreshed=self.now().astimezone(timezone.utc).strftime(TIMESTAMP_FORMAT),
                          cache_revision=uuid.uuid4().hex)
            path = self.path_for(record['title'], event_id)
            atomic_write(path, yaml.safe_dump(record, sort_keys=False, allow_unicode=True))
            if old_path != path and old_path.exists():
                old_path.unlink()
            return record


def _section(soup, label):
    heading = soup.find(['h2', 'h3'], string=lambda s: s and s.strip().lower() == label.lower())
    return heading.parent if heading else None


def _body(section):
    if section is None:
        return None
    fragment = BeautifulSoup(str(section), 'html.parser')
    heading = fragment.find(['h2', 'h3'])
    if heading:
        heading.decompose()
    return fragment


def parse_event(response, event_id, host):
    """Extract only read-only event-view fields, preserving unstructured source text."""
    query = parse_qs(urlsplit(response.url).query)
    if query.get('page_id') != ['4002'] or query.get('item_id') != [str(event_id)]:
        raise EventDetailsError('Event detail page unavailable')
    soup = BeautifulSoup(response.text, 'html.parser')
    title = soup.find('h2')
    if title is None or not soup.select_one('.section.date-time'):
        raise EventDetailsError('Event detail page unavailable')
    title = title.get_text(' ', strip=True)
    date_section = _body(_section(soup, 'Date and Time'))
    raw_date = date_section.get_text(' ', strip=True) if date_section else ''
    dates = re.findall(r'\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}', raw_date)
    dates = [datetime.strptime(x, '%B %d, %Y').date().isoformat() for x in dates]
    times = re.findall(r'\b\d{1,2}:\d{2}\s*[AP]M\b', raw_date, re.I)
    times = [datetime.strptime(x.upper(), '%I:%M %p').time().isoformat() for x in times]
    tz = re.search(r'([A-Za-z][A-Za-z ()&/-]*\(UTC[+-]\d{2}:\d{2}\))', raw_date)
    location = soup.select_one('.event-location-text')
    lines = list(location.stripped_strings) if location else []
    location_section = _section(soup, 'Location')
    map_link = location_section.select_one('.map-link a[href]') if location_section else None
    venue = location_section.select_one('#location_url_span a[href]') if location_section else None
    address_lines = lines[1:]
    country = None
    if address_lines and address_lines[-1] in {'USA', 'United States', 'Canada'}:
        country = 'CA' if address_lines[-1] == 'Canada' else 'US'
        address_lines = address_lines[:-1]
    city = region = postal_code = None
    if address_lines:
        city_line = re.fullmatch(r'(.+?),\s*([A-Z]{2})\s+([A-Z0-9][A-Z0-9 -]*)', address_lines[-1])
        if city_line:
            city, region, postal_code = city_line.groups()
            address_lines = address_lines[:-1]
    description = _body(_section(soup, 'About this event'))
    category = _body(_section(soup, 'Category'))
    info = _body(_section(soup, 'Registration Info'))
    url = f'{host}/content.aspx?page_id=4002&club_id=454497&item_id={event_id}'
    action = {'label': None, 'kind': 'none', 'url': None, 'postback_target': None, 'access_context': 'authenticated'}
    # Prefer the actual registration control over a top-of-page scroll shortcut.
    for ident in ['ctl00_ctl00_detail_registration_register_button', 'ctl00_ctl00_user_actions_register_button']:
        control = soup.find(id=ident)
        if control is None or control.has_attr('disabled') or control.get('aria-disabled') == 'true' or 'aspNetDisabled' in control.get('class', []):
            continue
        href, onclick = control.get('href', ''), control.get('onclick', '')
        action['label'] = control.get_text(' ', strip=True)
        target = re.search(r"__doPostBack\(['\"]([^'\"]+)", onclick)
        if href and href != '#' and urlsplit(urljoin(url, href)).scheme in {'http', 'https'} and not href.lower().startswith('javascript:'):
            action.update(kind='url', url=urljoin(url, href))
            break
        if target or 'scrollToRegister' in onclick:
            action.update(kind='postback', url=url + ('#register_section' if soup.find(id='register_section') else ''),
                          postback_target=target.group(1) if target else None)
            break
    return {
        'id': str(event_id), 'club_id': '454497', 'title': title,
        'date': {'start': dates[0] if dates else None, 'finish': dates[-1] if dates else None,
                 'start_time': times[0] if times else None, 'finish_time': times[-1] if len(times) > 1 else None,
                 'timezone': None, 'timezone_label': tz.group(1) if tz else None, 'raw': raw_date},
        'location': {'name': lines[0] if lines else None,
                     'address': {'lines': address_lines, 'city': city, 'region': region,
                                 'postal_code': postal_code, 'country': country},
                     'online_url': None,
                     'raw': '\n'.join(lines) if lines else None,
                     'map_url': urljoin(url, map_link['href']) if map_link else None,
                     'venue_url': urljoin(url, venue['href']) if venue else None},
        'description': {'text': description.get_text(' ', strip=True) if description else None,
                        'html': description.find().decode_contents().strip() if description else None},
        'category': {'name': category.get_text(' ', strip=True) if category else None},
        'registration': {'info': info.get_text(' ', strip=True) if info else None, 'action': action},
        'links': {'view': url, 'public': None},
        'public_access': {'state': 'unknown', 'checked_at': None},
        'source': {'details_state': 'fetched', 'access_context': 'authenticated'},
    }


class EventDetails:
    def __init__(self, client, *, cache=None):
        self.client = client
        self.cache = cache or EventCache(client.options.host)

    def read(self, event_name, *, event_id, max_age_secs=DEFAULT_MAX_AGE):
        return self.cache.read(event_name, event_id=event_id, max_age_secs=max_age_secs,
                               fetch=lambda: self._fetch(event_id))

    def _fetch(self, event_id):
        url = f'{self.client.options.host}/content.aspx?page_id=4002&club_id=454497&item_id={event_id}'
        def request():
            response = self.client.session.get(url, timeout=30)
            if response.status_code not in {401, 403}:
                response.raise_for_status()
            return response
        response = self.client.authenticated(request, self.client.is_authenticated)
        return parse_event(response, event_id, self.client.options.host)
