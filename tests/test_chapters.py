from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import io
import json
import tempfile
import threading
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
            pages = [MAP, TREE, detail(), detail('43', 'Unmapped Club'), MAP, TREE]
            with patch.object(chapters, '_get', side_effect=pages) as get, patch.object(client, 'authenticated', side_effect=AssertionError):
                result = chapters.list()
                self.assertEqual(get.call_count, 6)
                self.assertEqual(result['total'], 2)
                self.assertIsNone(result['chapters'][1]['latitude'])
                self.assertEqual(chapters.list(), result)
            old = chapters.cache.path.read_bytes()
            with patch.object(chapters, '_get', side_effect=[MAP, TREE, detail(), requests.Timeout()]):
                with self.assertRaises(requests.Timeout): chapters.list(0)
            self.assertEqual(chapters.cache.path.read_bytes(), old)
            with patch.object(chapters, '_get', side_effect=pages[:-1] + [TREE.replace('Unmapped Club', 'Renamed')]):
                with self.assertRaises(ChapterError): chapters.list(0)
            self.assertEqual(chapters.cache.path.read_bytes(), old)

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
