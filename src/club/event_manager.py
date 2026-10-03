"""Administrative event inventory. Only search postbacks and pagination are used."""
from datetime import date, datetime, timezone
import json
import re
from urllib.parse import parse_qs, urljoin, urlsplit
from bs4 import BeautifulSoup
from .forms import form_fields
from .coordination import file_lock

P = 'ctl00$ctl00$'


class EventManagementError(Exception):
    pass


def iso_date(value):
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError('Dates must use YYYY-MM-DD')
    return date.fromisoformat(value)


def parse_rows(html, host):
    soup = BeautifulSoup(html, 'html.parser')
    events = []
    for row in soup.select('.manager-table tbody > tr'):
        cells = row.find_all('td', recursive=False)
        link = row.select_one('a.view-link')
        if len(cells) != 9:
            continue
        identity_link = link or row.select_one('a.edit-link[href]')
        if not identity_link:
            raise EventManagementError('Event row has no identifiable event ID')
        values = [c.get_text(' ', strip=True) for c in cells]
        # Share dialog contains the untruncated title even when its table cell does not.
        share = row.select_one('a.share-this-link')
        if share:
            match = re.search(r"openModalPopup\('([^']+)'", share.get('onclick', ''))
            if match:
                values[1] = parse_qs(urlsplit(match[1]).query).get('post_title', [values[1]])[0]
        event_id = parse_qs(urlsplit(identity_link['href']).query).get('item_id', [None])[0]
        if not event_id or not event_id.isdigit():
            raise EventManagementError('Unrecognized event ID in listing')
        def counts(raw):
            parts = raw.split('/')
            return {'count': int(parts[0].strip()) if parts[0].strip().isdigit() else None,
                    'capacity': int(parts[1].strip()) if len(parts) == 2 and parts[1].strip().isdigit() else None,
                    'raw': raw}
        events.append({'id': event_id, 'club_id': '454497', 'title': values[1],
                       'date': {'start': datetime.strptime(values[0], '%m/%d/%Y').date().isoformat()},
                       'status': {'value': values[2].lower().replace(' ', '_'), 'label': values[2]},
                       'category': {'name': values[3]},
                       'registration': {'registrants': counts(values[4])['count'], 'capacity': counts(values[4])['capacity'],
                                        'raw': values[4], 'waitlist': {'size': counts(values[5])['count'],
                                        'capacity': counts(values[5])['capacity'], 'raw': values[5]}},
                       'chapter': {'level': 'chapter' if values[6].startswith('Chapter:') else 'association',
                                   'name': values[6].removeprefix('Chapter:').strip() if values[6].startswith('Chapter:') else None,
                                   'raw': values[6]},
                       'type': {'value': {'QuickEvent': 'quick_event', 'Single Activity': 'single_activity', 'Multiple Activity': 'multiple_activity', 'Notification': 'notification'}.get(values[7], 'unknown'), 'label': values[7]},
                       'links': {'view': f'{host}/content.aspx?page_id=4002&club_id=454497&item_id={event_id}' if link else None}})
    return events


class EventManager:
    def __init__(self, client):
        self.client = client
        self.url = client._url(4004) + '&actr=3'

    def list(self, *, after=None, before=None):
        after = after or date.today()
        if before and before < after:
            raise ValueError('--before must not precede --after')
        # CE stores search criteria in the session. Serialize complete inventories.
        with file_lock(str(self.client.options.tokenfile) + '.events-search.lock'):
            return self.client.authenticated(lambda: self._list(after, before), lambda r: r is not None)

    def _list(self, after, before):
        c = self.client
        response = c.session.get(self.url, timeout=30)
        if response.status_code in {401, 403}:
            return None
        response.raise_for_status()
        if not c.is_authenticated(response):
            return None
        fields = form_fields(response.text)
        fields.update({'__EVENTTARGET': P+'search_button', '__EVENTARGUMENT': '',
                       P+'start_date_text': after.strftime('%m/%d/%Y'),
                       P+'finish_date_text': before.strftime('%m/%d/%Y') if before else '',
                       P+'subgroup$subgroup_id': '454497', P+'state_dropdown': '-1',
                       P+'category_dropdown': '-1', P+'title_text': '', P+'sort_by_radiobuttonlist': '2'})
        soup = BeautifulSoup(response.text, 'html.parser')
        for kind in ['types', 'status']:
            control = soup.select_one(f'#ctl00_ctl00_event_{kind}_dropdown_DropDown')
            items = control.select('li.rcbItem') if control else []
            if not items:
                raise EventManagementError('Event search controls changed')
            fields[f'ctl00_ctl00_event_{kind}_dropdown_ClientState'] = json.dumps({
                'logEntries': [], 'value': '', 'text': 'All items checked', 'enabled': True,
                'checkedIndices': list(range(len(items))), 'checkedItemsTextOverflows': False})
        response = c.session.post(self.url, data=fields, timeout=60)
        events, seen, pages = [], set(), 0
        expected = None
        while True:
            if response.status_code in {401, 403}:
                return None
            response.raise_for_status()
            if not c.is_authenticated(response):
                return None
            soup = BeautifulSoup(response.text, 'html.parser')
            summary = soup.select_one('#ctl00_ctl00_results_panel .content-sub-header-2')
            panel = soup.select_one('#ctl00_ctl00_results_panel')
            if summary is None and panel and 'No matching events found.' in panel.get_text(' ', strip=True) and not parse_rows(response.text, c.options.host):
                if events or expected is not None:
                    raise EventManagementError('Event inventory changed during pagination; rerun listing')
                expected = 0
                pages += 1
                break
            if summary is None:
                raise EventManagementError('Event listing missing results summary')
            match = re.search(r'([\d,]+)\s+Events?\s+Found', summary.get_text(' ', strip=True), re.I)
            if not match:
                raise EventManagementError('Event listing count not recognized')
            total = int(match[1].replace(',', ''))
            if expected is None:
                expected = total
            elif total != expected:
                raise EventManagementError('Event inventory changed during pagination; rerun listing')
            for record in parse_rows(response.text, c.options.host):
                if record['id'] in seen:
                    raise EventManagementError('Duplicate event during pagination; rerun listing')
                seen.add(record['id']); events.append(record)
            pages += 1
            if len(events) == expected:
                break
            next_url = None
            for link in soup.select('a[href]'):
                query = parse_qs(urlsplit(link['href']).query)
                if query.get('page_id') == ['4004'] and query.get('page_number') == [str(pages+1)]:
                    next_url = urljoin(c.options.host, link['href']); break
            if not next_url or urlsplit(next_url).netloc != urlsplit(c.options.host).netloc:
                raise EventManagementError('Incomplete event listing: next page missing')
            response = c.session.get(next_url, timeout=30)
        return {'schema_version': 1, 'query': {'after': after.isoformat(), 'before': before.isoformat() if before else None,
                                             'statuses': 'all', 'types': 'all', 'chapters': 'all'},
                'fetched_at': datetime.now(timezone.utc).isoformat(), 'total': len(events),
                'pages_fetched': pages, 'complete': True, 'events': events}
