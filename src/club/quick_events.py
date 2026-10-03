"""QuickEvent form management. Writes are never retried automatically."""
from datetime import datetime
import html
import json
import re
from urllib.parse import parse_qs, quote, urlsplit
import requests
from bs4 import BeautifulSoup
from .forms import form_fields
from .events import EventCache
from .coordination import file_lock
from .event_manager import EventManagementError, EventManager, P

CATEGORIES = {'admin': 'Admin', 'chapter': 'Chapter Activity', 'livestream': 'Live Stream',
              'onlineclass': 'Online class', 'tournament': 'Tournament', 'usgc': 'US Go Congress'}
REGISTRATION = {'optional': '0', 'recommended': '1', 'required': '2', 'required_by_close': '3',
                'rsvp': '8', 'admins_only': '7', 'unavailable': '5', 'closed': '4', 'external': '6'}
AUDIENCE = {'false': '0', 'everyone': '1', 'members': '2'}
TEXT_FIELDS = {'title': 'title_text', 'location': 'location_text', 'address': 'address_text',
               'city': 'city_text', 'state': 'state_dropdown', 'zip': 'zip_text', 'country': 'country_dropdown',
               'phone': 'location_phone_text', 'video_link': 'videoconferencing_link_text',
               'meeting_id': 'meeting_id_text', 'meeting_passcode': 'passcode_text'}


def parse_datetime(value, *, start=None):
    if start is not None and re.fullmatch(r'\d{2}:\d{2}', value):
        value = start.strftime('%Y-%m-%d ') + value
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}', value):
        raise ValueError('Date/time must use YYYY-MM-DD HH:MM')
    try:
        return datetime.strptime(value, '%Y-%m-%d %H:%M')
    except ValueError as exc:
        raise ValueError('Date/time must use YYYY-MM-DD HH:MM with a valid date and time') from exc


def set_time(fields, kind, value):
    fields[P+kind+'_date_text'] = value.strftime('%m/%d/%Y')
    encoded = value.strftime('%Y-%m-%d-%H-%M-%S')
    display = value.strftime('%I:%M %p').lstrip('0')
    fields[P+kind+'_time_picker'] = encoded
    fields[P+kind+'_time_picker$dateInput'] = display
    fields['ctl00_ctl00_'+kind+'_time_picker_dateInput_ClientState'] = json.dumps({
        'enabled': True, 'emptyMessage': '', 'validationText': encoded, 'valueAsString': encoded,
        'minDateStr': '1980-01-01-00-00-00', 'maxDateStr': '2099-12-31-00-00-00',
        'lastSetTextBoxValue': display})


def validate_url(value):
    parts = urlsplit(value)
    if parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username or parts.password:
        raise ValueError('URLs must be http(s) URLs without embedded credentials')
    return value


class QuickEvents:
    def __init__(self, client):
        self.client = client

    def get_form(self, event_id=None):
        if event_id is not None and not str(event_id).isdigit():
            raise ValueError('Event ID must be numeric')
        url = self.client._url(4029) + (f'&item_id={event_id}&action=edit' if event_id else '&action=new&eml=1')
        def request():
            response = self.client.session.get(url, timeout=30)
            if response.status_code not in {401, 403}:
                response.raise_for_status()
            return response
        response = self.client.authenticated(request, self.client.is_authenticated)
        if not BeautifulSoup(response.text, 'html.parser').select_one('#ctl00_ctl00_title_text'):
            raise EventManagementError('QuickEvent editor unavailable')
        return url, response

    def post(self, url, fields, target='save_button'):
        fields = dict(fields, __EVENTTARGET=P+target, __EVENTARGUMENT='')
        try:
            response = self.client.session.post(url, data=fields, timeout=60)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise EventManagementError('QuickEvent request outcome unknown; inspect the event listing before retrying') from exc
        if not self.client.is_authenticated(response):
            raise EventManagementError('QuickEvent request rejected or outcome unknown; inspect the event listing before retrying')
        return response

    def resolve_contact(self, aga_id):
        if not str(aga_id).isdigit():
            raise ValueError('--contact must be an AGA member number')
        # Picker searches names, not numbers. Its complete list includes the AGA number.
        url = self.client.options.host + '/popup.aspx?page_id=46&club_id=454497&msf=PrimarySecondaryActive&mssf=Active&msut=Member&clientMethod=setCoordinator&scn=True&sms=False&isc=1'
        response = self.client.session.get(url, timeout=30); response.raise_for_status()
        fields = form_fields(response.text)
        fields.update({'ctl00$search_value': '', '__EVENTTARGET': 'ctl00$search_button', '__EVENTARGUMENT': 'go'})
        response = self.client.session.post(url, data=fields, timeout=30); response.raise_for_status()
        matches = []
        for option in BeautifulSoup(response.text, 'html.parser').select('#ctl00_list_box option'):
            if re.search(r'\('+re.escape(str(int(aga_id)))+r'\)$', option.text.strip()):
                member_id, name = option['value'].split(':', 1)
                if member_id.isdigit():
                    matches.append((member_id, name))
        if len(matches) != 1:
            raise ValueError('Contact AGA ID did not resolve to exactly one eligible member')
        return matches[0]

    def add(self, **values):
        self._validate_dependent_changes(values, values.get("registration", "optional"))
        with file_lock(str(self.client.options.tokenfile) + '.events-write.lock'):
            return self._save(values)

    def edit(self, event_id, *, expected_title=None, **changes):
        """Edit a QuickEvent using the same option names as add; preserve omitted settings."""
        with file_lock(str(self.client.options.tokenfile) + '.events-write.lock'):
            edit_url, response = self.get_form(event_id)
            fields = form_fields(response.text)
            if expected_title is not None and fields.get(P+'title_text') != expected_title:
                raise ValueError('Event title does not match; edit refused')
            soup = BeautifulSoup(response.text, 'html.parser')
            category = soup.select_one('#ctl00_ctl00_category_dropdown option[selected]')
            values = {key: fields.get(P+field) for key, field in TEXT_FIELDS.items()}
            values['category'] = next((k for k,v in CATEGORIES.items() if category and v == category.text.strip()), None)
            if not values['category']:
                raise EventManagementError('Existing category is not supported')
            for key, kind in [('starts_at','start'), ('ends_at','finish')]:
                day = datetime.strptime(fields[P+kind+'_date_text'], '%m/%d/%Y').strftime('%Y-%m-%d')
                values[key] = day+' '+fields[P+kind+'_time_picker'][-8:-3].replace('-', ':')
            values['registration'] = next(k for k,v in REGISTRATION.items() if v == fields[P+'registration_type_dropdown'])
            values['location_type'] = 'virtual' if 'virtual' in fields[P+'location_type'] else 'physical'
            for key, field in [('show_contact_email','show_contact_email_radiobuttonlist'), ('show_phone','show_contact_phone_radiobuttonlist'), ('show_cell','show_contact_cell_phone_radiobuttonlist')]:
                values[key] = next(k for k,v in AUDIENCE.items() if v == fields[P+field])
            for key, field in [('notify_on_registration','notify_checkbox'), ('show_map_link','show_map_link_checkbox')]:
                values[key] = P+field in fields
            values['registration_url'] = fields.get(P+'registration_url_text')
            if fields.get(P+'close_date_text'):
                values['registration_closes_at'] = datetime.strptime(fields[P+'close_date_text'], '%m/%d/%Y').strftime('%Y-%m-%d 00:00')
            self._validate_dependent_changes(changes, changes.get("registration", values["registration"]))
            if 'contact' in changes and changes['contact'] is None:
                for key, default in [('show_contact_email', 'everyone'), ('show_phone', 'false'), ('show_cell', 'false')]:
                    if key in changes and changes[key] != default:
                        raise ValueError('Contact removal resets visibility; contact visibility requires a contact')
            values.update(changes)
            return self._save(values, event_id=event_id, existing=(edit_url, response), contact_unchanged="contact" not in changes)

    @staticmethod
    def _validate_dependent_changes(changes, registration):
        for key, mode in [('registration_url', 'external'), ('registration_closes_at', 'required_by_close')]:
            if key in changes and changes[key] is not None and registration != mode:
                raise ValueError(f'--{key.replace("_", "-")} requires --registration {mode} or an event already using that mode')

    def _save(self, values, event_id=None, *, existing=None, contact_unchanged=False):
        start = parse_datetime(values['starts_at'])
        end = parse_datetime(values['ends_at'], start=start) if values.get('ends_at') else start
        warnings = []
        if end < start:
            raise ValueError('--ends-at must not precede --starts-at in CE wall-clock time')
        if not values['title'].strip():
            raise ValueError('--title must not be empty')
        for key in ['url', 'video_link', 'registration_url']:
            if values.get(key):
                validate_url(values[key])
        registration = values.get('registration', 'optional')
        if registration == 'external' and not values.get('registration_url'):
            raise ValueError('--registration external requires --registration-url')
        if registration == 'required_by_close' and not values.get('registration_closes_at'):
            raise ValueError('--registration required_by_close requires --registration-closes-at')
        url, response = existing or self.get_form(event_id)
        fields = form_fields(response.text)
        if values.get('country') and values['country'] != fields.get(P+'country_dropdown'):
            fields[P+'country_dropdown'] = values['country']
            response = self.post(url, fields, 'country_dropdown')
            fields = form_fields(response.text)
        if REGISTRATION[registration] != fields.get(P+'registration_type_dropdown'):
            fields[P+'registration_type_dropdown'] = REGISTRATION[registration]
            response = self.post(url, fields, 'registration_type_dropdown')
            fields = form_fields(response.text)
        soup = BeautifulSoup(response.text, 'html.parser')
        category = [o['value'] for o in soup.select('#ctl00_ctl00_category_dropdown option') if o.text.strip() == CATEGORIES[values['category']]]
        if len(category) != 1:
            raise EventManagementError('Category not available in current QuickEvent form')
        expected = {}
        for key, field in TEXT_FIELDS.items():
            if values.get(key) is not None:
                expected[P+field] = str(values[key])
        expected[P+'category_dropdown'] = category[0]
        expected[P+'registration_type_dropdown'] = REGISTRATION[registration]
        for key, field, default in [('show_contact_email','show_contact_email_radiobuttonlist','everyone'),
                                    ('show_phone','show_contact_phone_radiobuttonlist','false'),
                                    ('show_cell','show_contact_cell_phone_radiobuttonlist','false')]:
            expected[P+field] = AUDIENCE[values.get(key, default)]
        if contact_unchanged:
            member_id, member_name = fields[P+'member_id'], fields.get(P+'member_name', '')
        else:
            member_id, member_name = self.resolve_contact(values['contact']) if values.get('contact') else ('-1','')
        expected[P+'member_id'] = member_id
        if event_id is not None and not contact_unchanged and member_id == '-1':
            # CE removes the contact-specific settings together with the contact.
            for field, default in [('show_contact_email_radiobuttonlist', '1'),
                                   ('show_contact_phone_radiobuttonlist', '0'),
                                   ('show_contact_cell_phone_radiobuttonlist', '0')]:
                expected[P+field] = default
            warnings.append('Removing the contact resets contact email/phone/cell visibility to CE defaults.')
        fields[P+'member_name'] = member_name
        expected[P+'location_type'] = 'location_type_'+values.get('location_type','physical')+'_radiobutton'
        for key, field in [('notify_on_registration','notify_checkbox'), ('show_map_link','show_map_link_checkbox')]:
            expected[P+field] = 'on' if values.get(key, False) else None
        if values.get('url') == '':
            expected[P+'location_info_link'] = ''
        elif values.get('url'):
            expected[P+'location_info_link'] = quote('<a href="'+html.escape(values['url'], quote=True)+'">'+html.escape(values['url'])+'</a>', safe='')
        for key, value in expected.items():
            if value is None:
                fields.pop(key, None)
            else:
                fields[key] = value
        set_time(fields, 'start', start); set_time(fields, 'finish', end)
        self._registration_fields(fields, values, soup)
        if registration == 'required_by_close':
            warnings.append('ClubExpress stores the registration closing date without a time.')
        expected.update({k: v for k, v in fields.items() if k in {P+"registration_url_text", P+"close_date_text", P+"registrant_type_dropdown"}})
        # Check posted select values before performing the write.
        for select in soup.select('select[name]'):
            name = select['name']
            if name in expected and expected[name] not in [o.get('value', o.text) for o in select.select('option')]:
                raise ValueError(f'Unsupported value for {name.removeprefix(P)}')
        response = self.post(url, fields)
        previous_id = event_id
        event_id = parse_qs(urlsplit(response.url).query).get('item_id', [None])[0]
        if previous_id is not None and event_id != str(previous_id):
            raise EventManagementError('QuickEvent edit response ID mismatch; inspect the original event before retrying')
        if not event_id or not event_id.isdigit() or parse_qs(urlsplit(response.url).query).get('page_id') != ['4091']:
            raise EventManagementError('QuickEvent was not confirmed saved; check form validation and listing before retrying')
        EventCache(self.client.options.host).invalidate(event_id)
        try:
            _, saved = self.get_form(event_id)
            actual = form_fields(saved.text)
            mismatches = []
            for key, value in expected.items():
                got = actual.get(key)
                if key == P+'close_date_text' and got:
                    got = datetime.strptime(got, '%m/%d/%Y').strftime('%m/%d/%Y')
                if got != value:
                    mismatches.append(key.removeprefix(P))
            for kind, value in [('start', start), ('finish', end)]:
                raw = actual.get(P+kind+'_date_text', '')
                if datetime.strptime(raw, '%m/%d/%Y').date() != value.date():
                    mismatches.append(kind+'_date')
                raw_time = actual.get(P+kind+'_time_picker','')
                if raw_time[-8:] != value.strftime('%H-%M-%S'):
                    mismatches.append(kind+'_time')
            view_url = self.client._url(4002) + '&item_id=' + event_id
            view = self.client.session.get(view_url, timeout=30); view.raise_for_status()
            if values['title'] not in BeautifulSoup(view.text, 'html.parser').get_text():
                mismatches.append('event_view')
            if mismatches:
                raise EventManagementError(f'Event {event_id} was saved but verification failed for: '+', '.join(mismatches)+f'. Inspect {view_url}; do not repeat add.')
            return {'id': event_id, 'title': values['title'], 'type': 'QuickEvent', 'verified': True,
                    'starts_at': start.strftime('%Y-%m-%d %H:%M'), 'ends_at': end.strftime('%Y-%m-%d %H:%M'),
                    'warnings': warnings, 'links': {'view': view_url}}
        except (requests.RequestException, ValueError) as exc:
            raise EventManagementError(f'Event {event_id} was saved but verification could not complete; inspect its URL before retrying') from exc

    def _registration_fields(self, fields, values, soup):
        registration = values.get('registration', 'optional')
        if registration in {'recommended', 'required', 'required_by_close', 'rsvp', 'admins_only'}:
            options = [o['value'] for o in soup.select('#ctl00_ctl00_registrant_type_dropdown option') if o.text.strip() == 'Everyone']
            if len(options) != 1:
                raise EventManagementError('Everyone registrant type unavailable')
            if fields.get(P+'registrant_type_dropdown', '-1') == '-1':
                fields[P+'registrant_type_dropdown'] = options[0]
        if registration == 'rsvp' and not any('rsvp_only_responses_checkboxlist' in k for k in fields):
            for tag in soup.select('input[name*=rsvp_only_responses_checkboxlist]'):
                fields[tag['name']] = 'on'
        if registration == 'external':
            fields[P+'registration_url_text'] = values['registration_url']
        if registration == 'required_by_close':
            close = parse_datetime(values['registration_closes_at'])
            start = parse_datetime(values['starts_at'])
            if close.date() > start.date():
                raise ValueError('Registration close date must not follow the event start')
            fields[P+'close_date_text'] = close.strftime('%m/%d/%Y')
            # CE validates these hidden cutoff controls even when cancellations are disabled.
            if not fields.get(P+'cancellation_cutoff_date_textbox'):
                set_time(fields, 'cancellation_cutoff', close.replace(second=0))
                fields[P+'cancellation_cutoff_date_textbox'] = close.strftime('%m/%d/%Y')

    def delete(self, event_id, *, expected_title=None):
        """Delete an explicitly identified QuickEvent; refuse title mismatch or registrants."""
        with file_lock(str(self.client.options.tokenfile) + '.events-write.lock'):
            return self._delete(event_id, expected_title=expected_title)

    def _delete(self, event_id, *, expected_title):
        _, response = self.get_form(event_id)
        fields = form_fields(response.text)
        if expected_title is not None and fields.get(P+'title_text') != expected_title:
            raise ValueError('Event title does not match; deletion refused')
        expected_title = fields[P+'title_text']
        if fields.get(P+'rsvp_or_registration_count') != '0':
            raise ValueError('Event has registrations or unknown registration count; deletion refused')
        event_date = datetime.strptime(fields[P+'start_date_text'], '%m/%d/%Y').date()
        url = self.client.options.host + f'/popup.aspx?page_id=4032&club_id=454497&item_id={event_id}&action=delete'
        response = self.client.session.get(url, timeout=30); response.raise_for_status()
        soup = BeautifulSoup(response.text, 'html.parser')
        if not soup.select_one('input[value="action_radiobutton_delete"]'):
            raise EventManagementError('Delete control unavailable')
        fields = form_fields(response.text)
        fields.update({'ctl00$action_radiobutton': 'action_radiobutton_delete',
                       '__EVENTTARGET': 'ctl00$save_button', '__EVENTARGUMENT': ''})
        try:
            response = self.client.session.post(url, data=fields, timeout=60)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise EventManagementError('Deletion outcome unknown; inspect event before retrying') from exc
        # The popup returns a close/refresh script, not a normal authenticated page.
        if 'window.top.closeModalPopup();' not in response.text or 'opener.refreshPage();' not in response.text:
            raise EventManagementError('Deletion not confirmed; inspect event before retrying')
        view = self.client.session.get(self.client._url(4002)+'&item_id='+str(event_id), timeout=30)
        view.raise_for_status()
        soup = BeautifulSoup(view.text, 'html.parser')
        still_visible = any(h.get_text(strip=True) == expected_title for h in soup.select('h2'))
        inventory = EventManager(self.client).list(after=event_date)
        if any(event['id'] == str(event_id) for event in inventory['events']):
            raise EventManagementError('Event still listed after deletion')
        EventCache(self.client.options.host).invalidate(event_id)
        return {'id': str(event_id), 'title': expected_title, 'deleted': True,
                'detail_url_still_accessible': still_visible}
