"""Read-only administrative document inventories and authenticated downloads."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import parse_qs, urlsplit, urljoin
import uuid

from bs4 import BeautifulSoup
import yaml

from .coordination import atomic_write, file_lock
from .events import DEFAULT_MAX_AGE, TIMESTAMP_FORMAT, validate_max_age


class DocumentError(Exception):
    pass


def identifier(value):
    value = str(value)
    if not re.fullmatch(r'[0-9]+', value):
        raise ValueError('Document and folder IDs must be numeric')
    return value


def required(soup, selector):
    node = soup.select_one(selector)
    if node is None:
        raise DocumentError('Document interface changed: missing ' + selector)
    return node


def date(value):
    try:
        return datetime.strptime(value, '%m/%d/%Y').date().isoformat() if value not in {'', 'N/A'} else None
    except ValueError as exc:
        raise DocumentError('Invalid document date') from exc


def config(html, widget):
    for match in re.finditer(r'\$create\(Telerik.Web.UI.' + widget + r',\s*', html):
        try:
            yield json.JSONDecoder().raw_decode(html[match.end():])[0]
        except ValueError as exc:
            raise DocumentError('Invalid document widget data') from exc


def parse_tree(html):
    soup = BeautifulSoup(html, 'html.parser')
    configs = [c for c in config(html, 'RadTreeView') if 'document_folder_treeview' in c.get('_uniqueId', '')]
    if len(configs) != 1:
        raise DocumentError('Document manager unavailable')
    dom = required(soup, '.RadTreeView > ul')
    folders = []
    def walk(nodes, ul, parent=None, path=()):
        lis = ul.find_all('li', recursive=False)
        if len(nodes) != len(lis):
            raise DocumentError('Folder tree identity mismatch')
        for node, li in zip(nodes, lis):
            ident = node['value']
            newpath = path
            if ident != '-1':
                identifier(ident)
                label = required(li.find('div', recursive=False), '.rtIn')
                name = required(label, '.fn').get_text(' ', strip=True)
                match = re.search(r'\((\d+) documents(?: : (\d+) subfolders)?\)$', label.get_text(' ', strip=True))
                if not match:
                    raise DocumentError('Folder count missing')
                if int(match[2] or 0) != len(node.get('items', [])):
                    raise DocumentError('Folder child count mismatch')
                newpath = (*path, name)
                folders.append(dict(id=ident, name=name, parent_id=parent, path=list(newpath), count=int(match[1])))
            if node.get('items'):
                children = li.find('ul', recursive=False)
                if children is None:
                    raise DocumentError('Folder children missing')
                walk(node['items'], children, None if ident == '-1' else ident, newpath)
    walk(configs[0]['nodeData'], dom)
    if len({f['id'] for f in folders}) != len(folders):
        raise DocumentError('Duplicate folder ID')
    return folders


def identity(soup, ident):
    query = parse_qs(urlsplit(required(soup, 'form[action]')['action']).query)
    if query.get('item_id') != [ident]:
        raise DocumentError('Document/folder editor identity mismatch')


def parse_folder(html, folder):
    s = BeautifulSoup(html, 'html.parser'); identity(s, folder['id'])
    def value(selector):
        return required(s, selector).get('value', '')
    parent = value('#ctl00_folder_picker_folder_id')
    if (None if parent == '-1' else parent) != folder['parent_id'] or value('#ctl00_name_text') != folder['name']:
        raise DocumentError('Folder moved or renamed during collection')
    visibility = required(s, '#ctl00_visibility_dropdown option[selected]')
    subgroup = s.select_one('#ctl00_subgroup_subgroup_id')
    committee = s.select_one('select[id*="committee"] option[selected]')
    return dict(folder, description=required(s, '#ctl00_description_text').get_text().strip(),
                visibility={'id': visibility['value'], 'label': visibility.get_text(strip=True)},
                subgroup_id=subgroup.get('value') if subgroup else None,
                committee_id=committee.get('value') if committee else None,
                show_on_website=required(s, '#ctl00_show_on_website_checkbox').has_attr('checked'),
                allow_ratings=required(s, '#ctl00_member_ratings_checkbox').has_attr('checked'),
                allow_comments=required(s, '#ctl00_member_comments_checkbox').has_attr('checked'))


def row_id(row):
    a = required(row, 'a.view-link[href]')
    values = parse_qs(urlsplit(a['href']).query).get('id', [])
    if len(values) != 1:
        raise DocumentError('Document ID missing')
    return identifier(values[0])


def parse_rows(html, folder, host):
    s = BeautifulSoup(html, 'html.parser')
    identity(s, folder['id'])
    table = required(s, '.manager-table')
    headers = [x.get_text(' ', strip=True) for x in table.select('thead th')]
    if [h for h in headers if h] != ['Title', 'Create Date', 'Visibility', 'Rating', '#', 'Downloads Since', 'Format', 'Actions']:
        raise DocumentError('Unrecognized document columns')
    if s.select_one('.paging a:not(.disabled)'):
        raise DocumentError('Document pagination detected; refusing incomplete inventory')
    docs = []
    for row in table.select('tbody > tr'):
        cells = [x.get_text(' ', strip=True) for x in row.find_all('td', recursive=False)]
        if len(cells) != 9 or cells[4] or not cells[5].replace(',', '').isdigit():
            raise DocumentError('Unrecognized document row')
        ident = row_id(row)
        docs.append(dict(id=ident, title=cells[0], folder_id=folder['id'], folder_path=folder['path'],
                         created_date=date(cells[1]), visibility=cells[2], rating=cells[3] if cells[3] != 'N/A' else None,
                         downloads=int(cells[5].replace(',', '')), downloads_since=date(cells[6]), format=cells[7],
                         pending_approval=False, url=host+'/docs.ashx?id='+ident))
    if len(docs) != folder['count']:
        raise DocumentError('Folder document count changed or incomplete results')
    return docs


def parse_approvals(html):
    s = BeautifulSoup(html, 'html.parser'); table = required(s, '.manager-table')
    rows = table.select('tbody > tr')
    if not rows:
        if 'There are no documents awaiting approval.' not in table.get_text():
            raise DocumentError('Approval queue unavailable')
        return []
    if s.select_one('.paging a:not(.disabled)'):
        raise DocumentError('Approval pagination detected; refusing incomplete inventory')
    pending = []
    for row in rows:
        cells = row.find_all('td', recursive=False)
        if len(cells) != 6:
            raise DocumentError('Unrecognized approval row')
        pending.append(dict(id=row_id(row), title=cells[1].get_text(' ', strip=True),
                            created_date=date(cells[2].get_text(' ', strip=True)),
                            uploaded_by=cells[3].get_text(' ', strip=True),
                            format=cells[4].get_text(' ', strip=True)))
    if len({d['id'] for d in pending}) != len(pending):
        raise DocumentError('Duplicate approval ID')
    return pending


def parse_document(html, doc):
    s = BeautifulSoup(html, 'html.parser'); identity(s, doc['id'])
    def value(key):
        return required(s, '#ctl00_'+key).get('value', '')
    if value('folder_picker_folder_id') != doc['folder_id']:
        raise DocumentError('Document moved during collection; refresh inventory')
    visibility = required(s, '#ctl00_visibility_dropdown option[selected]')
    tags = None
    for c in config(html, 'RadAutoCompleteBox'):
        if c.get('clientStateFieldID') == 'ctl00_tags_tag_box_ClientState':
            tags = [{'id': x.get('value'), 'name': x['text']} for x in c.get('entryData', [])]
    label = s.find('label', string=lambda t: t and t.strip() == 'Filename')
    if label is None:
        raise DocumentError('Document filename missing')
    filename = required(label.parent, '.plain-text > div').get_text(' ', strip=True)
    if not filename or '/' in filename or '\\' in filename or filename in {'.', '..'}:
        raise DocumentError('Unsafe document filename')
    return dict(doc, title=value('title_text'), description=required(s, '#ctl00_description_text').get_text().strip(),
                authors=value('authors_text'), created_date=date(value('create_date_text')),
                revision_date=date(value('revision_date_text')), tags=tags, filename=filename,
                visibility=visibility.get_text(strip=True), visibility_id=visibility['value'])


class DocumentCache:
    def __init__(self, host, directory=None):
        self.host = host.rstrip('/')
        self.directory = Path(directory or '~/.local/state/club/documents').expanduser()
        self.suffix = '' if self.host == 'https://www.example.org' else '--'+hashlib.sha256(self.host.encode()).hexdigest()[:12]

    def path_for(self, kind, ident=None):
        return self.directory / (kind + ('-'+identifier(ident) if ident else '') + self.suffix + '.yaml')

    def validate(self, record, kind, ident):
        if kind == 'inventory':
            docs = record['documents']; folders = record['folders']
            if record['total'] != len(docs) or len({d['id'] for d in docs}) != len(docs):
                raise ValueError('Invalid inventory')
            if len({f['id'] for f in folders}) != len(folders):
                raise ValueError('Duplicate folders')
            for f in folders:
                if f['count'] != sum(d['folder_id'] == f['id'] and d.get('in_folder_listing', True) for d in docs):
                    raise ValueError('Invalid folder counts')
                for key in ('path', 'visibility', 'show_on_website', 'parent_id'):
                    f[key]
            if any(d['folder_id'] not in {f['id'] for f in folders} for d in docs):
                raise ValueError('Unknown folder')
        else:
            docs = [record]
            if record['id'] != ident or not record['filename']:
                raise ValueError('Invalid document')
            for key in ('description', 'authors', 'revision_date', 'tags', 'visibility_id'):
                record[key]
            if kind == 'file':
                blob = self.directory / record['blob']
                if Path(record['blob']).name != record['blob'] or hashlib.sha256(blob.read_bytes()).hexdigest() != record['sha256']:
                    raise ValueError('Invalid document file')
        for d in docs:
            identifier(d['id']); identifier(d['folder_id'])
            for key in ('title', 'folder_path', 'created_date', 'visibility', 'format', 'url', 'downloads', 'downloads_since', 'rating', 'pending_approval'):
                d[key]

    def read(self, kind, ident, fetch, age):
        validate_max_age(age); path = self.path_for(kind, ident)
        def load():
            try:
                r = yaml.safe_load(path.read_text())
                if r['schema_version'] != 1 or r['host'] != self.host or not r['cache_revision']:
                    return None
                datetime.strptime(r['last_refreshed'], TIMESTAMP_FORMAT)
                self.validate(r, kind, ident)
                return r
            except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError):
                return None
        def fresh(r):
            if r is None: return False
            elapsed = (datetime.now(timezone.utc)-datetime.strptime(r['last_refreshed'], TIMESTAMP_FORMAT)).total_seconds()
            return age is None or (age != 0 and 0 <= elapsed <= age)
        initial = load()
        if fresh(initial): return initial
        revision = initial['cache_revision'] if initial else None
        with file_lock(str(path)+'.lock'):
            r = load()
            if fresh(r) or (age == 0 and r and r['cache_revision'] != revision): return r
            r = fetch(); self.validate(r, kind, ident)
            r = dict(r, schema_version=1, host=self.host, cache_revision=uuid.uuid4().hex,
                     last_refreshed=datetime.now(timezone.utc).strftime(TIMESTAMP_FORMAT))
            atomic_write(path, yaml.safe_dump(r, sort_keys=False, allow_unicode=True))
            return r


def write_bytes(path, content):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix='.club-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(content); f.flush(); os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


class Documents:
    def __init__(self, client, *, cache=None):
        self.client = client
        self.cache = cache or DocumentCache(client.options.host)

    def _get(self, page, *, ident=None, popup=False):
        path = ('/popup.aspx' if popup else '/content.aspx') + '?club_id=454497&page_id='+str(page)
        if ident is not None: path += '&item_id='+identifier(ident)
        if page == 72: path += '&action=edit'
        def request():
            r = self.client.session.get(self.client.options.host+path, timeout=30)
            s = BeautifulSoup(r.text, 'html.parser')
            if r.status_code in {401, 403} or s.select_one('input[type=password]'):
                return None
            r.raise_for_status()
            if not popup and not self.client.is_authenticated(r): return None
            return r.text
        return self.client.authenticated(request, lambda r: r is not None)

    def list(self, *, max_age_secs=DEFAULT_MAX_AGE):
        def fetch():
            folders = parse_tree(self._get(71)); pending = parse_approvals(self._get(408))
            docs = []; enriched = []
            for folder in folders:
                enriched.append(parse_folder(self._get(72, ident=folder['id'], popup=True), folder))
                docs.extend(parse_rows(self._get(82, ident=folder['id']), folder, self.client.options.host))
            if len({d['id'] for d in docs}) != len(docs): raise DocumentError('Duplicate document ID')
            for entry in pending:
                existing = next((d for d in docs if d['id'] == entry['id']), None)
                if existing is not None:
                    existing.update(pending_approval=True, uploaded_by=entry['uploaded_by'])
                    continue
                html = self._get(83, ident=entry['id'], popup=True)
                soup = BeautifulSoup(html, 'html.parser'); identity(soup, entry['id'])
                folder_id = required(soup, '#ctl00_folder_picker_folder_id').get('value')
                folder = next((f for f in enriched if f['id'] == folder_id), None)
                if folder is None: raise DocumentError('Pending document has unknown folder')
                doc = dict(entry, folder_id=folder_id, folder_path=folder['path'], visibility='Pending Approval',
                           rating=None, downloads=None, downloads_since=None, pending_approval=True,
                           in_folder_listing=False, url=self.client.options.host+'/docs.ashx?id='+entry['id'])
                parsed = parse_document(html, doc)
                if parsed['visibility_id'] != '4': raise DocumentError('Pending document status changed')
                docs.append(doc)
            if parse_tree(self._get(71)) != folders: raise DocumentError('Document folders changed during collection')
            if parse_approvals(self._get(408)) != pending: raise DocumentError('Approval queue changed during collection')
            return dict(total=len(docs), folders=enriched, documents=docs,
                        scope='Administrative document library, including hidden folders and restricted documents; including approval queue')
        return self.cache.read('inventory', None, fetch, max_age_secs)

    def get(self, document_id, *, max_age_secs=DEFAULT_MAX_AGE, metadata_only=False, out=None):
        ident = identifier(document_id)
        if str(out) == '-': raise ValueError('Binary stdout is not supported; supply an output filename')
        if metadata_only and out is not None: raise ValueError('--out cannot be combined with --metadata-only')
        def metadata():
            inv = self.list(max_age_secs=max_age_secs)
            doc = next((d for d in inv['documents'] if d['id'] == ident), None)
            if doc is None and max_age_secs != 0:
                inv = self.list(max_age_secs=0)
                doc = next((d for d in inv['documents'] if d['id'] == ident), None)
            if doc is None: raise DocumentError('Document '+ident+' not found')
            return dict(parse_document(self._get(83, ident=ident, popup=True), doc),
                        folder=next(f for f in inv['folders'] if f['id'] == doc['folder_id']),
                        inventory_last_refreshed=inv['last_refreshed'])
        def download():
            record = metadata()
            content, mime = self._download(ident)
            digest = hashlib.sha256(content).hexdigest()
            blob = 'file-'+ident+self.cache.suffix+'-'+digest
            write_bytes(self.cache.directory/blob, content)
            return dict(record, blob=blob, sha256=digest, size_bytes=len(content), content_type=mime)
        record = self.cache.read('metadata' if metadata_only else 'file', ident,
                                 metadata if metadata_only else download, max_age_secs)
        if not metadata_only:
            source = self.cache.directory/record['blob']
            if out is not None:
                if str(out) == '-': raise ValueError('Binary stdout is not supported; supply an output filename')
                write_bytes(out, source.read_bytes())
            record = dict(record, local_path=str(Path(out).expanduser().absolute() if out is not None else source.absolute()))
        return record

    def _download(self, ident):
        # Limit redirects manually: requests scopes cookies to their domains.
        def request():
            url = self.client.options.host+'/docs.ashx?id='+ident
            origin = urlsplit(self.client.options.host)
            for _ in range(6):
                r = self.client.session.get(url, timeout=60, allow_redirects=False)
                if r.status_code in {401, 403}: return None
                if r.is_redirect:
                    target = urljoin(url, r.headers['Location']); parsed = urlsplit(target)
                    if parsed.username or parsed.password or (parsed.scheme != 'https' and not (origin.scheme == 'http' and parsed.netloc == origin.netloc)):
                        raise DocumentError('Unsafe document download redirect')
                    if parsed.netloc != origin.netloc and not (parsed.hostname == 's3.amazonaws.com' or (parsed.hostname or '').endswith('.amazonaws.com') or (parsed.hostname or '').endswith('.clubexpress.com')):
                        raise DocumentError('Unexpected document storage host')
                    url = target; continue
                r.raise_for_status()
                mime = r.headers.get('Content-Type', '').split(';')[0].lower()
                head = r.content[:1024].lstrip().lower()
                if mime in {'text/html', 'application/xhtml+xml'} or head.startswith((b'<!doctype html', b'<html')):
                    if b'password' in r.content.lower(): return None
                    raise DocumentError('Download returned HTML instead of a document')
                if not r.content: raise DocumentError('Empty document download')
                return r.content, mime
            raise DocumentError('Too many document download redirects')
        return self.client.authenticated(request, lambda r: r is not None)
