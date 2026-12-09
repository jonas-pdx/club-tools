"""Read-only blog inventories and post content, with complete expiring snapshots."""
import ast
from datetime import datetime, timezone
import hashlib
import json
import html as html_module
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit
import uuid

from bs4 import BeautifulSoup
import yaml

from .coordination import atomic_write, file_lock
from .events import DEFAULT_MAX_AGE, TIMESTAMP_FORMAT, validate_max_age
from .forms import form_fields


class BlogError(Exception):
    pass


def identifier(value):
    value = str(value)
    if not re.fullmatch(r'[0-9]+', value):
        raise ValueError('Blog and post IDs must be numeric ClubExpress IDs')
    return value


def query_id(url, key):
    values = parse_qs(urlsplit(url).query).get(key, [])
    if len(values) != 1 or not re.fullmatch(r'[0-9]+', values[0]):
        raise BlogError('Missing or invalid blog/post identity')
    return values[0]


def parse_blogs(html):
    soup = BeautifulSoup(html, 'html.parser')
    table = soup.select_one('.manager-table')
    if table is None or 'Blog Title' not in table.get_text():
        raise BlogError('Blogs manager unavailable or format changed')
    blogs = []
    for row in table.select('tbody > tr'):
        cells = row.find_all('td', recursive=False)
        if len(cells) == 1 and 'No blogs' in cells[0].get_text():
            continue
        if len(cells) != 6:
            raise BlogError('Unrecognized blog row')
        link = row.select_one('a.delete-link[href]')
        if link is None:
            raise BlogError('Blog identity missing')
        values = [c.get_text(' ', strip=True) for c in cells]
        if not values[3].isdigit() or not values[4].isdigit():
            raise BlogError('Invalid blog counts')
        blogs.append(dict(id=query_id(link['href'], 'item_id'), title=values[0], visibility=values[1],
                          total=int(values[3]), author_count=int(values[4])))
    if len({b['id'] for b in blogs}) != len(blogs):
        raise BlogError('Duplicate blog ID')
    return blogs


def parse_posts(html, blog, host):
    soup = BeautifulSoup(html, 'html.parser')
    selected = soup.select_one('select[id$="blog_dropdown"] option[selected]')
    if selected is None or selected.get('value') != blog['id']:
        raise BlogError('Post manager returned a different blog')
    match = re.search(r'Results:\s*([\d,]+) post\(s\) found', soup.get_text(' ', strip=True))
    if not match or int(match[1].replace(',', '')) != blog['total']:
        raise BlogError('Blog post count changed or results missing')
    posts = []
    for row in soup.select('.manager-table tbody > tr'):
        cells = row.find_all('td', recursive=False)
        if len(cells) == 1 and 'No blog posts found.' in cells[0].get_text() and blog['total'] == 0:
            continue
        if len(cells) != 5:
            raise BlogError('Unrecognized post row')
        link = row.select_one('a.view-link[href]')
        if link is None or query_id(link['href'], 'item_id') != blog['id']:
            raise BlogError('Post blog identity mismatch')
        ident = query_id(link['href'], 'pst')
        title, _, raw_date, views, _ = [c.get_text(' ', strip=True) for c in cells]
        published = None
        if raw_date in {'Draft', 'Offline'}:
            status = raw_date.lower()
        else:
            try:
                published = datetime.strptime(raw_date, '%m/%d/%Y').date().isoformat()
            except ValueError as exc:
                raise BlogError('Unrecognized publication date') from exc
            status = 'published'
        if not views.replace(',', '').isdigit():
            raise BlogError('Invalid post view count')
        posts.append(dict(id=ident, blog_id=blog['id'], blog_title=blog['title'],
                          blog_visibility=blog['visibility'], title=title, status=status,
                          published_date=published, visible=bool(cells[1].select_one('img[src*="check"]')),
                          views=int(views.replace(',', '')),
                          url=f'{host}/content.aspx?page_id=2507&club_id=454497&item_id={blog["id"]}&pst={ident}'))
    current = soup.select_one('.paging .current')
    page = int(current.get_text()) if current and current.get_text().isdigit() else 1
    next_link = soup.select_one('.paging a.next:not(.disabled)')
    next_page = None
    if next_link:
        match = re.fullmatch(r"goToPage\('(\d+)'\); return false;", next_link.get('onclick', ''))
        if not match or int(match[1]) != page + 1:
            raise BlogError('Unrecognized blog pagination')
        next_page = int(match[1])
    return posts, page, next_page


def parse_post(html, post):
    soup = BeautifulSoup(html, 'html.parser')
    form = soup.select_one('form[action]')
    if form is None or query_id(form['action'], 'item_id') != post['id'] or query_id(form['action'], 'bid') != post['blog_id']:
        raise BlogError('Post detail identity mismatch')
    def required(selector):
        node = soup.select_one(selector)
        if node is None:
            raise BlogError('Post editor unavailable or format changed')
        return node
    title = required('#ctl00_title_text').get('value', '')
    author = required('#ctl00_author_dropdown option[selected]')
    summary = required('#ctl00_summary_text').get_text()
    visibility = required('input[name="ctl00$visibility"][checked]').get('value')
    status = {'draft_radio_button': 'draft', 'offline_radio_button': 'offline',
              'visible_radio_button': 'published'}.get(visibility)
    if status is None:
        raise BlogError('Unrecognized post status')
    match = re.search(r"function loadQuillText\([^)]*\)\s*\{\s*var html = ('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\");", html)
    if match is None:
        raise BlogError('Post content unavailable')
    try:
        content = html_module.unescape(ast.literal_eval(match[1]))
    except (ValueError, SyntaxError) as exc:
        raise BlogError('Cannot decode post content') from exc
    raw_date = required('#ctl00_post_date_textbox').get('value', '')
    try:
        pub_date = datetime.strptime(raw_date, '%m/%d/%Y').date().isoformat() if raw_date else None
    except ValueError as exc:
        raise BlogError('Invalid post editor date') from exc
    # Editor stores a local wall clock. It does not establish a timezone.
    time = required('#ctl00_time_picker_dateInput').get('value') or None
    tags = None
    for match in re.finditer(r'\$create\(Telerik.Web.UI.RadAutoCompleteBox,\s*(\{)', html):
        try:
            config, _ = json.JSONDecoder().raw_decode(html[match.start(1):])
            if config.get('clientStateFieldID') == 'ctl00_tags_tag_box_ClientState':
                tags = [{'id': entry.get('value'), 'name': entry['text']} for entry in config.get('entryData', [])]
                break
        except (ValueError, KeyError, TypeError) as exc:
            raise BlogError('Cannot decode post tags') from exc
    return dict(post, title=title, status=status, published_date=pub_date if status == 'published' else None,
                author={'id': author.get('value'), 'name': author.get_text(' ', strip=True)},
                summary=summary, tags=tags, publication_time_local=time if status == 'published' else None,
                publication_timezone=None, content_html=content,
                content_text=BeautifulSoup(content, 'html.parser').get_text('\n', strip=True))


class BlogCache:
    def __init__(self, host='https://www.example.org', directory=None, *, now=None):
        self.host = host.rstrip('/')
        self.directory = Path(directory or '~/.local/state/club/blogs').expanduser()
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.suffix = '' if self.host == 'https://www.example.org' else '--' + hashlib.sha256(self.host.encode()).hexdigest()[:12]

    def path_for(self, kind, ident=None):
        if kind not in {'inventory', 'post'} or (kind == 'post' and ident is None):
            raise ValueError('Invalid blog cache key')
        key = kind + ('-' + identifier(ident) if ident is not None else '')
        return self.directory / (key + self.suffix + '.yaml')

    @staticmethod
    def validate(record, kind, ident):
        if kind == 'post':
            if 'tags' not in record or record['id'] != ident or not isinstance(record['content_html'], str) or not isinstance(record['content_text'], str) or not isinstance(record['author'], dict):
                raise BlogError('Invalid cached blog post')
            if not isinstance(record['summary'], str) or not record['author']['name'] or not record['author']['id']:
                raise BlogError('Incomplete cached blog post')
            tags = record['tags']
            if tags is not None and (not isinstance(tags, list) or any(not isinstance(t['name'], str) for t in tags)):
                raise BlogError('Invalid cached post tags')
            for key in ('publication_time_local', 'publication_timezone', 'inventory_last_refreshed'):
                if key not in record:
                    raise BlogError('Incomplete cached post metadata')
            posts = [record]
        else:
            posts = record['posts']
            blogs = record['blogs']
            if not isinstance(posts, list) or not isinstance(blogs, list) or record['total'] != len(posts):
                raise BlogError('Invalid cached blog inventory')
            if ident is not None and [b['id'] for b in blogs] != [ident]:
                raise BlogError('Invalid cached blog scope')
            if len({b['id'] for b in blogs}) != len(blogs):
                raise BlogError('Duplicate cached blogs')
            for b in blogs:
                if not b['title'] or b['total'] != sum(p['blog_id'] == b['id'] for p in posts):
                    raise BlogError('Incomplete cached blog inventory')
            if any(p['blog_id'] not in {b['id'] for b in blogs} for p in posts):
                raise BlogError('Unknown blog in cache')
        seen = set()
        for p in posts:
            identifier(p['id']); identifier(p['blog_id'])
            if p['id'] in seen or not p['title'] or p['status'] not in {'published', 'draft', 'offline'}:
                raise BlogError('Invalid cached post metadata')
            if not isinstance(p['views'], int) or not isinstance(p['visible'], bool) or not p['url'] or not p['blog_title'] or not p['blog_visibility']:
                raise BlogError('Incomplete cached post metadata')
            if p['published_date'] is not None:
                datetime.strptime(p['published_date'], '%Y-%m-%d')
            seen.add(p['id'])

    def read(self, kind, ident, fetch, max_age_secs=DEFAULT_MAX_AGE):
        validate_max_age(max_age_secs)
        ident = identifier(ident) if ident is not None else None
        path = self.path_for(kind, ident)
        def load():
            try:
                record = yaml.safe_load(path.read_text())
                if record['schema_version'] != 1 or record['host'] != self.host or not record['cache_revision']:
                    return None
                datetime.strptime(record['last_refreshed'], TIMESTAMP_FORMAT)
                self.validate(record, kind, ident)
                return record
            except (OSError, ValueError, TypeError, KeyError, BlogError, yaml.YAMLError):
                return None
        def fresh(record):
            if record is None:
                return False
            elapsed = (self.now() - datetime.strptime(record['last_refreshed'], TIMESTAMP_FORMAT)).total_seconds()
            return max_age_secs is None or (max_age_secs != 0 and 0 <= elapsed <= max_age_secs)
        initial = load()
        if fresh(initial):
            return initial
        revision = initial['cache_revision'] if initial else None
        with file_lock(str(path) + '.lock'):
            record = load()
            if fresh(record) or (max_age_secs == 0 and record and record['cache_revision'] != revision):
                return record
            record = fetch()
            self.validate(record, kind, ident)
            record = dict(record, schema_version=1, host=self.host, cache_revision=uuid.uuid4().hex,
                          last_refreshed=self.now().astimezone(timezone.utc).strftime(TIMESTAMP_FORMAT))
            atomic_write(path, yaml.safe_dump(record, sort_keys=False, allow_unicode=True))
            return record


class Blogs:
    def __init__(self, client, *, cache=None):
        self.client = client
        self.cache = cache or BlogCache(client.options.host)

    def list(self, blog_id=None, *, max_age_secs=DEFAULT_MAX_AGE):
        ident = identifier(blog_id) if blog_id is not None else None
        return self.cache.read('inventory', ident, lambda: self._authenticated_inventory(ident), max_age_secs)

    def _authenticated_inventory(self, ident):
        # Pagination uses server-side state. Serialize entire inventories across processes.
        with file_lock(str(self.client.options.tokenfile) + '.blogs-search.lock'):
            return self.client.authenticated(lambda: self._inventory(ident), lambda r: r is not None)

    def _inventory(self, ident):
        c = self.client
        def get_blogs():
            r = c.session.get(c._url(2500) + '&actr=2', timeout=30)
            if not c.is_authenticated(r):
                return None
            r.raise_for_status()
            blogs = parse_blogs(r.text)
            if ident is not None:
                blogs = [b for b in blogs if b['id'] == ident]
                if not blogs:
                    raise BlogError(f'Blog {ident} not found')
            return blogs
        blogs = get_blogs()
        if blogs is None:
            return None
        posts = []
        for blog in blogs:
            url = c._url(2502) + '&item_id=' + blog['id'] + '&action=edit'
            r = c.session.get(url, timeout=30)
            if not c.is_authenticated(r):
                return None
            r.raise_for_status()
            current = BeautifulSoup(r.text, 'html.parser').select_one('.paging .current')
            if current and current.get_text(strip=True) != '1':
                fields = form_fields(r.text)
                fields.update({'__EVENTTARGET': 'ctl00$ctl00$ajax_manager', '__EVENTARGUMENT': '1'})
                r = c.session.post(url, data=fields, timeout=30)
            entries = []
            expected_page = 1
            while True:
                if not c.is_authenticated(r):
                    return None
                r.raise_for_status()
                page_posts, page, next_page = parse_posts(r.text, blog, c.options.host)
                if page != expected_page:
                    raise BlogError('Blog pagination returned the wrong page')
                entries.extend(page_posts)
                if len(entries) > blog['total']:
                    raise BlogError('Blog pagination exceeded expected count')
                if next_page is None:
                    break
                if not page_posts:
                    raise BlogError('Empty intermediate blog page')
                fields = form_fields(r.text)
                fields.update({'__EVENTTARGET': 'ctl00$ctl00$ajax_manager', '__EVENTARGUMENT': str(next_page)})
                r = c.session.post(url, data=fields, timeout=30)
                expected_page = next_page
            if len(entries) != blog['total']:
                raise BlogError('Incomplete blog pagination')
            posts.extend(entries)
        final = get_blogs()
        if final is None:
            return None
        if final != blogs:
            raise BlogError('Blog inventory changed during collection; retry')
        return {'total': len(posts), 'blogs': blogs, 'posts': posts,
                'scope': 'Administrative inventory including closed blogs, drafts, and offline posts'}

    def get(self, post_id, *, max_age_secs=DEFAULT_MAX_AGE):
        ident = identifier(post_id)
        def fetch():
            inventory = self.list(max_age_secs=max_age_secs)
            post = next((p for p in inventory['posts'] if p['id'] == ident), None)
            if post is None and max_age_secs != 0:
                inventory = self.list(max_age_secs=0)
                post = next((p for p in inventory['posts'] if p['id'] == ident), None)
            if post is None:
                raise BlogError(f'Blog post {ident} not found')
            def request():
                url = (self.client.options.host + '/popup.aspx?page_id=2503&club_id=454497'
                       + '&item_id=' + ident + '&action=edit&bid=' + post['blog_id'])
                r = self.client.session.get(url, timeout=30)
                if r.status_code in {401, 403} or BeautifulSoup(r.text, 'html.parser').select_one('input[type="password"]'):
                    return None
                r.raise_for_status()
                record = parse_post(r.text, post)
                record['inventory_last_refreshed'] = inventory['last_refreshed']
                return record
            return self.client.authenticated(request, lambda r: r is not None)
        return self.cache.read('post', ident, fetch, max_age_secs)
