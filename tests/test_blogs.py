from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, Mock

import requests

from club.blogs import Blogs, BlogCache, BlogError, parse_blogs, parse_posts, parse_post
from club.cli import main, parser
from club.config import Options
from club.session import ClubClient

BLOG = {'id': '42', 'title': 'Club News', 'visibility': 'Closed', 'total': 2, 'author_count': 1}
MANAGER = '''<a href="?action=logout">Logout</a><table class="manager-table"><thead><tr><th>Blog Title</th></tr></thead>
<tbody><tr><td>Club News</td><td>Closed</td><td></td><td>2</td><td>1</td><td><a class="delete-link" href="?item_id=42&amp;action=delete"></a></td></tr></tbody></table>'''


def page(number=1, post_id='101', status='10/1/2026', next_page=2, count=2):
    paging = f'''<div class="paging"><span class="current">{number}</span>'''
    if next_page:
        paging += f'''<a class="next" onclick="goToPage('{next_page}'); return false;"></a>'''
    return f'''<a href="?action=logout">Logout</a><select id="ctl00_ctl00_blog_dropdown" name="ctl00$ctl00$blog_dropdown"><option selected value="42">Club News</option></select>
Results: {count} post(s) found {paging}</div><table class="manager-table"><tbody><tr>
<td>Post {post_id}</td><td><img src="/images/check.gif"></td><td>{status}</td><td>4</td>
<td><a class="view-link" href="?item_id=42&amp;pst={post_id}"></a></td></tr></tbody></table>'''


def inventory():
    rows, _, _ = parse_posts(page(), BLOG, 'https://www.example.org')
    second, _, _ = parse_posts(page(2, '102', 'Draft', None), BLOG, 'https://www.example.org')
    return {'last_refreshed': '2026-10-02 00:00_00 +0000', 'total': 2, 'blogs': [dict(BLOG)], 'posts': rows + second}


def editor(post_id='101'):
    return f'''<form action="?item_id={post_id}&amp;bid=42"><input id="ctl00_title_text" value="Edited title">
<select id="ctl00_author_dropdown"><option selected value="9">Writer</option></select>
<textarea id="ctl00_summary_text">Summary</textarea><input name="ctl00$visibility" checked value="visible_radio_button">
<input id="ctl00_post_date_textbox" value="10/1/2026"><input id="ctl00_time_picker_dateInput" value="6:00 AM"></form>
<script>function loadQuillText(callback) {{ var html = '&lt;p&gt;Hello &amp;amp; welcome&lt;/p&gt;&lt;iframe src="https://example.org/video"&gt;&lt;/iframe&gt;'; }}</script>'''


def response(html):
    r = requests.Response(); r.status_code = 200; r._content = html.encode(); return r


class BlogTests(unittest.TestCase):
    def test_parsers_status_content_and_identity(self):
        self.assertEqual(parse_blogs(MANAGER), [BLOG])
        posts = inventory()['posts']
        self.assertEqual(posts[0]['published_date'], '2026-10-01')
        self.assertEqual(posts[1]['status'], 'draft')
        self.assertIsNone(posts[1]['published_date'])
        self.assertEqual(parse_posts(page(status='Offline'), BLOG, '')[0][0]['status'], 'offline')
        record = parse_post(editor(), posts[0])
        self.assertEqual(record['content_text'], 'Hello & welcome')
        self.assertIn('<iframe', record['content_html'])
        self.assertEqual(record['author']['name'], 'Writer')
        self.assertEqual(record['title'], 'Edited title')
        for bad in [editor('999'), 'login', editor().replace('bid=42', 'bid=43')]:
            with self.assertRaises(BlogError): parse_post(bad, posts[0])
        for bad in [page().replace('value="42"', 'value="43"'), page(count=99), page().replace('pst=101', 'pst=bad')]:
            with self.assertRaises(BlogError): parse_posts(bad, BLOG, '')

    def test_cache_expiration_malformed_host_scope_and_failed_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            now = [datetime(2026, 10, 2, tzinfo=timezone.utc)]
            cache = BlogCache(directory=directory, now=lambda: now[0])
            fetch = Mock(side_effect=inventory)
            first = cache.read('inventory', None, fetch)
            self.assertEqual(cache.read('inventory', None, fetch), first)
            self.assertEqual(fetch.call_count, 1)
            now[0] += timedelta(days=2)
            self.assertEqual(cache.read('inventory', None, fetch, None), first)
            fresh = cache.read('inventory', None, fetch)
            self.assertNotEqual(first['cache_revision'], fresh['cache_revision'])
            path = cache.path_for('inventory'); old = path.read_bytes()
            with self.assertRaises(requests.Timeout):
                cache.read('inventory', None, Mock(side_effect=requests.Timeout), 0)
            self.assertEqual(path.read_bytes(), old)
            path.write_text('posts: broken')
            cache.read('inventory', None, fetch, None)
            self.assertEqual(fetch.call_count, 3)
            self.assertNotEqual(cache.path_for('inventory'), BlogCache('https://other.org', directory).path_for('inventory'))
            with self.assertRaises(BlogError): cache.read('inventory', '99', inventory, 0)
            with self.assertRaises(ValueError): cache.path_for('post', '../evil')
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_concurrent_forced_reads_coalesce(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = BlogCache(directory=directory)
            gate = threading.Event()
            def fetch():
                gate.set(); time.sleep(.15); return inventory()
            with ThreadPoolExecutor(2) as pool:
                first = pool.submit(cache.read, 'inventory', None, fetch, 0)
                gate.wait(2)
                second = pool.submit(cache.read, 'inventory', None, fetch, 0)
                self.assertEqual(first.result()['cache_revision'], second.result()['cache_revision'])

    def test_complete_pagination_reset_and_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            c = ClubClient(Options(tokenfile=Path(directory)/'token', delay=0, jitter=0))
            self.addCleanup(c.close)
            blogs = Blogs(c, cache=BlogCache(directory=directory))
            with patch.object(c, 'authenticated', side_effect=lambda request, accepted: request()), \
                 patch.object(c.session, 'get', side_effect=[response(MANAGER), response(page(2, '102', 'Draft', None)), response(MANAGER)]), \
                 patch.object(c.session, 'post', side_effect=[response(page()), response(page(2, '102', 'Draft', None))]) as post:
                result = blogs.list()
                self.assertEqual(result['total'], 2)
                self.assertEqual([call.kwargs['data']['__EVENTARGUMENT'] for call in post.call_args_list], ['1', '2'])
            old = blogs.cache.path_for('inventory').read_bytes()
            with patch.object(c, 'authenticated', side_effect=lambda request, accepted: request()), \
                 patch.object(c.session, 'get', side_effect=[response(MANAGER), response(page(next_page=None))]):
                with self.assertRaises(BlogError): blogs.list(max_age_secs=0)
            self.assertEqual(blogs.cache.path_for('inventory').read_bytes(), old)
            with patch.object(c, 'authenticated', side_effect=AssertionError('cache hit must not authenticate')):
                self.assertEqual(blogs.list()['total'], 2)

    def test_get_resolves_id_and_cache_hit_needs_no_session(self):
        with tempfile.TemporaryDirectory() as directory:
            c = ClubClient(Options(tokenfile=Path(directory)/'token'))
            self.addCleanup(c.close)
            blogs = Blogs(c, cache=BlogCache(directory=directory))
            with patch.object(blogs, 'list', return_value=inventory()), \
                 patch.object(c, 'authenticated', side_effect=lambda request, accepted: request()), \
                 patch.object(c.session, 'get', return_value=response(editor())) as get:
                result = blogs.get('101')
                self.assertIn('item_id=101&action=edit&bid=42', get.call_args.args[0])
                self.assertEqual(result['summary'], 'Summary')
            with patch.object(blogs, 'list', side_effect=AssertionError), patch.object(c, 'authenticated', side_effect=AssertionError):
                self.assertEqual(blogs.get('101'), result)
            with patch.object(blogs, 'list', return_value=inventory()):
                with self.assertRaises(BlogError): blogs.get('999')

    def test_tags_preserve_assigned_values_not_available_choices(self):
        html = editor() + '\n<script>$create(Telerik.Web.UI.RadAutoCompleteBox, {"clientStateFieldID":"ctl00_tags_tag_box_ClientState","entryData":[{"text":"go, sumo","value":"8"}],"dropDownItemData":[{"text":"unassigned","value":"9"}]}, {});</script>'
        result = parse_post(html, inventory()['posts'][0])
        self.assertEqual(result['tags'], [{'id': '8', 'name': 'go, sumo'}])
        self.assertEqual(parse_post(html.replace('"entryData":[{"text":"go, sumo","value":"8"}],', ''), inventory()['posts'][0])['tags'], [])
        self.assertIsNone(parse_post(editor(), inventory()['posts'][0])['tags'])

    def test_duplicate_posts_and_changed_final_inventory_rejected(self):
        bad = inventory()
        bad['posts'][1] = dict(bad['posts'][0])
        with self.assertRaises(BlogError): BlogCache.validate(bad, 'inventory', None)
        with tempfile.TemporaryDirectory() as directory:
            c = ClubClient(Options(tokenfile=Path(directory)/'token'))
            self.addCleanup(c.close)
            blogs = Blogs(c, cache=BlogCache(directory=directory))
            with patch.object(c, 'authenticated', side_effect=lambda request, accepted: request()), \
                 patch.object(c.session, 'get', side_effect=[response(MANAGER), response(page()), response(MANAGER.replace('<td>2</td>', '<td>3</td>'))]), \
                 patch.object(c.session, 'post', return_value=response(page(2, '102', 'Draft', None))):
                with self.assertRaises(BlogError): blogs.list()
            self.assertFalse(blogs.cache.path_for('inventory').exists())

    def test_cli(self):
        self.assertEqual(parser().parse_args(['blog', 'ls', '42', '--max-age', 'none']).max_age_secs, None)
        with patch('club.cli.load_options', return_value=Options(output='json')), patch('club.cli.Blogs') as cls, patch('sys.stdout', new_callable=io.StringIO) as out:
            cls.return_value.list.return_value = inventory()
            self.assertEqual(main(['blog', 'ls', '42', '--max-age', '0', '--output', 'json']), 0)
            cls.return_value.list.assert_called_once_with('42', max_age_secs=0)
            self.assertIn('\"id\": \"101\"', out.getvalue())


if __name__ == '__main__':
    unittest.main()
