"""Narrow chapter writes. Identity comes from the authenticated organization tree.

Never retry a save or deletion, even though CE implements deletion with GET.
"""
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
import json
import re
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
import requests

from .chapters import ChapterCache, ChapterError
from .coordination import file_lock
from .forms import form_fields
from .quick_events import validate_url
from .session import AuthError, ClubClient

P = 'ctl00$'
FIELDS = {
    'name': 'subgroup_name_text', 'short_name': 'subgroup_abbreviation',
    'number': 'subgroup_number_text', 'address': 'address_panel$address1_text',
    'address2': 'address_panel$address2_text', 'city': 'address_panel$city_text',
    'state': 'address_panel$state_dropdown', 'zip': 'address_panel$zip_text',
    'latitude': 'latitude', 'longitude': 'longitude', 'contact_name': 'contact_name_text',
    'contact_title': 'contact_title_text', 'phone': 'phone_text', 'fax': 'fax_text',
    'email': 'email_text', 'url': 'website_text', 'description': 'directory_text',
}
CREATION_FLAGS = ('create_channel_checkbox',)


def internal_id(value):
    value = str(value)
    if not re.fullmatch(r'[1-9][0-9]*', value):
        raise ValueError('Chapter ID must be a positive numeric internal ClubExpress ID')
    return value


def parse_inventory(html):
    soup = BeautifulSoup(html, 'html.parser')
    tree = soup.select_one('#ctl00_ctl00_club_treeview')
    match = re.search(r'"nodeData"\s*:\s*(\[)', html)
    if tree is None or match is None:
        raise ChapterError('Authenticated chapter tree unavailable')
    try:
        nodes, _ = json.JSONDecoder().raw_decode(html[match.start(1):])
        labels = iter(t.get_text(' ', strip=True) for t in tree.select('.rtIn'))
        result = {}
        def visit(node, parent=None):
            label = next(labels)
            ident = internal_id(node['attributes']['node_id'])
            level = node['contextMenuID']
            if ident in result or level not in {'level1Menu', 'level2Menu', 'level3Menu'}:
                raise ValueError()
            # Use node URLs only as identity evidence, never as arbitrary actions.
            query = parse_qs(urlsplit(node['value'].split('|')[0]).query)
            if query.get('page_id') != ['382'] or query.get('item_id') != [ident] or query.get('club_id') != ['454497']:
                raise ValueError()
            result[ident] = {'id': ident, 'label': label, 'parent_id': parent, 'level': level}
            for child in node.get('items', []):
                visit(child, ident)
        for node in nodes:
            visit(node)
        if next(labels, None) is not None or result.get('454497', {}).get('level') != 'level1Menu':
            raise ValueError()
        return result
    except (ValueError, TypeError, KeyError, StopIteration) as exc:
        raise ChapterError('Chapter management tree changed; refusing writes') from exc


def saved_fields(html):
    """Persistent editor values, excluding viewstate and transient widgets."""
    return {k: v.replace('\r\n', '\n') for k, v in form_fields(html).items()
            if k.startswith(P) and not k.endswith('ClientState') and k not in {P+'status_error'}}


class ChapterManager:
    def __init__(self, client):
        self.client = client
        self.cache = ChapterCache(client.options.host)

    @staticmethod
    def _accepted(response):
        return response.status_code == 200 and (
            ClubClient.is_authenticated(response) or ('var userLoggedIn = True;' in response.text
                                   and 'type="password"' not in response.text))

    def _read(self, path):
        def request():
            response = self.client.session.get(self.client.options.host + path, timeout=30)
            if response.status_code not in {401, 403}:
                response.raise_for_status()
            return response
        return self.client.authenticated(request, self._accepted)

    def inventory(self):
        return parse_inventory(self._read('/content.aspx?page_id=379&club_id=454497&actr=3').text)

    def _chapter(self, ident, inventory):
        ident = internal_id(ident)
        node = inventory.get(ident)
        if not node or node['level'] != 'level3Menu' or any(n['parent_id'] == ident for n in inventory.values()):
            raise ValueError('ID is not a leaf chapter in the authenticated organization tree')
        return node

    def _form(self, ident, action):
        path = f'/popup.aspx?page_id=382&club_id=454497&item_id={ident}&action={action}'
        response = self._read(path)
        query = parse_qs(urlsplit(response.url).query)
        soup = BeautifulSoup(response.text, 'html.parser')
        if query.get('item_id') != [ident] or query.get('page_id') != ['382'] or not soup.select_one('#ctl00_subgroup_name_text'):
            raise ChapterError('Chapter editor identity could not be verified')
        fields = form_fields(response.text)
        if fields.get(P+'hidden_subgroup_level') != '3':
            raise ChapterError('Editor is not for a chapter')
        for key in ['subgroup_name_text', 'parent_subgroup_dropdown', 'status_dropdown', 'committee_dropdown', 'account_dropdown']:
            if P+key not in fields:
                raise ChapterError('Required chapter form control missing: '+key)
        return path, response.text, fields

    @contextmanager
    def _locked(self):
        # Same lock as public inventory refresh: stale in-flight reads cannot
        # replace an invalidation after a write.
        with file_lock(str(self.cache.path) + '.lock'):
            yield

    def _invalidate(self):
        self.cache.path.unlink(missing_ok=True)

    def _changes(self, html, fields, changes):
        unknown = set(changes) - FIELDS.keys()
        if unknown:
            raise ValueError('Unsupported chapter option: '+', '.join(sorted(unknown)))
        if not changes:
            raise ValueError('chapter update requires at least one chapter option')
        if ('latitude' in changes) != ('longitude' in changes):
            raise ValueError('Supply both --latitude and --longitude together')
        soup = BeautifulSoup(html, 'html.parser')
        for key, value in changes.items():
            if not isinstance(value, str):
                raise ValueError('Chapter options must be strings')
            if key == 'name' and not value.strip():
                raise ValueError('--name must not be empty')
            if key == 'url' and value:
                validate_url(value)
            field = P+FIELDS[key]
            control = soup.find(attrs={'name': field})
            if control is None or control.has_attr('disabled'):
                raise ChapterError('Chapter control unavailable: '+key)
            limit = control.get('maxlength', control.get('max_length'))
            if limit and len(value) > int(limit):
                raise ValueError(f'--{key.replace("_", "-")} exceeds CE limit of {limit} characters')
            if control.name == 'select' and value not in [o.get('value', o.text) for o in control.select('option')]:
                raise ValueError('Unsupported --'+key+' value')
            if key in {'latitude', 'longitude'}:
                try:
                    number = Decimal(value)
                    bound = 90 if key == 'latitude' else 180
                    if not number.is_finite() or not -bound <= number <= bound:
                        raise ValueError()
                except (InvalidOperation, ValueError):
                    raise ValueError('Coordinates must be finite valid latitude/longitude values') from None
            fields[field] = value
        if any(P+k in fields for k in CREATION_FLAGS):
            raise ChapterError('Channel creation is selected; refusing to submit')
        if fields[P+'committee_dropdown'] == '-1' or fields[P+'account_dropdown'] in {'-1', '0', ''}:
            raise ChapterError('An existing financial account and no committee creation are required')

    def _submit(self, path, fields):
        data = dict(fields, __EVENTTARGET=P+'save_button', __EVENTARGUMENT='')
        self._invalidate()
        try:
            response = self.client.session.post(self.client.options.host+path, data=data, timeout=60, allow_redirects=False)
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            raise ChapterError('Chapter save outcome unknown; inspect the admin tree before retrying') from exc

    def _verify(self, ident, expected):
        try:
            return self._verify_saved(ident, expected)
        except (AuthError, ChapterError, requests.RequestException, ValueError) as exc:
            raise ChapterError(f'Chapter {ident} save was submitted but verification failed: {exc}. Inspect before retrying; do not repeat add.') from exc

    def _verify_saved(self, ident, expected):
        _, html, fields = self._form(ident, 'edit')
        actual = saved_fields(html)
        mismatches = []
        for key, value in expected.items():
            got = actual.get(key)
            if key in {P+'latitude', P+'longitude'} and value and got:
                if Decimal(value) == Decimal(got):
                    continue
            # CE normalizes the hidden geocoder values independently.
            if key in {P+'address_panel$hdnLat', P+'address_panel$hdnLng', P+'qb_item_name'}:
                continue
            if (got or '').strip() != (value or '').strip():
                mismatches.append(key.removeprefix(P))
        # Check unchecked controls as well as those present in the submission.
        for key in [P+x for x in ['create_channel_checkbox', 'committee_members_from_this_subgroup_only', 'approval_check', 'notices_checkbox']]:
            if actual.get(key) != expected.get(key) and key.removeprefix(P) not in mismatches:
                mismatches.append(key.removeprefix(P))
        if mismatches:
            raise ChapterError(f'Chapter {ident} saved but verification differs: '+', '.join(mismatches)+'. Inspect; do not repeat add.')
        return {'id': ident, 'name': fields[P+'subgroup_name_text'], 'verified': True,
                'status': fields[P+'status_dropdown'],
                'timezone_id': fields.get(P+'address_panel$timezone_dropdown'),
                'fields': {k: fields.get(P+v) for k, v in FIELDS.items()}}

    def add(self, *, parent, name, **changes):
        with self._locked():
            before = self.inventory()
            parents = [n for n in before.values() if n['level'] == 'level2Menu' and
                       (n['id'] == str(parent) or n['label'].removesuffix(' ('+n['id']+')').casefold() == str(parent).casefold())]
            if len(parents) != 1:
                raise ValueError('--parent must identify exactly one state group by internal ID or full name')
            parent_id = parents[0]['id']
            path, html, fields = self._form(parent_id, 'new')
            if fields[P+'parent_subgroup_dropdown'] != parent_id:
                raise ChapterError('New chapter parent identity mismatch')
            # Fixed conservative creation policy: pending, no new related objects.
            fields[P+'status_dropdown'] = '0'
            fields[P+'committee_dropdown'] = '0'
            for key in CREATION_FLAGS:
                fields.pop(P+key, None)
            soup = BeautifulSoup(html, 'html.parser')
            accounts = [o['value'] for o in soup.select('#ctl00_account_dropdown option')
                        if o.text.strip() == 'Master Membership Dues' and o.get('value', '').isdigit() and int(o['value']) > 0]
            if len(accounts) != 1:
                raise ChapterError('Existing Master Membership Dues account unavailable; refusing account creation')
            fields[P+'account_dropdown'] = accounts[0]
            self._changes(html, fields, dict(name=name, **changes))
            # Prevent obvious duplicate creates, including pending/closed chapters.
            if any(n['parent_id'] == parent_id and n['label'].split(' ('+n['id']+')')[0].strip().casefold() == name.strip().casefold() for n in before.values()):
                raise ValueError('A chapter with this name already exists in this parent')
            expected = {k: v for k, v in fields.items() if k.startswith(P)}
            # CE supplies the timezone when the new form leaves it unselected.
            if expected.get(P+'address_panel$timezone_dropdown') in {'', '-1'}:
                expected.pop(P+'address_panel$timezone_dropdown', None)
            self._submit(path, fields)
            after = self.inventory()
            added = set(after) - set(before)
            candidates = [i for i in added if after[i]['level'] == 'level3Menu' and after[i]['parent_id'] == parent_id
                          and after[i]['label'].split(' ('+i+')')[0].strip() == name.strip()]
            if len(candidates) != 1:
                raise ChapterError('Chapter creation not confirmed. Newly observed IDs: '+', '.join(sorted(added))+'. Inspect the admin tree before retrying.')
            ident = candidates[0]
            return self._verify(ident, expected)

    def update(self, ident, **changes):
        ident = internal_id(ident)
        with self._locked():
            node = self._chapter(ident, self.inventory())
            path, html, fields = self._form(ident, 'edit')
            if fields[P+'parent_subgroup_dropdown'] != node['parent_id']:
                raise ChapterError('Chapter parent identity mismatch')
            self._changes(html, fields, changes)
            expected = {k: v for k, v in fields.items() if k.startswith(P)}
            self._submit(path, fields)
            return self._verify(ident, expected)

    def _assert_empty(self, ident):
        admin = self._read(f'/popup.aspx?page_id=383&club_id=454497&item_id={ident}')
        soup = BeautifulSoup(admin.text, 'html.parser')
        table = soup.select_one('table.manager-table')
        empty = soup.select_one('#ctl00_administrator_list_footer_row')
        if (table is None or empty is None or empty.get_text(' ', strip=True) != 'No administrators specified.'
                or len(table.select('td')) != 1 or table.select('a')):
            raise ChapterError('Chapter has administrators or administrator list unavailable; removal refused')
        path = '/content.aspx?page_id=1496&club_id=454497'
        response = self._read(path)
        fields = form_fields(response.text)
        fields.update({'ctl00$ctl00$subgroup$subgroup_id': ident,
                       'ctl00$ctl00$subgroup$subgroup_name': '',
                       '__EVENTTARGET': 'ctl00$ctl00$ajax_panel', '__EVENTARGUMENT': ''})
        # This postback only filters the member list, never member actions.
        response = self.client.session.post(self.client.options.host+path, data=fields, timeout=30)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, 'html.parser')
        selected = soup.find('input', attrs={'name': 'ctl00$ctl00$subgroup$subgroup_id'})
        header = soup.select_one('#ctl00_ctl00_results_panel .header')
        match = re.fullmatch(r'Search Results:\s*(\d+) member\(s\) found', header.get_text(' ', strip=True)) if header else None
        empty = soup.select_one('#ctl00_ctl00_member_repeater_empty_footer_div')
        empty_confirmed = empty is not None and empty.get_text(' ', strip=True) == 'No members found.'
        panel = soup.select_one('#ctl00_ctl00_results_panel')
        if (not self._accepted(response) or selected is None or selected.get('value') != ident
                or panel is None or panel.select('a')
                or (empty_confirmed and len(panel.select('td')) != 1)
                or not (empty_confirmed or (match and int(match[1]) == 0 and not panel.select('td')))):
            raise ChapterError('Chapter has members or member count unavailable; removal refused')

    def delete(self, ident):
        ident = internal_id(ident)
        with self._locked():
            self._chapter(ident, self.inventory())
            _, _, fields = self._form(ident, 'edit')
            self._assert_empty(ident)
            self._invalidate()
            # DESTRUCTIVE GET: exactly one request, outside authenticated retries.
            path = f'/content.aspx?page_id=379&club_id=454497&item_id={ident}&action=delete&actr=3'
            try:
                response = self.client.session.get(self.client.options.host+path, timeout=60, allow_redirects=False)
                response.raise_for_status()
            except requests.RequestException as exc:
                raise ChapterError(f'Chapter {ident} deletion outcome unknown; inspect before retrying') from exc
            after = self.inventory()
            if ident in after:
                raise ChapterError(f'Chapter {ident} remains in the admin tree; CE refused deletion or it was not completed')
            return {'id': ident, 'name': fields[P+'subgroup_name_text'], 'deleted': True, 'verified': True}
