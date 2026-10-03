from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import io
import json
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
import unittest
from unittest.mock import patch

import requests
import yaml

from club.chapters import ChapterCache, ChapterError, Chapters, parse_points, parse_tree, parse_details
from club.cli import main
from club.config import Options
from club.session import ClubClient

MAP = "var points = [{lat:30.1,lng:-97.2,id:'42',icon:1,name:'Dragon\\'s Go (5518)',onCE:'true'}];"
TREE = '''<div id="ctl00_ctl00_club_treeview"><span class="rtIn">AGA</span><span class="rtIn">Texas</span><span class="rtIn">Dragon's Go</span><span class="rtIn">Unmapped Club</span></div><script>{"nodeData":[{"value":"454497:false","items":[{"value":"11:false","items":[{"value":"42:false"},{"value":"43:false"}]}]}]}</script>'''
def detail(ident='42', name="Dragon's Go"):
    return f'''<div id="popup_content"><div id="name_panel">{name}</div><div id="address_block">123 Main</div><div id="postal_block">Austin, TX</div><div id="email_block"><a href="mailto:a@example.org">a@example.org</a></div><div id="text_block">Meet &amp; play<br>Tuesday</div><span id="parent_label">Texas</span><a href="/content.aspx?mt=None&item_id={ident}">Org</a></div>'''

def inventory():
    return {'total': 1, 'chapters': [{'id': '42', 'on_clubexpress': True, 'name': 'Go Club'}]}

class ChapterTests(unittest.TestCase):
    def test_parsers(self):
        point = parse_points(MAP)[('42', True)]
        self.assertEqual(point['marker_name'], "Dragon's Go (5518)")
        self.assertEqual(point['latitude'], 30.1)
        self.assertEqual(set(parse_tree(TREE)), {('42', True), ('43', True)})
        row = parse_details(detail(), '42', 'https://example.org')
        self.assertEqual(row['description'], 'Meet & play Tuesday')
        self.assertIsNone(row['phone'])
        for bad in ['login', MAP.replace('lat:30.1', 'lat:999'), MAP.replace('icon:1', 'icon:foo')]:
            with self.assertRaises(ChapterError): parse_points(bad)
        for bad in ['login', TREE.replace('<span class="rtIn">Texas</span>', '')]:
            with self.assertRaises(ChapterError): parse_tree(bad)
        with self.assertRaises(ChapterError): parse_details(detail('99'), '42', 'https://example.org')
        with self.assertRaises(ChapterError): parse_details('<h1>Unavailable</h1>', '42', '')

    def test_inventory_includes_unmapped_and_never_authenticates(self):
        with tempfile.TemporaryDirectory() as directory:
            client = ClubClient(Options(authmode='fail'))
            self.addCleanup(client.close)
            chapters = Chapters(client, cache=ChapterCache(directory=directory))
            pages = [MAP, TREE, MAP, TREE]
            def details(client, ident, on_ce):
                return parse_details(detail(ident, "Dragon's Go" if ident == '42' else 'Unmapped Club'), ident, client.options.host)
            with patch.object(chapters, '_get', side_effect=pages) as get, patch.object(chapters, '_detail', side_effect=details), patch.object(ClubClient, 'authenticated', side_effect=AssertionError):
                result = chapters.list()
                self.assertEqual(get.call_count, 4)
                self.assertEqual(result['total'], 2)
                self.assertIsNone(result['chapters'][1]['latitude'])
                self.assertEqual(chapters.list(), result)
            old = chapters.cache.path.read_bytes()
            with patch.object(chapters, '_get', side_effect=[MAP, TREE]), patch.object(chapters, '_detail', side_effect=requests.Timeout()):
                with self.assertRaises(requests.Timeout): chapters.list(0)
            self.assertEqual(chapters.cache.path.read_bytes(), old)
            with patch.object(chapters, '_get', side_effect=pages[:-1] + [TREE.replace('Unmapped Club', 'Renamed')]), patch.object(chapters, '_detail', side_effect=details):
                with self.assertRaises(ChapterError): chapters.list(0)
            self.assertEqual(chapters.cache.path.read_bytes(), old)

    def test_get_retries_transport_failure_once(self):
        client = ClubClient(Options())
        self.addCleanup(client.close)
        response = requests.Response()
        response.status_code = 200
        response._content = detail().encode()
        with patch.object(client.session, 'get', side_effect=[requests.ConnectionError(), response]) as get:
            self.assertEqual(Chapters._get(client, '/popup'), detail())
            self.assertEqual(get.call_count, 2)
        with patch.object(client.session, 'get', side_effect=requests.Timeout()) as get:
            with self.assertRaises(requests.Timeout): Chapters._get(client, '/popup')
            self.assertEqual(get.call_count, 2)

    def test_parallel_http_details_share_rate_limit(self):
        active = 0
        peak = 0
        starts = []
        gate = threading.Lock()
        overlap = threading.Event()
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                nonlocal active, peak
                query = parse_qs(urlsplit(self.path).query)
                is_detail = 'c' in query
                with gate:
                    starts.append(time.monotonic())
                    if is_detail:
                        active += 1
                        peak = max(peak, active)
                        if active == 2:
                            overlap.set()
                if is_detail and self.headers.get('Cookie') != 'chapter_ready=1':
                    body = 'Your session has expired'
                elif is_detail:
                    overlap.wait(3)
                    ident = query['c'][0]
                    body = detail(ident, 'Club ' + ident)
                else:
                    body = TREE if 'mt' in query else MAP
                payload = body.encode()
                self.send_response(200)
                if not is_detail:
                    self.send_header('Set-Cookie', 'chapter_ready=1; Path=/')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                if is_detail:
                    with gate:
                        active -= 1
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                host = 'http://127.0.0.1:' + str(server.server_port)
                client = ClubClient(Options(host=host, maxrequests=2, delay=.04, jitter=0))
                try:
                    chapters = Chapters(client, cache=ChapterCache(host, directory))
                    with patch.object(client.session, 'get', side_effect=AssertionError('Caller session shared')):
                        result = chapters.list()
                        self.assertEqual(chapters.list(), result)
                    self.assertEqual(result['total'], 2)
                    self.assertEqual(peak, 2)
                    self.assertIn(len(starts), [7, 8])
                    self.assertTrue(all(b - a >= .03 for a, b in zip(starts, starts[1:])))
                    self.assertEqual([c['id'] for c in result['chapters']], ['42', '43'])
                finally:
                    client.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_cache_expiry_corruption_hosts_and_failed_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            now = datetime(2026, 10, 1, tzinfo=timezone.utc)
            cache = ChapterCache(directory=directory, now=lambda: now)
            first = cache.read(inventory)
            self.assertEqual(cache.path.stat().st_mode & 0o777, 0o600)
            cache.now = lambda: now + timedelta(seconds=60)
            fail = lambda: self.fail('Unexpected fetch')
            self.assertEqual(cache.read(fail, 60), first)
            self.assertEqual(cache.read(fail, None), first)
            second = cache.read(inventory, 59)
            self.assertNotEqual(second['cache_revision'], first['cache_revision'])
            self.assertNotEqual(cache.read(inventory, 0)['cache_revision'], second['cache_revision'])
            original = cache.path.read_bytes()
            with self.assertRaises(ChapterError): cache.read(lambda: {'total': 2, 'chapters': []}, 0)
            self.assertEqual(original, cache.path.read_bytes())
            cache.path.write_text('chapters: [')
            self.assertEqual(cache.read(inventory, None)['total'], 1)
            self.assertNotEqual(cache.path, ChapterCache('https://other.org', directory).path)
            for age in [-1, float('inf'), float('nan'), True]:
                with self.assertRaises(ValueError): cache.read(inventory, age)

    def test_concurrent_refresh_coalesces(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = ChapterCache(directory=directory)
            cache.read(inventory)
            barrier = threading.Barrier(4)
            local = threading.local()
            load = cache._load
            def synchronized():
                result = load()
                if not getattr(local, 'ready', False):
                    local.ready = True
                    barrier.wait(5)
                return result
            with patch.object(cache, '_load', side_effect=synchronized), patch('club.chapters.uuid.uuid4', wraps=__import__('uuid').uuid4) as revision:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    rows = list(pool.map(lambda _: cache.read(inventory, 0), range(4)))
                self.assertEqual(revision.call_count, 1)
                self.assertEqual(len({r['cache_revision'] for r in rows}), 1)

    def test_cli_formats_options_and_errors(self):
        for mode in ['text', 'color', 'yaml', 'json']:
            out = io.StringIO()
            with patch('club.cli.Chapters.list', return_value=inventory()) as listing, patch('sys.stdout', out):
                self.assertEqual(main(['--output', mode, 'chapter', 'ls', '--max-age', 'none']), 0)
                listing.assert_called_once_with(max_age_secs=None)
            if mode in {'json', 'yaml'}:
                self.assertEqual((json.loads if mode == 'json' else yaml.safe_load)(out.getvalue()), inventory())
            else:
                self.assertIn('Go Club', out.getvalue())
                self.assertEqual('\x1b[' in out.getvalue(), mode == 'color')
        with patch('club.cli.Chapters.list', side_effect=ChapterError('Directory failed')), patch('sys.stdout', io.StringIO()) as out, patch('sys.stderr', io.StringIO()) as err:
            self.assertEqual(main(['chapter', 'ls', '--output', 'json', '--max-age-secs', '0']), 1)
            self.assertEqual(out.getvalue(), '')
            self.assertIn('Directory failed', err.getvalue())
