"""Public CE chapter inventory; complete snapshots with event-style expiry."""
from concurrent.futures import as_completed
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import uuid

from bs4 import BeautifulSoup
import yaml
import requests

from .tasks import CETaskPool
from .coordination import atomic_write, file_lock
from .events import DEFAULT_MAX_AGE, TIMESTAMP_FORMAT, validate_max_age


class ChapterError(Exception):
    pass


def parse_points(html):
    match = re.search(r'var\s+points\s*=\s*(\[.*?\]);', html, re.S)
    if not match:
        raise ChapterError('Chapter map unavailable or format changed')
    # Parse CE's restricted object literals without executing remote JavaScript.
    pattern = re.compile(r"\{lat:([-\d.]+),lng:([-\d.]+),id:'(\d+)',icon:(\d+),name:'((?:\\.|[^'\\])*)',onCE:'(true|false)'\}")
    source = match[1][1:-1]
    result = {}
    while source.strip():
        point = pattern.match(source.strip())
        if not point:
            raise ChapterError('Unrecognized chapter map entry')
        lat, lon, ident, icon, name, on_ce = point.groups()
        name = re.sub(r"\\(['\\])", r'\1', name)
        latitude, longitude = float(lat), float(lon)
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise ChapterError('Invalid chapter coordinates')
        key = (ident, on_ce == 'true')
        if key in result:
            raise ChapterError('Duplicate chapter map ID')
        result[key] = dict(latitude=latitude, longitude=longitude, marker_name=name, map_icon=int(icon))
        source = source.strip()[point.end():]
        if source:
            if not source.startswith(','):
                raise ChapterError('Unrecognized chapter map separator')
            source = source[1:]
    return result


def parse_tree(html):
    soup = BeautifulSoup(html, 'html.parser')
    tree = soup.select_one('#ctl00_ctl00_club_treeview')
    match = re.search(r'"nodeData"\s*:\s*(\[)', html)
    if tree is None or match is None:
        raise ChapterError('Chapter organization tree unavailable')
    try:
        nodes, _ = json.JSONDecoder().raw_decode(html[match.start(1):])
        labels = iter(x.get_text(' ', strip=True) for x in tree.select('.rtIn'))
        chapters = {}
        def visit(node, parents):
            name = next(labels)
            ident, outside = node['value'].split(':')
            if not ident.isdigit() or outside not in {'true', 'false'}:
                raise ValueError()
            children = node.get('items', [])
            if children:
                for child in children:
                    visit(child, parents + [name])
            elif len(parents) >= 2:
                key = (ident, outside == 'false')
                if key in chapters:
                    raise ValueError()
                chapters[key] = {'name': name, 'organization_path': parents}
        for node in nodes:
            visit(node, [])
        if next(labels, None) is not None:
            raise ValueError()
        return chapters
    except (ValueError, TypeError, KeyError, StopIteration) as exc:
        raise ChapterError('Unrecognized chapter organization tree') from exc


def parse_details(html, ident, host):
    soup = BeautifulSoup(html, 'html.parser')
    def text(selector):
        element = soup.select_one(selector)
        return (element.get_text(' ', strip=True) or None) if element else None
    if not soup.select_one('#popup_content') or not text('#name_panel'):
        raise ChapterError(f'Chapter {ident}: detail page unavailable')
    for link in soup.select('a[href]'):
        if 'mt=None&item_id=' in link['href'] and not link['href'].endswith('item_id=' + ident):
            raise ChapterError(f'Chapter {ident}: mismatched detail response')
    website = soup.select_one('#website_block a[href]')
    return {'name': text('#name_panel'), 'address': text('#address_block'),
            'postal': text('#postal_block'), 'contact_name': text('#contact_name_block'),
            'phone': text('#phone_block'), 'email': text('#email_block'),
            'website': website['href'] if website else None,
            'description': text('#text_block'), 'organization_parent': text('#parent_label'),
            'org_chart_url': f'{host}/content.aspx?page_id=225&club_id=454497&mt=None&item_id={ident}'}


class ChapterCache:
    def __init__(self, host='https://www.example.org', directory=None, *, now=None):
        self.host = host.rstrip('/')
        self.directory = Path(directory or '~/.local/state/club/chapters').expanduser()
        suffix = '' if self.host == 'https://www.example.org' else '--' + hashlib.sha256(self.host.encode()).hexdigest()[:12]
        self.path = self.directory / ('inventory' + suffix + '.yaml')
        self.now = now or (lambda: datetime.now(timezone.utc))

    def _load(self):
        try:
            record = yaml.safe_load(self.path.read_text())
            if record['schema_version'] != 1 or record['host'] != self.host or not record['cache_revision']:
                return None
            datetime.strptime(record['last_refreshed'], TIMESTAMP_FORMAT)
            self._validate(record)
            return record
        except (OSError, ValueError, TypeError, KeyError, ChapterError, yaml.YAMLError):
            return None

    @staticmethod
    def _validate(record):
        chapters = record['chapters']
        if not isinstance(chapters, list) or record['total'] != len(chapters):
            raise ChapterError('Invalid chapter inventory')
        keys = set()
        for chapter in chapters:
            key = (chapter['id'], chapter['on_clubexpress'])
            if not isinstance(key[0], str) or not key[0].isdigit() or not isinstance(key[1], bool) or not chapter['name'] or key in keys:
                raise ChapterError('Invalid chapter inventory entry')
            keys.add(key)

    def _fresh(self, record, age):
        if record is None:
            return False
        if age is None:
            return True
        elapsed = (self.now() - datetime.strptime(record['last_refreshed'], TIMESTAMP_FORMAT)).total_seconds()
        return age != 0 and 0 <= elapsed <= age

    def read(self, fetch, max_age_secs=DEFAULT_MAX_AGE):
        validate_max_age(max_age_secs)
        initial = self._load()
        if self._fresh(initial, max_age_secs):
            return initial
        revision = initial['cache_revision'] if initial else None
        with file_lock(str(self.path) + '.lock'):
            record = self._load()
            if self._fresh(record, max_age_secs) or (max_age_secs == 0 and record and record['cache_revision'] != revision):
                return record
            record = fetch()
            self._validate(record)
            record = dict(record, host=self.host, schema_version=1, cache_revision=uuid.uuid4().hex,
                          last_refreshed=self.now().astimezone(timezone.utc).strftime(TIMESTAMP_FORMAT))
            atomic_write(self.path, yaml.safe_dump(record, sort_keys=False, allow_unicode=True))
            return record


class Chapters:
    def __init__(self, client, *, cache=None):
        self.client = client
        self.cache = cache or ChapterCache(client.options.host)

    def list(self, max_age_secs=DEFAULT_MAX_AGE):
        return self.cache.read(self._fetch, max_age_secs)

    @staticmethod
    def _get(client, path):
        # CE can close an idle worker connection. Retry this read-only GET once;
        # the adapter still applies the shared limit to the retry.
        try:
            response = client.session.get(client.options.host + path, timeout=30)
        except (requests.ConnectionError, requests.Timeout):
            response = client.session.get(client.options.host + path, timeout=30)
        response.raise_for_status()
        if path == '/content.aspx?page_id=225&club_id=454497':
            parse_points(response.text)
            client._chapter_finder_ready = True
        return response.text

    @classmethod
    def _detail(cls, client, ident, on_ce):
        if not getattr(client, '_chapter_finder_ready', False):
            cls._get(client, '/content.aspx?page_id=225&club_id=454497')
        path = f'/basic_modules/organization/cs.aspx?c={ident}' + ('' if on_ce else '&notOnCE=true')
        return parse_details(cls._get(client, path), ident, client.options.host)

    def _fetch(self):
        # Discovery, details, and verification share one request budget. Workers
        # own their sessions; never send the caller's session across threads.
        with CETaskPool(self.client.options) as pool:
            return self._fetch_inventory(pool)

    def _fetch_inventory(self, pool):
        path = '/content.aspx?page_id=225&club_id=454497'
        def get(path):
            return pool.submit(self._get, path).result()
        points = parse_points(get(path))
        tree = parse_tree(get(path + '&mt=None'))
        # The org chart includes chapters without a map coordinate.
        keys = tree.keys() | points.keys()
        if not keys:
            raise ChapterError('No chapters found; refusing to cache an unverified empty directory')
        chapters = []
        jobs = {pool.submit(self._detail, ident, on_ce): (ident, on_ce) for ident, on_ce in sorted(keys)}
        try:
            for job in as_completed(jobs):
                ident, on_ce = key = jobs[job]
                details = job.result()
                chapters.append(dict(id=ident, on_clubexpress=on_ce,
                                     organization_path=tree.get(key, {}).get('organization_path'),
                                     **({'latitude': None, 'longitude': None, 'marker_name': None, 'map_icon': None} | points.get(key, {})),
                                     **details))
        except Exception:
            for job in jobs:
                job.cancel()
            raise
        if points != parse_points(get(path)) or tree != parse_tree(get(path + '&mt=None')):
            raise ChapterError('Chapter directory changed during refresh; retry the listing')
        chapters.sort(key=lambda c: (c['name'].casefold(), c['id']))
        return {'club_id': '454497', 'total': len(chapters), 'chapters': chapters,
                'source': {'url': self.client.options.host + path, 'access_context': 'public',
                           'scope': 'Public Chapter Finder map and organization tree'}}
