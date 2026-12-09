from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import multiprocessing
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import requests
import yaml

from club.events import EventCache, EventDetailsError, TIMESTAMP_FORMAT, event_slug, parse_event

NOW = datetime(2026, 10, 2, 21, 0, 0, tzinfo=timezone.utc)


def process_cache(directory, counter):
    cache = EventCache(directory=directory)
    def fetch():
        with counter.get_lock():
            counter.value += 1
        time.sleep(.1)
        return {'id': '42', 'title': 'Shared Event'}
    cache.read('Shared Event', event_id='42', fetch=fetch)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cache = EventCache(directory=self.temp.name, now=lambda: NOW)
        self.calls = 0

    def fetch(self):
        self.calls += 1
        return {'id': '42', 'title': 'Event / Example: 2026', 'description': {'text': 'Fetched body'}}

    def read(self, age=None):
        return self.cache.read('Event / Example: 2026', event_id='42', fetch=self.fetch, max_age_secs=age)

    def test_cache_age_null_zero_boundary_and_timestamp(self):
        first = self.read()
        self.assertEqual(first['last_refreshed'], '2026-10-02 21:00_00 +0000')
        self.cache.now = lambda: NOW + timedelta(seconds=60)
        self.read(None)
        self.read(60)
        self.assertEqual(self.calls, 1)
        self.read(59.9)
        self.assertEqual(self.calls, 2)
        self.read(0)
        self.assertEqual(self.calls, 3)
        path = self.cache.path_for(first['title'], '42')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(yaml.safe_load(path.read_text())['id'], '42')

    def test_failed_refresh_preserves_cache(self):
        original = self.read()
        def fail():
            raise requests.Timeout('network down')
        with self.assertRaises(requests.Timeout):
            self.cache.read(original['title'], event_id='42', fetch=fail, max_age_secs=0)
        self.assertEqual(self.read(), original)

    def test_invalid_response_preserves_cache(self):
        original = self.read()
        with self.assertRaises(EventDetailsError):
            self.cache.read(original['title'], event_id='42', fetch=lambda: {'id': '99', 'title': 'Wrong'}, max_age_secs=0)
        self.assertEqual(self.read(), original)

    def test_corrupt_cache_refreshes_even_without_age_limit(self):
        record = self.read()
        self.cache.path_for(record['title'], '42').write_text('invalid: [')
        self.read()
        self.assertEqual(self.calls, 2)

    def test_future_timestamp_and_invalid_ages(self):
        self.read()
        self.cache.now = lambda: NOW - timedelta(seconds=10)
        self.read(None)
        self.assertEqual(self.calls, 1)
        self.read(60)
        self.assertEqual(self.calls, 2)
        for age in [-1, float('nan'), float('inf'), True, '60']:
            with self.subTest(age=age), self.assertRaises(ValueError):
                self.read(age)

    def test_names_renames_and_hosts(self):
        record = self.read()
        old = self.cache.path_for(record['title'], '42')
        other = self.cache.path_for(record['title'], '43')
        self.assertNotEqual(old, other)
        self.assertEqual(event_slug('../../Évent: / A?'), 'event-a')
        self.assertLess(len(self.cache.path_for('x'*1000, '42').name), 150)
        updated = self.cache.read(record['title'], event_id='42', fetch=lambda: {'id': '42', 'title': 'New title'}, max_age_secs=0)
        self.assertFalse(old.exists())
        self.assertTrue(self.cache.path_for('New title', '42').exists())
        self.assertEqual(self.read(), updated)  # old name still resolves by ID
        other_host = EventCache('https://another.example', self.temp.name)
        self.assertNotEqual(other_host.path_for('New title', '42'), self.cache.path_for('New title', '42'))
        with self.assertRaises(ValueError):
            self.cache.path_for('title', '../../escape')

    def test_parallel_forced_refresh_coalesces(self):
        self.read()
        barrier = threading.Barrier(8)
        initial = self.cache._load
        local = threading.local()
        def synchronized_load(*args):
            result = initial(*args)
            if not getattr(local, 'passed', False):
                local.passed = True
                barrier.wait(timeout=5)
            return result
        with patch.object(self.cache, '_load', side_effect=synchronized_load):
            with ThreadPoolExecutor(max_workers=8) as pool:
                records = list(pool.map(lambda _: self.read(0), range(8)))
        self.assertEqual(self.calls, 2)
        self.assertEqual(len({x['cache_revision'] for x in records}), 1)

    def test_processes_share_cache_lock(self):
        context = multiprocessing.get_context('fork')
        counter = context.Value('i', 0)
        procs = [context.Process(target=process_cache, args=(self.temp.name, counter)) for _ in range(4)]
        for p in procs:
            p.start()
        for p in procs:
            p.join(5)
            self.assertEqual(p.exitcode, 0)
        self.assertEqual(counter.value, 1)


class ParserTests(unittest.TestCase):
    def response(self):
        r = requests.Response()
        r.status_code = 200
        r.url = 'https://www.example.org/content.aspx?page_id=4002&club_id=454497&item_id=42'
        r._content = b'''<h2>Full event title</h2>
        <div class="section date-time"><h3>Date and Time</h3><div>Saturday, November 14, 2026, 10:00 AM until 4:30 PM</div></div>
        <div class="section"><h3>Location</h3><div class="event-location-text">Library<br>5110 Jamesville Rd<br>Jamesville, NY 13078<br>USA</div></div>
        <div class="section"><h3>About this event</h3><div>A <b>full</b> description.</div></div>
        <div class="section"><h3>Category</h3>Tournament</div>
        <div id="register_section"></div>
        <a id="ctl00_ctl00_detail_registration_register_button" href="#" onclick="__doPostBack('registration_target','');return false;">Register Now</a>'''
        return r

    def test_description_location_dates_postback(self):
        r = parse_event(self.response(), '42', 'https://www.example.org')
        self.assertEqual(r['description']['text'], 'A full description.')
        self.assertIn('<b>full</b>', r['description']['html'])
        self.assertEqual(r['location']['address']['postal_code'], '13078')
        self.assertEqual(r['location']['address']['city'], 'Jamesville')
        self.assertEqual(r['date']['finish_time'], '16:30:00')
        self.assertEqual(r['registration']['action']['kind'], 'postback')
        self.assertTrue(r['registration']['action']['url'].endswith('#register_section'))
        self.assertEqual(r['public_access']['state'], 'unknown')

    def test_external_link_and_unavailable_event(self):
        r = self.response()
        r._content = r.content.replace(b'href="#"', b'href="https://example.com/register"')
        self.assertEqual(parse_event(r, '42', 'https://www.example.org')['registration']['action']['url'], 'https://example.com/register')
        r.url = 'https://www.example.org/content.aspx?page_id=4001&club_id=454497'
        with self.assertRaises(EventDetailsError):
            parse_event(r, '42', 'https://www.example.org')
